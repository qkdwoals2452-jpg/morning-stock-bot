"""ORION 4단계: 투자 유치·펀딩 라운드 CAPEX 오탐 차단 + '분석 종목 0개' 헛알림 차단.

2026-12-30 실전 헛알림:
  "취침 전 음료 만든 로맨시브, 올해 40억원 투자 유치...누적 51억원"
  (유형 CAPEX / 사건 점수 80 1차 → 1분 뒤 2차 '분석 종목 0개')

1) 비상장·스타트업의 투자 유치/펀딩 라운드는 상장사 설비투자(CAPEX)가 아니다.
2) 실제 국내 상장사의 설비투자·신공장·시설투자 결정은 그대로 CAPEX로 남는다.
3) 국내 상장사 직접 매칭(candidate_codes)도 의도된 예외(거시·지정학·레이더 촉매)도
   없는 기사는 1차·2차 텔레그램 알림을 보내지 않고 스킵 사유를 로그로 남긴다.
"""
import contextlib
import io
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from breaking_event_gate import headline_action
from breaking_news import (alert_anchor, domestic_listed_codes, process,
                           radar_catalyst, scan)
from event_engine import build_events, calc_event_score
from event_understanding_engine import is_funding_round_context, understand_event

NOW = datetime(2026, 12, 30, 2, 0, tzinfo=timezone.utc)  # 2026-12-30 11:00 KST
ROMANSIVE_TITLE = '취침 전 음료 만든 로맨시브, 올해 40억원 투자 유치...누적 51억원'
UNLINKED_CAPEX_TITLE = '부산음료, 신규 공장에 150억원 투자 결정'
RADAR_CATALYST_TITLE = 'GE버노바, 변압기 공장에 1조원 투자 결정'
LISTED_CAPEX_TITLE = '삼성전기, 신규 공장에 150억원 투자 결정'


def article(title, minutes=2, **changes):
    return dict({'title': title, 'summary': '', 'market': 'KR',
                 'source': '한국경제_경제', 'link': 'https://example.com/news/1',
                 'published_at': (NOW - timedelta(minutes=minutes)).isoformat()}, **changes)


def sent_state():
    return {'version': 1, 'records': [],
            'activation': {'phase': 'sent', 'phase_at': NOW.isoformat()},
            'initialized_at': (NOW - timedelta(hours=1)).isoformat()}


class FundingRoundCapexTests(unittest.TestCase):
    def test_romansive_headline_is_zero_score_and_gate_blocked(self):
        item = article(ROMANSIVE_TITLE)
        self.assertTrue(is_funding_round_context(ROMANSIVE_TITLE))
        result = understand_event(item)
        self.assertFalse(result['is_real_event'])
        self.assertEqual(result['event_type'], 'NO_EVENT')
        self.assertEqual(calc_event_score(item)[0], 0)
        self.assertEqual(build_events([dict(item)]), [])
        self.assertFalse(headline_action(
            {'event_title': ROMANSIVE_TITLE, 'event_type': 'CAPEX'}))

    def test_korean_funding_round_titles_are_not_capex(self):
        for title in [
            '로맨시브, 시리즈A 40억원 투자 유치',
            '로맨시브, 40억원 프리A 투자 유치',
            '로맨시브, 시드 라운드 투자 유치',
            '로맨시브, 40억원 투자받았다',
        ]:
            with self.subTest(title=title):
                item = article(title)
                self.assertTrue(is_funding_round_context(title))
                self.assertNotEqual(understand_event(item)['event_type'], 'CAPEX')
                self.assertEqual(calc_event_score(item)[0], 0)
                self.assertFalse(headline_action(
                    {'event_title': title, 'event_type': 'CAPEX'}))

    def test_english_series_a_funding_is_not_capex(self):
        for title in [
            'Acme Robotics Raises $40 Million in Series A Funding to Invest in New Plant',
            'Startup X raised $100 million in Series B funding to expand production',
            'Acme closes $20 million seed round',
            'Beta Labs Announces $15 Million Series A Round',
        ]:
            with self.subTest(title=title):
                item = article(title, market='US', source='PRNewswire')
                self.assertTrue(is_funding_round_context(title))
                self.assertNotEqual(understand_event(item)['event_type'], 'CAPEX')
                self.assertEqual(calc_event_score(item)[0], 0)
                self.assertFalse(headline_action(
                    {'event_title': title, 'event_type': 'CAPEX'}))

    def test_actual_listed_company_capex_remains(self):
        for title in [
            '기아, 화성에 4조원 투자해 신공장 착수',
            '삼성전자, 평택에 30조원 설비투자 확정',
            '대덕전자, 5040억원 규모 신규 시설투자 결정',
        ]:
            with self.subTest(title=title):
                item = article(title, market='KR')
                self.assertFalse(is_funding_round_context(title))
                result = understand_event(item)
                self.assertTrue(result['is_real_event'])
                self.assertEqual(result['event_type'], 'CAPEX')
                self.assertEqual(calc_event_score(item)[0], 80)
                self.assertTrue(headline_action(
                    {'event_title': title, 'event_type': 'CAPEX'}))

    def test_existing_controls_are_not_funding(self):
        for title in [
            '엔비디아, 데이터센터에 50억달러 투자 결정',
            'Bombardier to Invest $270 Million in U.S. Expansion',
            'Axon Invests $1.2 Billion in Skydio to Build the Future of Drone as First Responder',
        ]:
            with self.subTest(title=title):
                self.assertFalse(is_funding_round_context(title))
                self.assertEqual(understand_event(article(title))['event_type'], 'CAPEX')


class ZeroStockAlertGuardTests(unittest.TestCase):
    def test_unlinked_capex_article_is_skipped_with_reason_log(self):
        state = sent_state()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            added, baseline = scan(state, [article(UNLINKED_CAPEX_TITLE)], NOW)
        self.assertEqual((added, baseline), (0, 0))
        self.assertEqual(state['records'], [])
        self.assertIn('BREAKING NO-LINK SKIP', output.getvalue())
        self.assertIn('부산음료', output.getvalue())

    def test_romansive_article_never_queued_or_sent(self):
        state = sent_state()
        send = Mock()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            report = process(state, Mock(), [article(ROMANSIVE_TITLE)], NOW, send, Mock())
        self.assertEqual((report['new'], report['notices'], report['analyses']), (0, 0, 0))
        self.assertEqual(state['records'], [])
        send.assert_not_called()

    def test_listed_company_candidate_passes_anchor_and_queues(self):
        state = sent_state()
        added, baseline = scan(state, [article(LISTED_CAPEX_TITLE)], NOW)
        self.assertEqual((added, baseline), (1, 0))
        self.assertEqual(len(state['records']), 1)
        event = state['records'][0]['event']
        self.assertEqual(domestic_listed_codes(event), ['009150'])
        self.assertEqual(alert_anchor(event, NOW), 'DOMESTIC_LISTED')

    def test_radar_catalyst_exception_still_queues(self):
        state = sent_state()
        item = article(RADAR_CATALYST_TITLE)
        events = build_events([dict(item)])
        self.assertTrue(events)
        self.assertTrue(radar_catalyst(events[0], NOW))
        self.assertEqual(alert_anchor(events[0], NOW), 'RADAR_CATALYST')
        added, baseline = scan(state, [item], NOW)
        self.assertEqual((added, baseline), (1, 0))
        self.assertEqual(len(state['records']), 1)

    def test_macro_and_geopolitical_exception_types_pass_anchor(self):
        for event_type in ('FOMC', 'POLICY', 'GEOPOLITICAL', 'DEFENSE_ORDER'):
            with self.subTest(event_type=event_type):
                self.assertEqual(alert_anchor({'event_type': event_type, 'articles': []}),
                                 'EXCEPTION_TYPE')

    def test_ready_record_without_link_is_suppressed_without_sending(self):
        item = article(UNLINKED_CAPEX_TITLE)
        event = build_events([dict(item)])[0]
        state = sent_state()
        state['records'] = [{
            'id': 'legacy', 'seen_at': NOW.isoformat(), 'event': event,
            'notice': {'phase': 'ready', 'phase_at': NOW.isoformat()},
            'analysis': {'phase': 'ready', 'attempts': 0}}]
        send = Mock()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            report = process(state, Mock(), [], NOW, send, Mock())
        send.assert_not_called()
        self.assertEqual(report['notices'], 0)
        self.assertEqual(state['records'][0]['notice']['phase'], 'suppressed')
        self.assertEqual(state['records'][0]['analysis']['phase'], 'suppressed')
        self.assertIn('BREAKING NO-LINK SUPPRESS', output.getvalue())

    def test_sent_notice_without_link_skips_zero_stock_followup(self):
        item = article(UNLINKED_CAPEX_TITLE)
        event = build_events([dict(item)])[0]
        state = sent_state()
        state['records'] = [{
            'id': 'legacy-sent', 'seen_at': NOW.isoformat(), 'event': event,
            'notice': {'phase': 'sent', 'phase_at': NOW.isoformat()},
            'analysis': {'phase': 'ready', 'attempts': 0}}]
        send, analyze = Mock(), Mock()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            report = process(state, Mock(), [], NOW, send, analyze)
        send.assert_not_called()
        analyze.assert_not_called()
        self.assertEqual(report['analyses'], 0)
        self.assertEqual(state['records'][0]['analysis']['phase'], 'suppressed')
        self.assertIn('BREAKING NO-LINK FOLLOWUP SKIP', output.getvalue())


if __name__ == '__main__':
    unittest.main()
