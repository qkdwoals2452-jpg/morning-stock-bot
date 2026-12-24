"""52주 고점 대비 -60% 이하 '관찰 목록' 테스트.

관찰 목록은 추천(ranked·selected_count·점수)과 분리된 참고 기록이어야 한다.
"""
import contextlib
import importlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import main as main_module
from config import DRAWDOWN_WATCH_GAP, DRAWDOWN_WATCH_LIMIT, MARKET_MIN_TRADING_VALUE
from telegram_bot import format_drawdown_watch, send_telegram

ARTICLE = {'title': '포스코DX, AI 기업 인핸스에 20억 투자',
           'summary': '', 'market': 'KR', 'source': 'fixture'}
STOCK = {'name': '포스코DX', 'code': '022100', 'sector': '소프트웨어'}


def watch_item(**overrides):
    item = {'name': '서진시스템', 'code': '178320', 'themes': ['전력기기'],
            'high_52w_gap': -71.2, 'current': 12340.0,
            'trading_value': 405_0000_0000, 'low_trading_value': False}
    item.update(overrides)
    return item


class DrawdownWatchCollectionTests(unittest.TestCase):
    def setUp(self):
        self.status = {'drawdown_watch': []}
        self.chart = {'score': 0, 'details': {'high_52w_gap': -71.2, 'current': 12340.0}}
        self.market = {'score': 0, 'trading_value': 405_0000_0000}

    def test_records_name_code_theme_gap_price_and_trading_value(self):
        item = main_module.record_drawdown_watch(
            self.status, STOCK, 'AI', self.chart, self.market)
        self.assertEqual(item['name'], '포스코DX')
        self.assertEqual(item['code'], '022100')
        self.assertEqual(item['themes'], ['AI'])
        self.assertEqual(item['high_52w_gap'], -71.2)
        self.assertEqual(item['current'], 12340.0)
        self.assertEqual(item['trading_value'], 405_0000_0000)
        self.assertFalse(item['low_trading_value'])
        self.assertEqual(self.status['drawdown_watch'], [item])

    def test_duplicate_code_is_merged_not_repeated(self):
        main_module.record_drawdown_watch(self.status, STOCK, 'AI', self.chart, self.market)
        main_module.record_drawdown_watch(self.status, STOCK, '바이오', self.chart, self.market)
        main_module.record_drawdown_watch(self.status, STOCK, 'AI', self.chart, self.market)
        self.assertEqual(len(self.status['drawdown_watch']), 1)
        self.assertEqual(self.status['drawdown_watch'][0]['themes'], ['AI', '바이오'])

    def test_low_trading_value_is_flagged(self):
        market = {'score': 0, 'trading_value': MARKET_MIN_TRADING_VALUE - 1}
        item = main_module.record_drawdown_watch(self.status, STOCK, 'AI', self.chart, market)
        self.assertTrue(item['low_trading_value'])
        exact = main_module.record_drawdown_watch(
            {'drawdown_watch': []}, {'name': '한화시스템', 'code': '272210'}, 'AI',
            self.chart, {'trading_value': MARKET_MIN_TRADING_VALUE})
        self.assertFalse(exact['low_trading_value'])

    def test_missing_numbers_stay_none_instead_of_invented(self):
        chart = {'details': {'high_52w_gap': -60.0, 'current': None}}
        item = main_module.record_drawdown_watch(
            self.status, STOCK, None, chart, {'trading_value': None})
        self.assertIsNone(item['current'])
        self.assertIsNone(item['trading_value'])
        self.assertFalse(item['low_trading_value'])
        self.assertEqual(item['themes'], [])

    def test_watch_is_sorted_by_deepest_drawdown_and_does_not_mutate_input(self):
        first = watch_item(code='A', high_52w_gap=-61.0)
        second = watch_item(code='B', high_52w_gap=-88.5)
        items = [first, second]
        ordered = main_module.sort_drawdown_watch(items)
        self.assertEqual([item['code'] for item in ordered], ['B', 'A'])
        self.assertEqual(items, [first, second])

    def test_missing_gap_sorts_last(self):
        ordered = main_module.sort_drawdown_watch(
            [watch_item(code='A', high_52w_gap=None), watch_item(code='B', high_52w_gap=-70.0)])
        self.assertEqual([item['code'] for item in ordered], ['B', 'A'])

    def test_threshold_constant_is_minus_sixty(self):
        self.assertEqual(DRAWDOWN_WATCH_GAP, -60)


class RunRouteHarness:
    """main.run()을 목으로 돌려 차트 게이트 → 관찰 목록 연결을 확인한다."""

    def run_route(self, high_52w_gap=-10, trading_value=405_0000_0000,
                  track_history=False, doubled_theme=False):
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                Path('corp_code.csv').write_text('stock_code,corp_code\n022100,00126380\n')
                for name in ('main', 'finance_engine', 'quality_engine'):
                    sys.modules.pop(name, None)
                module = importlib.import_module('main')
                finance_module = importlib.import_module('finance_engine')
                finance = Mock(return_value={'score': 10, 'exclude': False,
                                             'op_margin': 8, 'debt_ratio': 50})
                tracker = Mock()
                calls = dict(
                    load_korean_stocks=Mock(return_value=[dict(STOCK)]),
                    get_us_news=Mock(return_value=[]),
                    get_korea_news=Mock(return_value=[dict(ARTICLE)]),
                    update_backtest_prices=Mock(), save_today_result=Mock(),
                    save_recommendations=Mock(), get_project_status=Mock(return_value={}),
                    send_telegram=Mock(), save_prediction=Mock(),
                    track_rejections=tracker,
                    get_market_score=Mock(return_value={'score': 0,
                                                        'trading_value': trading_value}),
                    get_chart_score=Mock(return_value={'score': 0, 'memo': '차트 중립',
                                                       'details': {'high_52w_gap': high_52w_gap,
                                                                   'current': 12340.0,
                                                                   'ma120': 9000.0}}),
                    get_learning_score=Mock(return_value={'score': 0}),
                    get_news_impact_score=Mock(return_value={'score': 70, 'exclude': False}),
                    pass_theme_sector_filter=Mock(return_value=(True, '')),
                )
                if doubled_theme:
                    original = module.build_analysis_routes

                    def duplicated(events, themes, stocks, news, limit):
                        routes = original(events, themes, stocks, news, limit)
                        copies = []
                        for route in routes:
                            copy = dict(route)
                            copy['name'] = route['name'] + '·확장'
                            copies.append(copy)
                        return routes + copies

                    calls['build_analysis_routes'] = Mock(side_effect=duplicated)
                # 단위 테스트에서는 섹터 레이더의 외부 시세 조회를 끈다.
                with patch.multiple(module, **calls), \
                        patch.dict(os.environ, {'ORION_SECTOR_RADAR_ENABLED': '0'}), \
                        patch.object(finance_module, 'get_finance_score', finance), \
                        contextlib.redirect_stdout(io.StringIO()):
                    results, status = module.run(news_override=[dict(ARTICLE)],
                                                 notify=False, track_history=track_history)
                return results, status['analysis_status'], tracker
            finally:
                os.chdir(previous)
                for name in ('main', 'finance_engine', 'quality_engine'):
                    sys.modules.pop(name, None)


class DrawdownWatchRunTests(RunRouteHarness, unittest.TestCase):
    def test_minus_sixty_is_excluded_from_recommendation_but_watched(self):
        results, status, _ = self.run_route(high_52w_gap=-60.0)
        self.assertEqual(results, [])
        self.assertEqual(status['selected_count'], 0)
        self.assertEqual(status['analyzed_count'], 1)
        watch = status['drawdown_watch']
        self.assertEqual(len(watch), 1)
        self.assertEqual(watch[0]['code'], '022100')
        self.assertEqual(watch[0]['name'], '포스코DX')
        self.assertEqual(watch[0]['high_52w_gap'], -60.0)
        self.assertEqual(watch[0]['current'], 12340.0)
        self.assertEqual(watch[0]['trading_value'], 405_0000_0000)
        self.assertTrue(watch[0]['themes'])
        self.assertIn({'name': '포스코DX', 'code': '022100', 'stage': 'chart',
                       'reason': '52주 고점 대비 -60% 이하'},
                      [{key: item.get(key) for key in ('name', 'code', 'stage', 'reason')}
                       for item in status['excluded']])

    def test_deeper_drawdown_is_also_watched(self):
        results, status, _ = self.run_route(high_52w_gap=-88.5)
        self.assertEqual(results, [])
        self.assertEqual([item['code'] for item in status['drawdown_watch']], ['022100'])

    def test_minus_fifty_nine_point_nine_still_passes_and_is_not_watched(self):
        results, status, _ = self.run_route(high_52w_gap=-59.9)
        self.assertEqual(status['drawdown_watch'], [])
        self.assertEqual(status['selected_count'], 1)
        self.assertEqual(results[0]['ranked'][0]['code'], '022100')

    def test_watch_does_not_leak_into_score_or_ranking(self):
        results, status, _ = self.run_route(high_52w_gap=-75.0)
        self.assertEqual(results, [])
        self.assertEqual(status['selected_count'], 0)
        self.assertNotIn('final_score', status['drawdown_watch'][0])
        self.assertNotIn('grade', status['drawdown_watch'][0])
        self.assertEqual(status['analyzed_count'], 1)

    def test_same_code_from_two_themes_is_recorded_once(self):
        _, status, _ = self.run_route(high_52w_gap=-75.0, doubled_theme=True)
        self.assertEqual(len(status['drawdown_watch']), 1)
        self.assertEqual(status['drawdown_watch'][0]['code'], '022100')
        self.assertEqual(len(status['drawdown_watch'][0]['themes']), 2)

    def test_rejection_tracking_still_receives_the_excluded_stock(self):
        _, status, tracker = self.run_route(high_52w_gap=-70.0, track_history=True)
        tracker.assert_called_once()
        tracked = tracker.call_args.args[0]
        self.assertIn('022100', [item['code'] for item in tracked])
        self.assertIn('52주 고점 대비 -60% 이하',
                      [item['reason'] for item in tracked if item['code'] == '022100'])
        self.assertEqual(status['drawdown_watch'][0]['code'], '022100')


class DrawdownWatchTelegramTests(unittest.TestCase):
    def render(self, project_status):
        messages = []
        with patch('telegram_bot.send_message', side_effect=messages.append), \
                patch('telegram_bot.time.sleep'):
            send_telegram([], project_status)
        return ''.join(messages)

    def analysis(self, watch):
        return {'news_count': 100, 'strong_event_count': 3, 'analyzed_count': 7,
                'selected_count': 0, 'excluded': [], 'drawdown_watch': watch}

    def test_section_lists_watch_items_with_terms(self):
        text = self.render({'saved_days': 1, 'saved_themes': 0,
                            'analysis_status': self.analysis([watch_item()])})
        self.assertIn('📉 52주 -60% 이하 관찰 목록', text)
        self.assertIn('추천 탈락', text)
        self.assertIn('관찰 1종목', text)
        self.assertIn('서진시스템 (178320)', text)
        self.assertIn('고점 대비 -71.2%', text)
        self.assertIn('12,340원', text)
        self.assertIn('거래대금 405억원', text)
        self.assertIn('테마: 전력기기', text)

    def test_empty_watch_prints_no_section(self):
        for watch in ([], None):
            with self.subTest(watch=watch):
                text = self.render({'saved_days': 1, 'saved_themes': 0,
                                    'analysis_status': self.analysis(watch)})
                self.assertNotIn('📉', text)
                self.assertNotIn('52주 -60%', text)

    def test_status_without_analysis_still_omits_empty_section(self):
        text = self.render({'saved_days': 1, 'saved_themes': 0})
        self.assertNotIn('📉', text)

    def test_display_limit_and_remaining_count(self):
        watch = [watch_item(code=str(1000 + index), name=f'종목{index}',
                            high_52w_gap=-60 - index) for index in range(7)]
        text = self.render({'saved_days': 1, 'saved_themes': 0,
                            'analysis_status': self.analysis(watch)})
        self.assertIn(f'관찰 7종목 중 {DRAWDOWN_WATCH_LIMIT}개 표시', text)
        self.assertEqual(text.count('• '), DRAWDOWN_WATCH_LIMIT)
        self.assertNotIn('종목6', text)

    def test_names_are_html_escaped(self):
        text = self.render({'saved_days': 1, 'saved_themes': 0,
                            'analysis_status': self.analysis([
                                watch_item(name='삼성<전기>', themes=['전력<기기>'])])})
        self.assertIn('삼성&lt;전기&gt;', text)
        self.assertIn('전력&lt;기기&gt;', text)
        self.assertNotIn('<전기>', text)

    def test_low_trading_value_is_labelled(self):
        text = self.render({'saved_days': 1, 'saved_themes': 0,
                            'analysis_status': self.analysis([
                                watch_item(trading_value=5_0000_0000,
                                           low_trading_value=True)])})
        self.assertIn('30억 미만', text)
        self.assertIn('유동성 부족 참고', text)

    def test_missing_values_are_not_invented(self):
        text = self.render({'saved_days': 1, 'saved_themes': 0,
                            'analysis_status': self.analysis([
                                watch_item(current=None, trading_value=None,
                                           high_52w_gap=None)])})
        self.assertIn('낙폭 확인불가', text)
        self.assertIn('거래대금 확인불가', text)
        self.assertNotIn('현재가', text)

    def test_format_function_returns_empty_string_for_no_items(self):
        self.assertEqual(format_drawdown_watch([]), '')
        self.assertEqual(format_drawdown_watch(None), '')


if __name__ == '__main__':
    unittest.main()
