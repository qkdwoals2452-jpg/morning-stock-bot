import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo
import dart_statement_reader as reader
import rejected_candidate_engine as review


class StatementFallbackTests(unittest.TestCase):
    def response(self, status, rows=None):
        return Mock(json=lambda: {'status': status, 'list': rows or []})

    def test_same_period_separate_before_older_period(self):
        rows = [{'rcept_no': '20260814000123'}]
        with patch.object(reader.requests, 'get', side_effect=[self.response('013'), self.response('000', rows)]) as get:
            data, report = reader.read_statement('00651901', [(2026, '11012'), (2025, '11011')], date(2026, 11, 5))
        self.assertEqual(data, rows)
        self.assertEqual(report['fs_div'], 'OFS')
        self.assertEqual([(c.kwargs['params']['bsns_year'], c.kwargs['params']['fs_div']) for c in get.call_args_list], [('2026', 'CFS'), ('2026', 'OFS')])

    def test_consolidated_success_does_not_mix_separate(self):
        with patch.object(reader.requests, 'get', return_value=self.response('000', [{'rcept_no': '20260814000123'}])) as get:
            _, report = reader.read_statement('x', [(2026, '11012')], date(2026, 11, 5))
        self.assertEqual(report['fs_div'], 'CFS')
        self.assertEqual(get.call_count, 1)

    def test_errors_do_not_turn_into_older_or_separate_success(self):
        for status in ('010', '020', '100', '000'):
            with self.subTest(status=status), patch.object(reader.requests, 'get', return_value=self.response(status)) as get:
                data, report = reader.read_statement('x', [(2026, '11012'), (2025, '11011')])
                self.assertIsNone(data)
                self.assertEqual(get.call_count, 1)
                self.assertNotEqual(report['status'], 'ok')

    def test_future_receipt_and_transport_error_are_explicit(self):
        with patch.object(reader.requests, 'get', return_value=self.response('000', [{'rcept_no': '20261114000123'}])):
            data, report = reader.read_statement('x', [(2026, '11014')], date(2026, 11, 5))
            self.assertIsNone(data)
            self.assertEqual(report['status'], 'not_available_as_of')
        with patch.object(reader.requests, 'get', side_effect=RuntimeError('PRIVATE_KEY')):
            _, report = reader.read_statement('x', [(2026, '11014')])
            self.assertEqual(report['status'], 'transport_error')
            self.assertNotIn('PRIVATE_KEY', json.dumps(report))


class RejectionReviewTests(unittest.TestCase):
    def test_daily_dedup_actual_trading_sessions_and_no_recommendation(self):
        item = {'name': '에어부산', 'code': '298690', 'stage': 'finance', 'reason': '자료 확인불가'}
        rows = [{'date': day, 'close': close, 'source': 'YAHOO_REGULAR_CLOSE'} for day, close in [('2026-11-05', 100), ('2026-11-06', 105), ('2026-11-09', 110), ('2026-11-10', 120)]]
        now = datetime(2026, 11, 12, tzinfo=ZoneInfo('Asia/Seoul'))
        historical = {'decision_at': '2026-11-05T12:09:45+09:00', 'source': 'verified_run_url'}
        with tempfile.TemporaryDirectory() as d, patch.object(review, 'FILE', Path(d) / 'audit.json'), patch.object(review, 'get_price_history', return_value=rows):
            review.track_rejections([item], now=now, historical=historical)
            records = review.track_rejections([item], now=now, historical=historical)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]['decision'], 'rejected_or_held')
            e = records[0]['evaluation']
            self.assertEqual(e['checkpoints']['3']['date'], '2026-11-10')
            self.assertEqual(e['checkpoints']['3']['return_pct'], 20)
            self.assertNotIn('5', e['checkpoints'])
            self.assertNotIn('score', records[0])

    def test_missing_reference_is_not_replaced_or_fabricated(self):
        rows = [{'date': '2026-11-06', 'close': 110, 'source': 'YAHOO_REGULAR_CLOSE'}]
        with tempfile.TemporaryDirectory() as d, patch.object(review, 'FILE', Path(d) / 'audit.json'), patch.object(review, 'get_price_history', return_value=rows):
            records = review.track_rejections([{'name': 'x', 'code': '123456', 'stage': 'chart', 'reason': 'trend'}], now=datetime(2026,11,5,12,tzinfo=ZoneInfo('Asia/Seoul')))
        self.assertEqual(records[0]['evaluation']['status'], 'missing_decision_close')
        self.assertEqual(records[0]['evaluation']['checkpoints'], {})


class RejectionEvaluationPreservationTests(unittest.TestCase):
    """야후 조회 실패가 이미 검증된 탈락 종목 성과를 덮어쓰지 않아야 한다."""

    ITEM = {'name': '에어부산', 'code': '298690', 'stage': 'finance', 'reason': '자료 확인불가'}
    HISTORICAL = {'decision_at': '2026-11-05T12:09:45+09:00', 'source': 'verified_run_url'}
    ROWS = [{'date': day, 'close': close, 'source': 'YAHOO_REGULAR_CLOSE'}
            for day, close in [('2026-11-05', 100), ('2026-11-06', 105),
                               ('2026-11-09', 110), ('2026-11-10', 120)]]

    def run_audit(self, directory, now, rows):
        with patch.object(review, 'get_price_history', return_value=rows):
            return review.track_rejections([self.ITEM], now=now, historical=self.HISTORICAL)

    def test_failed_price_lookup_preserves_existing_checkpoints(self):
        first = datetime(2026, 11, 12, tzinfo=ZoneInfo('Asia/Seoul'))
        later = datetime(2026, 11, 20, tzinfo=ZoneInfo('Asia/Seoul'))
        with tempfile.TemporaryDirectory() as d, patch.object(review, 'FILE', Path(d) / 'audit.json'):
            self.run_audit(d, first, self.ROWS)
            kept = self.run_audit(d, later, [])  # 야후 응답 없음(빈 목록)
        evaluation = kept[0]['evaluation']
        self.assertEqual(evaluation['status'], 'tracking')
        self.assertEqual(evaluation['base_close'], 100)
        self.assertEqual(sorted(evaluation['checkpoints']), ['1', '3'])
        self.assertEqual(evaluation['checkpoints']['3']['return_pct'], 20)

    def test_partial_response_keeps_older_checkpoints(self):
        first = datetime(2026, 11, 12, tzinfo=ZoneInfo('Asia/Seoul'))
        later = datetime(2026, 11, 14, tzinfo=ZoneInfo('Asia/Seoul'))
        partial = [row for row in self.ROWS if row['date'] <= '2026-11-09']  # 5일 구간 소실
        with tempfile.TemporaryDirectory() as d, patch.object(review, 'FILE', Path(d) / 'audit.json'):
            self.run_audit(d, first, self.ROWS)
            kept = self.run_audit(d, later, partial)
        self.assertEqual(sorted(kept[0]['evaluation']['checkpoints']), ['1', '3'])

    def test_successful_lookup_still_updates_checkpoints(self):
        first = datetime(2026, 11, 8, tzinfo=ZoneInfo('Asia/Seoul'))
        later = datetime(2026, 11, 13, tzinfo=ZoneInfo('Asia/Seoul'))
        fewer = [row for row in self.ROWS if row['date'] <= '2026-11-06']
        with tempfile.TemporaryDirectory() as d, patch.object(review, 'FILE', Path(d) / 'audit.json'):
            started = self.run_audit(d, first, fewer)
            self.assertEqual(sorted(started[0]['evaluation']['checkpoints']), ['1'])
            updated = self.run_audit(d, later, self.ROWS)
        evaluation = updated[0]['evaluation']
        self.assertEqual(sorted(evaluation['checkpoints']), ['1', '3'])
        self.assertEqual(evaluation['checkpoints']['1']['date'], '2026-11-06')
        self.assertEqual(evaluation['checkpoints']['3']['return_pct'], 20)

    def test_incomplete_last_row_still_uses_completed_sessions(self):
        first = datetime(2026, 11, 12, tzinfo=ZoneInfo('Asia/Seoul'))
        rows = self.ROWS + [{'date': '2026-11-11', 'close': None,
                             'source': 'YAHOO_REGULAR_CLOSE'}]
        with tempfile.TemporaryDirectory() as d, patch.object(review, 'FILE', Path(d) / 'audit.json'):
            records = self.run_audit(d, first, rows)
        self.assertEqual(sorted(records[0]['evaluation']['checkpoints']), ['1', '3'])
        self.assertEqual(records[0]['evaluation']['base_close'], 100)

    def test_empty_existing_evaluation_is_filled_normally(self):
        with tempfile.TemporaryDirectory() as d, patch.object(review, 'FILE', Path(d) / 'audit.json'):
            records = self.run_audit(d, datetime(2026, 11, 12, tzinfo=ZoneInfo('Asia/Seoul')), self.ROWS)
        self.assertEqual(sorted(records[0]['evaluation']['checkpoints']), ['1', '3'])


class LenientReviewLookupTests(unittest.TestCase):
    def test_falls_back_to_completed_rows_when_strict_lookup_is_empty(self):
        calls = []

        def fake(code, now=None, **kwargs):
            calls.append(kwargs.get('allow_missing_close', False))
            return [] if not kwargs.get('allow_missing_close') else [
                {'date': '2026-11-12', 'close': 100, 'source': 'YAHOO_REGULAR_CLOSE'}]

        with tempfile.TemporaryDirectory() as d, patch.object(review, 'FILE', Path(d) / 'audit.json'), patch.object(review, 'get_price_history', side_effect=fake):
            records = review.track_rejections(
                [{'name': 'x', 'code': '298690', 'stage': 'chart', 'reason': 'trend'}],
                now=datetime(2026, 11, 12, tzinfo=ZoneInfo('Asia/Seoul')))
        self.assertEqual(calls, [False, True])
        self.assertEqual(records[0]['evaluation']['status'], 'tracking')


if __name__ == '__main__':
    unittest.main()
