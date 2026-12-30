import contextlib
from datetime import datetime, timedelta, timezone
import importlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests
import stock_engine


def table(rows=None):
    rows = rows if rows is not None else [('원익', '032940', '반도체'), ('신규회사', '0123A0', '전자')]
    return '<table><tr><th>회사명</th><th>종목코드</th><th>업종</th></tr>' + ''.join(
        '<tr>' + ''.join(f'<td>{value}</td>' for value in row) + '</tr>' for row in rows
    ) + '</table>'


def response(html=None):
    return Mock(text=table() if html is None else html)


NOW = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)


class KrxStartupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.cache = Path(self.temporary.name) / 'data' / 'krx_stocks.json'

    def tearDown(self):
        self.temporary.cleanup()

    def load(self, responses, cache=None, now=NOW):
        sequence = list(responses)
        position = {'index': 0}

        def next_response(*args, **kwargs):
            item = sequence[min(position['index'], len(sequence) - 1)]
            position['index'] += 1
            if isinstance(item, Exception):
                raise item
            return item

        with patch.object(stock_engine.requests, 'get', side_effect=next_response) as get, \
                patch.object(stock_engine.time, 'sleep') as sleep, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            result = stock_engine.load_korean_stocks(cache=cache or self.cache, now=now)
        return result, get, sleep, output.getvalue()

    def test_valid_table_preserves_numeric_and_alphanumeric_codes(self):
        result, get, sleep, _ = self.load([response()])
        self.assertEqual([row['code'] for row in result], ['032940', '0123A0'])
        self.assertEqual(result[0]['name'], '원익')
        self.assertEqual(result[0]['sector'], '반도체')
        get.assert_called_once()
        sleep.assert_not_called()
        self.assertEqual(stock_engine.last_load_status()['source'], 'live')
        self.assertIsNone(stock_engine.last_load_status()['degraded'])

    def test_successful_list_is_cached_for_the_next_run(self):
        self.load([response()])
        payload = json.loads(self.cache.read_text())
        self.assertEqual(len(payload['stocks']), 2)
        self.assertEqual(datetime.fromisoformat(payload['saved_at']), NOW)

    def test_timeout_retries_and_recovers(self):
        result, get, sleep, output = self.load([requests.ReadTimeout('sensitive URL'), response()])
        self.assertEqual(len(result), 2)
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once()
        self.assertNotIn('sensitive URL', output)

    def test_terminal_failure_returns_empty_degraded_universe_instead_of_raising(self):
        with patch.object(stock_engine.requests, 'get',
                          side_effect=requests.ReadTimeout('secret')), \
                patch.object(stock_engine.time, 'sleep') as sleep, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            result = stock_engine.load_korean_stocks(cache=self.cache, now=NOW)
        self.assertEqual(result, [])
        self.assertEqual(sleep.call_count, stock_engine.KRX_ATTEMPTS - 1)
        status = stock_engine.last_load_status()
        self.assertEqual(status['degraded'], 'krx_unavailable')
        self.assertEqual(status['source'], 'none')
        self.assertEqual(status['error'], 'ReadTimeout')
        self.assertEqual(status['attempts'], stock_engine.KRX_ATTEMPTS)
        self.assertNotIn('secret', output.getvalue())

    def test_invalid_tables_are_never_used_as_stock_universe(self):
        invalid = [
            '<html>maintenance</html>',
            '<table><tr><th>회사명</th></tr><tr><td>원익</td></tr></table>',
            table([]), table([('', '032940', '반도체')]),
            table([('원익', '032940.0', '반도체')]),
            table([('원익', '1234567', '반도체')]),
            table([('원익', 'abcd', '반도체')]),
            table([('원익', '032940', '반도체'), ('다른회사', '032940', '전자')]),
        ]
        for html in invalid:
            with self.subTest(html=html):
                result, get, _, _ = self.load([response(html)])
                self.assertEqual(result, [])
                self.assertEqual(stock_engine.last_load_status()['degraded'], 'krx_unavailable')
                self.assertEqual(get.call_count, stock_engine.KRX_ATTEMPTS)

    def test_http_error_is_checked_and_redacted(self):
        res = response()
        res.raise_for_status.side_effect = requests.HTTPError('secret request URL')
        with patch.object(stock_engine.requests, 'get', return_value=res) as get, \
                patch.object(stock_engine.time, 'sleep'), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            result = stock_engine.load_korean_stocks(cache=self.cache, now=NOW)
        self.assertEqual(result, [])
        self.assertEqual(get.call_count, stock_engine.KRX_ATTEMPTS)
        self.assertEqual(stock_engine.last_load_status()['error'], 'HTTPError')
        self.assertNotIn('secret request URL', output.getvalue())

    def test_invalid_first_response_can_recover(self):
        result, get, _, _ = self.load([response('<html>maintenance</html>'), response()])
        self.assertEqual(len(result), 2)
        self.assertEqual(get.call_count, 2)

    def test_official_refresh_only_recovers_same_issuer_missing_sector(self):
        first = response(table([('원익', '032940', ''), ('신규회사', '0123A0', '')]))
        retry = response(table([('원익', '032940', '반도체'), ('다른회사', '0123A0', '전자')]))
        result, get, _, _ = self.load([first, retry])
        self.assertEqual([row['sector'] for row in result], ['반도체', ''])
        self.assertEqual(get.call_count, 2)

    def test_numeric_code_padding(self):
        result, _, _, _ = self.load([response(table([('회사', '5930', '전자')]))])
        self.assertEqual(result[0]['code'], '005930')

    def test_last_success_cache_carries_the_run_when_krx_is_down(self):
        self.load([response()])
        result, get, _, _ = self.load([requests.ConnectionError('dns')], now=NOW + timedelta(days=3))
        self.assertEqual([row['code'] for row in result], ['032940', '0123A0'])
        self.assertEqual(get.call_count, stock_engine.KRX_ATTEMPTS)
        status = stock_engine.last_load_status()
        self.assertEqual(status['source'], 'cache')
        self.assertEqual(status['degraded'], 'krx_unavailable')
        self.assertEqual(status['count'], 2)

    def test_expired_or_corrupt_cache_is_not_trusted(self):
        self.load([response()])
        for saved_at, body in (
                ((NOW - timedelta(days=8)).isoformat(), None),
                ('not-a-date', None),
                (NOW.isoformat(), '{"saved_at": "%s", "stocks": []}' % NOW.isoformat()),
                (NOW.isoformat(), 'broken json')):
            with self.subTest(saved_at=saved_at):
                if body is None:
                    payload = json.loads(self.cache.read_text())
                    payload['saved_at'] = saved_at
                    self.cache.write_text(json.dumps(payload))
                else:
                    self.cache.write_text(body)
                result, _, _, _ = self.load([requests.ConnectionError('dns')])
                self.assertEqual(result, [])
                self.assertEqual(stock_engine.last_load_status()['source'], 'none')

    def test_degraded_universe_keeps_news_event_and_notice_paths_running(self):
        previous = os.getcwd()
        modules = ('main', 'finance_engine', 'quality_engine')
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                Path('corp_code.csv').write_text('stock_code,corp_code\n005930,00126380\n')
                for name in modules:
                    sys.modules.pop(name, None)
                main = importlib.import_module('main')
                downstream = {name: Mock() for name in (
                    'get_us_news', 'get_korea_news', 'update_backtest_prices',
                    'save_recommendations', 'save_today_result', 'save_prediction', 'send_telegram')}
                downstream['get_us_news'].return_value = []
                downstream['get_korea_news'].return_value = []
                downstream['get_project_status'] = Mock(return_value={})
                status = {'degraded': 'krx_unavailable', 'source': 'none',
                          'attempts': 3, 'error': 'ReadTimeout', 'cached_at': None, 'count': 0}
                with patch.multiple(main, **downstream), \
                        patch.dict(os.environ, {'ORION_SECTOR_RADAR_ENABLED': '0', 'ORION_DART_DISCLOSURES': '0'}), \
                        patch.object(main, 'load_korean_stocks', return_value=[]), \
                        patch.object(main, 'last_load_status', return_value=status), \
                        contextlib.redirect_stdout(io.StringIO()):
                    _, project_status = main.run()
                downstream['get_us_news'].assert_called_once()
                downstream['get_korea_news'].assert_called_once()
                downstream['send_telegram'].assert_called_once()
                self.assertEqual(project_status['degraded'], 'krx_unavailable')
                self.assertEqual(project_status['degraded_detail']['error'], 'ReadTimeout')
            finally:
                os.chdir(previous)
                for name in modules:
                    sys.modules.pop(name, None)


if __name__ == '__main__':
    unittest.main()
