"""ORION 진입 시점 개선(1·2·3번) 회귀 테스트.

1) 기준가 정상화: 발송 시점 실시간가(signal_price)·다음 거래일 시가(next_open_price)
2) 추격매수 필터: 발송 시점 +7% 이상은 '이미 급등·관찰'로 분리
3) 실행 시각: 장 전 08:20 KST 스케줄 + 장중 DART 공시 감시 워크플로
"""
import contextlib
import copy
from datetime import date, datetime, time, timedelta, timezone
import importlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import backtest_engine as bt
import dart_disclosure_scanner as ds
import dart_intraday_watch as watcher
import main as main_module
from config import CHASE_FILTER_CHANGE_RATE, CHASE_WATCH_LIMIT
from performance_validation_engine import completed_performance
from telegram_bot import format_chase_watch, send_telegram

KST = ZoneInfo("Asia/Seoul")
ROOT = Path(__file__).resolve().parent


def polling_payload(*, price="79,400", ratio="2.27", status="OPEN",
                    traded_at="2026-12-30T12:34:50+09:00", tradable="tradable"):
    return {"pollingInterval": 70000, "datas": [{
        "itemCode": "272210", "stockName": "한화시스템", "closePrice": price,
        "fluctuationsRatio": ratio, "marketStatus": status,
        "localTradedAt": traded_at, "tradableStatus": tradable,
        "tradeStopType": {"code": "1", "name": "TRADING"}}]}


def live_quote(price=79400, rate=2.27, traded_at="2026-12-30T12:34:50+09:00"):
    return {"price": price, "change_rate": rate, "source": "NAVER_POLLING_REALTIME",
            "traded_at": traded_at, "market_status": "OPEN",
            "status": "available", "reason": "ok"}


def premarket_quote():
    return {"price": None, "change_rate": None, "source": None,
            "traded_at": "2026-12-29T15:30:00+09:00", "market_status": "CLOSE",
            "status": "unavailable", "reason": "pre_market_before_open"}


class LiveQuoteTests(unittest.TestCase):
    def fetch(self, payload, now, code="272210", **kwargs):
        response = Mock()
        response.raise_for_status = Mock()
        response.json = Mock(return_value=payload)
        with patch.object(bt.requests, "get", return_value=response) as get:
            quote = bt.fetch_live_quote(code, now=now, **kwargs)
        return quote, get

    def test_intraday_open_quote_is_signal_price(self):
        now = datetime(2026, 12, 30, 12, 34, 50, tzinfo=KST)
        quote, get = self.fetch(polling_payload(), now)
        self.assertEqual(quote["status"], "available")
        self.assertEqual(quote["price"], 79400.0)
        self.assertEqual(quote["change_rate"], 2.27)
        self.assertEqual(quote["source"], bt.LIVE_QUOTE_SOURCE)
        self.assertEqual(quote["traded_at"], "2026-12-30T12:34:50+09:00")
        self.assertEqual(quote["reason"], "ok")
        self.assertIn("/domestic/stock/272210", get.call_args.args[0])

    def test_pre_market_returns_null_with_reason_not_previous_close(self):
        now = datetime(2026, 12, 30, 8, 20, tzinfo=KST)
        payload = polling_payload(price="79,300", ratio="1.02", status="CLOSE",
                                  traded_at="2026-12-29T20:00:00+09:00")
        quote, _ = self.fetch(payload, now)
        self.assertIsNone(quote["price"])
        self.assertEqual(quote["status"], "unavailable")
        self.assertEqual(quote["reason"], "pre_market_before_open")

    def test_holiday_without_today_trade_returns_no_today_trade(self):
        now = datetime(2027, 1, 1, 12, 0, tzinfo=KST)
        payload = polling_payload(status="CLOSE", traded_at="2026-12-30T15:30:00+09:00")
        quote, _ = self.fetch(payload, now)
        self.assertIsNone(quote["price"])
        self.assertEqual(quote["reason"], "no_today_trade")

    def test_after_close_today_close_is_valid_signal_price(self):
        now = datetime(2026, 12, 30, 16, 0, tzinfo=KST)
        payload = polling_payload(price="81,300", ratio="2.52", status="CLOSE",
                                  traded_at="2026-12-30T15:30:00+09:00")
        quote, _ = self.fetch(payload, now)
        self.assertEqual(quote["status"], "available")
        self.assertEqual(quote["price"], 81300.0)

    def test_closed_market_status_during_session_is_not_a_live_trade(self):
        now = datetime(2026, 12, 30, 10, 0, tzinfo=KST)
        payload = polling_payload(status="CLOSE", traded_at="2026-12-30T09:00:00+09:00")
        quote, _ = self.fetch(payload, now)
        self.assertIsNone(quote["price"])
        self.assertEqual(quote["reason"], "not_regular_session")

    def test_untradable_stock_is_not_used_as_signal(self):
        now = datetime(2026, 12, 30, 10, 0, tzinfo=KST)
        payload = polling_payload(traded_at="2026-12-30T09:00:00+09:00",
                                  tradable="not-tradable")
        quote, _ = self.fetch(payload, now)
        self.assertIsNone(quote["price"])
        self.assertEqual(quote["reason"], "not_tradable")

    def test_network_failure_is_fail_safe(self):
        now = datetime(2026, 12, 30, 10, 0, tzinfo=KST)
        with patch.object(bt.requests, "get", side_effect=OSError("boom")):
            quote = bt.fetch_live_quote("272210", now=now)
        self.assertIsNone(quote["price"])
        self.assertEqual(quote["reason"], "quote_unavailable")

    def test_invalid_code_makes_no_request(self):
        with patch.object(bt.requests, "get") as get:
            quote = bt.fetch_live_quote("ABC", now=datetime(2026, 12, 30, 10, tzinfo=KST))
        self.assertEqual(quote["reason"], "invalid_code")
        get.assert_not_called()

    def test_cache_reuses_one_lookup_per_run(self):
        now = datetime(2026, 12, 30, 10, 0, tzinfo=KST)
        response = Mock()
        response.raise_for_status = Mock()
        response.json = Mock(return_value=polling_payload(traded_at="2026-12-30T10:00:00+09:00"))
        cache = {}
        with patch.object(bt.requests, "get", return_value=response) as get:
            first = bt.fetch_live_quote("272210", now=now, cache=cache)
            second = bt.fetch_live_quote("272210", now=now, cache=cache)
        self.assertEqual(first, second)
        self.assertEqual(get.call_count, 1)


class SignalPriceRecordTests(unittest.TestCase):
    def save(self, stock_extra=None, market=None, when=None):
        stock = {"name": "한화시스템", "code": "272210", "final_score": 85,
                 "grade": "A", "reason": "사건 신호 80점", "market": market or {
                     "close_price": 79300, "price_date": "2026-12-29",
                     "price_source": "YAHOO_REGULAR_CLOSE"}}
        stock.update(stock_extra or {})
        block = {"theme": {"name": "방산", "score": 80, "frequency_score": 6},
                 "ranked": [stock]}
        when = when or datetime(2026, 12, 30, 3, 34, 50, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "test.json")
            with patch.object(bt, "BACKTEST_FILE", path), \
                    patch.object(bt, "datetime", wraps=datetime) as clock:
                clock.now.side_effect = lambda zone: when.astimezone(zone)
                bt.save_recommendations([block])
            return json.loads(Path(path).read_text(encoding="utf-8"))[0]

    def test_signal_quote_becomes_the_return_basis(self):
        item = self.save({"signal_quote": live_quote()})
        self.assertEqual(item["entry_price_schema"], bt.ENTRY_PRICE_SCHEMA)
        self.assertEqual(item["signal_price"], 79400.0)
        self.assertEqual(item["signal_price_status"], "available")
        self.assertEqual(item["signal_price_reason"], "ok")
        self.assertEqual(item["signal_price_source"], "NAVER_POLLING_REALTIME")
        self.assertEqual(item["signal_price_at"], "2026-12-30T12:34:50+09:00")
        self.assertEqual(item["signal_change_rate"], 2.27)
        self.assertEqual(item["prev_close_price"], 79300.0)
        self.assertEqual(item["start_price"], 79300.0)
        self.assertEqual(item["return_basis"], "signal_price")
        self.assertEqual(item["return_basis_price"], 79400.0)
        self.assertEqual(item["current_price"], 79400.0)
        self.assertEqual(item["current_return"], 0.0)
        self.assertEqual(item["signal_return"], 0.0)
        self.assertEqual(item["next_open_status"], "pending")
        self.assertIsNone(item["next_open_price"])

    def test_pre_market_keeps_signal_null_and_waits_for_next_open(self):
        when = datetime(2026, 12, 30, 23, 20, tzinfo=timezone.utc)  # 12-31 08:20 KST
        item = self.save({"signal_quote": premarket_quote()},
                         market={"close_price": 81300, "price_date": "2026-12-30",
                                 "price_source": "YAHOO_REGULAR_CLOSE"}, when=when)
        self.assertEqual(item["date"], "2026-12-31")
        self.assertIsNone(item["signal_price"])
        self.assertEqual(item["signal_price_status"], "unavailable")
        self.assertEqual(item["signal_price_reason"], "pre_market_before_open")
        self.assertEqual(item["return_basis"], "next_open_pending")
        self.assertIsNone(item["return_basis_price"])
        self.assertIsNone(item["current_price"])
        self.assertIsNone(item["current_return"])
        self.assertIsNone(item["highest_price"])

    def test_missing_quote_is_recorded_as_not_collected(self):
        item = self.save()
        self.assertIsNone(item["signal_price"])
        self.assertEqual(item["signal_price_reason"], "not_collected")
        self.assertEqual(item["return_basis"], "next_open_pending")

    def test_legacy_record_still_uses_start_price(self):
        legacy = {"date": "2026-12-30", "start_price": 100}
        self.assertFalse(bt.is_executable_price_item(legacy))
        self.assertEqual(bt.return_basis_price(legacy), 100)
        self.assertIsNone(bt.return_basis_date(legacy))
        pending = {"entry_price_schema": bt.ENTRY_PRICE_SCHEMA,
                   "return_basis": "next_open_pending", "start_price": 100,
                   "signal_price": None, "next_open_price": None}
        self.assertIsNone(bt.return_basis_price(pending))

    def test_stale_previous_close_cannot_overwrite_signal_basis(self):
        item = self.save({"signal_quote": live_quote()})
        before = copy.deepcopy(item)
        self.assertFalse(bt.apply_regular_quote(item, {
            "price": 79300, "date": "2026-12-29", "source": "YAHOO_REGULAR_CLOSE"}))
        self.assertEqual(item, before)

    def test_same_day_close_updates_signal_return(self):
        item = self.save({"signal_quote": live_quote()})
        self.assertTrue(bt.apply_regular_quote(item, {
            "price": 81300, "date": "2026-12-30", "source": "YAHOO_REGULAR_CLOSE"}))
        self.assertEqual(item["current_price"], 81300.0)
        self.assertEqual(item["current_return"], round((81300 - 79400) / 79400 * 100, 2))
        self.assertEqual(item["signal_return"], item["current_return"])
        self.assertEqual(item["return_basis_price"], 79400.0)

    def test_checkpoints_use_signal_price_basis(self):
        item = self.save({"signal_quote": live_quote()})
        rows = [("2026-12-30", 81300), ("2027-01-04", 83000)]
        self.assertEqual(bt.fill_trading_checkpoints(item, rows, "2027-01-04"), 1)
        self.assertEqual(item["result_1d"], round((83000 - 79400) / 79400 * 100, 2))
        self.assertEqual(item["checkpoint_basis"], "signal_price")


class NextOpenTests(unittest.TestCase):
    def premarket_item(self, day="2026-12-29"):
        return {"date": day, "name": "한화시스템", "code": "272210", "theme": "방산",
                "start_price": 79300, "entry_price_schema": bt.ENTRY_PRICE_SCHEMA,
                "signal_price": None, "signal_price_status": "unavailable",
                "signal_price_reason": "pre_market_before_open",
                "next_open_price": None, "next_open_date": None,
                "next_open_source": None, "next_open_status": "pending",
                "return_basis": "next_open_pending", "return_basis_price": None,
                "current_price": None, "current_return": None, "signal_return": None,
                "next_open_return": None, "highest_price": None, "highest_return": None,
                "lowest_price": None, "max_drawdown": None,
                "result_1d": None, "result_3d": None, "result_5d": None,
                "result_10d": None, "result_20d": None, "price_history": [],
                "last_updated": None}

    def signal_item(self, day="2026-12-28", price=79400):
        item = self.premarket_item(day)
        item.update({"signal_price": price, "signal_price_status": "available",
                     "signal_price_reason": "ok", "return_basis": "signal_price",
                     "return_basis_price": price, "current_price": price,
                     "current_return": 0.0, "signal_return": 0.0,
                     "highest_price": price, "highest_return": 0.0,
                     "lowest_price": price, "max_drawdown": 0.0})
        return item

    def test_premarket_item_uses_first_session_open_on_or_after_day(self):
        item = self.premarket_item("2026-12-29")
        rows = [("2026-12-28", 79000), ("2026-12-29", 80000), ("2026-12-30", 81000)]
        self.assertTrue(bt.fill_next_open(item, rows, "2026-12-29"))
        self.assertEqual(item["next_open_date"], "2026-12-29")
        self.assertEqual(item["next_open_price"], 80000.0)
        self.assertEqual(item["next_open_source"], bt.NEXT_OPEN_SOURCE)
        self.assertEqual(item["next_open_status"], "filled")
        self.assertEqual(item["return_basis"], "next_open")
        self.assertEqual(item["return_basis_price"], 80000.0)
        self.assertEqual(item["current_price"], 80000.0)
        self.assertEqual(item["current_return"], 0.0)

    def test_signal_item_takes_following_session_open_as_auxiliary(self):
        item = self.signal_item("2026-12-28")
        rows = [("2026-12-28", 79000), ("2026-12-29", 80000)]
        self.assertTrue(bt.fill_next_open(item, rows, "2026-12-29"))
        self.assertEqual(item["next_open_date"], "2026-12-29")
        self.assertEqual(item["next_open_price"], 80000.0)
        self.assertEqual(item["return_basis"], "signal_price")
        self.assertEqual(item["current_price"], 79400.0)

    def test_missing_first_open_is_not_replaced_by_later_day(self):
        item = self.premarket_item("2026-12-29")
        rows = [("2026-12-28", 79000), ("2026-12-29", None), ("2026-12-30", 81000)]
        self.assertFalse(bt.fill_next_open(item, rows, "2026-12-30"))
        self.assertEqual(item["next_open_status"], "pending")
        self.assertIsNone(item["next_open_price"])

    def test_truncated_history_does_not_guess_first_session(self):
        item = self.premarket_item("2026-12-29")
        self.assertFalse(bt.fill_next_open(item, [("2026-12-30", 81000)], "2026-12-30"))
        self.assertIsNone(item["next_open_price"])

    def test_next_open_basis_then_close_updates_open_return(self):
        item = self.premarket_item("2026-12-29")
        rows = [("2026-12-28", 79000), ("2026-12-29", 80000)]
        self.assertTrue(bt.fill_next_open(item, rows, "2026-12-29"))
        self.assertTrue(bt.apply_regular_quote(item, {
            "price": 84000, "date": "2026-12-29", "source": "YAHOO_REGULAR_CLOSE"}))
        self.assertEqual(item["current_return"], 5.0)
        self.assertEqual(item["next_open_return"], 5.0)
        self.assertEqual(item["return_basis_price"], 80000.0)

    def test_update_backtest_prices_backfills_next_open_before_quote(self):
        item = self.premarket_item("2026-12-29")
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "test.json")
            with patch.object(bt, "BACKTEST_FILE", path), \
                    patch.object(bt, "last_completed_date", return_value=date(2026, 12, 29)), \
                    patch.object(bt, "fetch_daily_opens",
                                 return_value=[("2026-12-28", 79000), ("2026-12-29", 80000)]), \
                    patch.object(bt, "fetch_daily_closes",
                                 return_value=[("2026-12-28", 79000), ("2026-12-29", 84000)]), \
                    patch.object(bt, "get_current_quote", return_value={
                        "price": 84000, "date": "2026-12-29",
                        "source": "YAHOO_REGULAR_CLOSE"}):
                bt.save_backtest([item])
                bt.update_backtest_prices()
                saved = bt.load_backtest()[0]
        self.assertEqual(saved["next_open_price"], 80000.0)
        self.assertEqual(saved["next_open_date"], "2026-12-29")
        self.assertEqual(saved["return_basis"], "next_open")
        self.assertEqual(saved["current_return"], 5.0)

    def test_fetch_daily_opens_reads_open_from_regular_history(self):
        history = [{"date": "2026-12-28", "open": 78000.0, "close": 79300},
                   {"date": "2026-12-29", "open": 79400.0, "close": 81300}]
        with patch.object(bt, "get_price_history", return_value=history):
            rows = bt.fetch_daily_opens("272210", "2026-12-28", "2026-12-29")
        self.assertEqual(rows, [("2026-12-28", 78000.0), ("2026-12-29", 79400.0)])

    def test_chart_history_preserves_valid_open_only(self):
        import chart_engine as chart
        good = chart._normalize_price_history([
            {"localDate": "20261230", "openPrice": 79400, "closePrice": 81300,
             "highPrice": 82000, "lowPrice": 79000, "accumulatedTradingVolume": 100}],
            date(2026, 12, 1), date(2026, 12, 30), "fixture")
        self.assertEqual(good[0]["open"], 79400.0)
        bad = chart._normalize_price_history([
            {"localDate": "20261230", "openPrice": 90000, "closePrice": 81300,
             "highPrice": 82000, "lowPrice": 79000, "accumulatedTradingVolume": 100}],
            date(2026, 12, 1), date(2026, 12, 30), "fixture")
        self.assertIsNone(bad[0]["open"])
        self.assertNotIn("quality_issues", bad[0])
        self.assertEqual(bad[0]["close"], 81300.0)

    def test_regular_session_rows_forwards_open_array(self):
        import chart_engine as chart
        stamp = int(datetime(2026, 12, 30, tzinfo=KST).timestamp())
        payload = {"chart": {"result": [{"meta": {
            "symbol": "272210.KS", "currency": "KRW",
            "exchangeTimezoneName": "Asia/Seoul", "dataGranularity": "1d"},
            "timestamp": [stamp], "indicators": {"quote": [{
                "open": [79400], "close": [81300], "high": [82000],
                "low": [79000], "volume": [100]}]}}]}}
        rows = chart._regular_session_rows(payload, "272210.KS")
        self.assertEqual(rows[0]["openPrice"], 79400)


class PerformanceBasisTests(unittest.TestCase):
    def record(self, **fields):
        row = {"date": "2026-12-30", "name": "한화시스템", "code": "272210",
               "entry_price_schema": bt.ENTRY_PRICE_SCHEMA,
               "checkpoint_method": "trading_sessions_v1", "result_5d": 4.0,
               "checkpoint_dates": {"result_5d": "2027-01-06"},
               "checkpoint_observed_at": {"result_5d": "2027-01-07T08:00:00+09:00"},
               "start_price": 79300, "signal_price": 79400, "return_basis": "signal_price"}
        row.update(fields)
        return row

    def test_signal_price_basis_is_reported(self):
        report = completed_performance([self.record()], "2027-01-08T08:00:00+09:00")
        self.assertEqual(report["count"], 1)
        self.assertEqual(report["samples"][0]["basis"], "signal_price")
        self.assertEqual(report["samples"][0]["start_price"], 79400)
        self.assertEqual(report["basis_counts"], {"signal_price": 1})
        self.assertNotEqual(report["return_basis"], "reference_price_only_before_costs")

    def test_pending_next_open_basis_is_excluded(self):
        row = self.record(signal_price=None, return_basis="next_open_pending")
        report = completed_performance([row], "2027-01-08T08:00:00+09:00")
        self.assertEqual(report["count"], 0)
        self.assertEqual(report["excluded"].get("price_basis_pending"), 1)

    def test_legacy_record_is_unchanged(self):
        legacy = {"date": "2026-09-02", "name": "원익", "code": "032940", "start_price": 100,
                  "checkpoint_method": "trading_sessions_v1", "result_5d": 10,
                  "checkpoint_dates": {"result_5d": "2026-09-09"},
                  "checkpoint_observed_at": {"result_5d": "2026-09-10T08:00:00+09:00"}}
        report = completed_performance([legacy], "2026-10-13T08:00:00+09:00")
        self.assertEqual(report["count"], 1)
        self.assertEqual(report["samples"][0]["basis"], "start_price")
        self.assertEqual(report["return_basis"], "reference_price_only_before_costs")


ARTICLE = {"title": "포스코DX, AI 기업 인핸스에 20억 투자", "summary": "",
           "market": "KR", "source": "fixture"}
STOCK = {"name": "포스코DX", "code": "022100", "sector": "소프트웨어"}


class ChaseFilterRunTests(unittest.TestCase):
    def run_route(self, market_extra=None, live=None, quote_mock=None):
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                Path("corp_code.csv").write_text("stock_code,corp_code\n022100,00126380\n")
                for name in ("main", "finance_engine", "quality_engine"):
                    sys.modules.pop(name, None)
                module = importlib.import_module("main")
                finance_module = importlib.import_module("finance_engine")
                finance = Mock(return_value={"score": 10, "exclude": False,
                                             "op_margin": 8, "debt_ratio": 50})
                market = {"score": 0, "trading_value": 405_0000_0000}
                if market_extra is not None:
                    market.update(market_extra)
                quote = quote_mock if quote_mock is not None else Mock(return_value=live)
                calls = dict(
                    load_korean_stocks=Mock(return_value=[dict(STOCK)]),
                    get_us_news=Mock(return_value=[]),
                    get_korea_news=Mock(return_value=[dict(ARTICLE)]),
                    update_backtest_prices=Mock(), save_today_result=Mock(),
                    save_recommendations=Mock(), get_project_status=Mock(return_value={}),
                    send_telegram=Mock(), save_prediction=Mock(),
                    track_rejections=Mock(),
                    get_market_score=Mock(return_value=market),
                    get_chart_score=Mock(return_value={"score": 0, "memo": "차트 중립",
                                                       "details": {"high_52w_gap": -10,
                                                                   "current": 100,
                                                                   "ma120": 90}}),
                    get_learning_score=Mock(return_value={"score": 0}),
                    get_news_impact_score=Mock(return_value={"score": 70, "exclude": False}),
                    pass_theme_sector_filter=Mock(return_value=(True, "")),
                    fetch_live_quote=quote,
                )
                with patch.multiple(module, **calls), \
                        patch.dict(os.environ, {"ORION_SECTOR_RADAR_ENABLED": "0",
                                                "ORION_DART_DISCLOSURES": "0"}), \
                        patch.object(finance_module, "get_finance_score", finance), \
                        contextlib.redirect_stdout(io.StringIO()):
                    results, status = module.run(news_override=[dict(ARTICLE)],
                                                 notify=False, track_history=True)
                return results, status["analysis_status"], calls
            finally:
                os.chdir(previous)
                for name in ("main", "finance_engine", "quality_engine"):
                    sys.modules.pop(name, None)

    def test_below_threshold_is_recommended_with_signal_quote(self):
        results, status, calls = self.run_route(
            market_extra={"change_rate": 6.9}, live=live_quote(price=79400, rate=6.9))
        self.assertEqual(status["selected_count"], 1)
        self.assertEqual(results[0]["ranked"][0]["code"], "022100")
        self.assertEqual(results[0]["ranked"][0]["signal_quote"]["price"], 79400)
        self.assertEqual(status["chase_watch"], [])
        calls["fetch_live_quote"].assert_called_once()

    def test_threshold_is_separated_as_chase_watch(self):
        results, status, _ = self.run_route(
            market_extra={"change_rate": CHASE_FILTER_CHANGE_RATE},
            live=live_quote(price=101, rate=CHASE_FILTER_CHANGE_RATE))
        self.assertEqual(results, [])
        self.assertEqual(status["selected_count"], 0)
        self.assertEqual(status["analyzed_count"], 1)
        watch = status["chase_watch"]
        self.assertEqual(len(watch), 1)
        self.assertEqual(watch[0]["code"], "022100")
        self.assertEqual(watch[0]["change_rate"], CHASE_FILTER_CHANGE_RATE)
        self.assertEqual(watch[0]["change_rate_basis"], "live_intraday")
        self.assertEqual(watch[0]["price"], 101)
        self.assertEqual(watch[0]["threshold"], CHASE_FILTER_CHANGE_RATE)
        self.assertTrue(watch[0]["themes"])
        self.assertNotIn("final_score", watch[0])
        excluded = [item for item in status["excluded"] if item["code"] == "022100"]
        self.assertEqual(excluded[0]["stage"], "chase")
        self.assertIn("이미 급등", excluded[0]["reason"])

    def test_live_change_overrides_previous_session_change(self):
        results, status, _ = self.run_route(
            market_extra={"change_rate": 9.5}, live=live_quote(price=100, rate=2.1))
        self.assertEqual(status["selected_count"], 1)
        self.assertEqual(status["chase_watch"], [])

    def test_premarket_without_live_quote_uses_previous_session_change(self):
        results, status, _ = self.run_route(
            market_extra={"change_rate": 8.2}, live=premarket_quote())
        self.assertEqual(results, [])
        watch = status["chase_watch"][0]
        self.assertEqual(watch["change_rate"], 8.2)
        self.assertEqual(watch["change_rate_basis"], "previous_session_close")
        self.assertIsNone(watch["price"])

    def test_market_without_change_rate_key_skips_live_lookup(self):
        quote = Mock()
        results, status, _ = self.run_route(market_extra=None, quote_mock=quote)
        quote.assert_not_called()
        self.assertEqual(status["selected_count"], 1)
        self.assertNotIn("signal_quote", results[0]["ranked"][0])
        self.assertEqual(status["chase_watch"], [])

    def test_chase_watch_is_not_saved_as_recommendation(self):
        _, status, calls = self.run_route(market_extra={"change_rate": 9.0},
                                          live=live_quote(price=101, rate=9.0))
        blocks = calls["save_recommendations"].call_args.args[0]
        self.assertEqual(blocks, [])


class ChaseWatchHelpersTests(unittest.TestCase):
    def test_record_merges_themes_and_ignores_score_fields(self):
        status = {"chase_watch": []}
        first = main_module.record_chase_watch(status, STOCK, "AI", 8.0, "live_intraday",
                                               live_quote(price=101, rate=8.0))
        again = main_module.record_chase_watch(status, STOCK, "바이오", 8.0, "live_intraday")
        self.assertIs(first, again)
        self.assertEqual(len(status["chase_watch"]), 1)
        self.assertEqual(status["chase_watch"][0]["themes"], ["AI", "바이오"])
        self.assertEqual(first["price"], 101)
        self.assertNotIn("final_score", first)
        self.assertNotIn("grade", first)

    def test_record_accepts_missing_live_quote(self):
        status = {"chase_watch": []}
        item = main_module.record_chase_watch(status, STOCK, "AI", 7.5, "previous_session_close")
        self.assertEqual(item["change_rate"], 7.5)
        self.assertIsNone(item["price"])
        self.assertEqual(item["change_rate_basis"], "previous_session_close")


class ChaseTelegramTests(unittest.TestCase):
    def render(self, project_status, results=None):
        messages = []
        with patch("telegram_bot.send_message", side_effect=messages.append), \
                patch("telegram_bot.time.sleep"):
            send_telegram(results or [], project_status)
        return "".join(messages)

    def analysis(self, chase_watch):
        return {"news_count": 100, "strong_event_count": 3, "analyzed_count": 2,
                "selected_count": 0, "excluded": [], "chase_watch": chase_watch}

    def test_section_lists_chase_items_with_basis(self):
        watch = [{"name": "한화시스템", "code": "272210", "themes": ["방산"],
                  "change_rate": 8.3, "change_rate_basis": "live_intraday",
                  "price": 81300}]
        text = self.render({"saved_days": 1, "saved_themes": 0,
                            "analysis_status": self.analysis(watch)})
        self.assertIn("🚀 이미 급등 · 관찰", text)
        self.assertIn("정식 추천 제외", text)
        self.assertIn(f"+{CHASE_FILTER_CHANGE_RATE:g}%", text)
        self.assertIn("한화시스템 (272210)", text)
        self.assertIn("발송 시점 당일 +8.3%", text)
        self.assertIn("현재가 81,300원", text)
        self.assertIn("테마: 방산", text)

    def test_previous_session_basis_is_labelled(self):
        watch = [{"name": "한화시스템", "code": "272210", "themes": [],
                  "change_rate": 7.5, "change_rate_basis": "previous_session_close",
                  "price": None}]
        text = self.render({"saved_days": 1, "saved_themes": 0,
                            "analysis_status": self.analysis(watch)})
        self.assertIn("직전 정규장 +7.5%", text)
        self.assertIn("장전·실시간 시세 없음", text)
        self.assertNotIn("현재가", text)

    def test_empty_chase_watch_prints_no_section(self):
        for watch in ([], None):
            text = self.render({"saved_days": 1, "saved_themes": 0,
                                "analysis_status": self.analysis(watch)})
            self.assertNotIn("🚀 이미 급등", text)
        self.assertEqual(format_chase_watch([]), "")
        self.assertEqual(format_chase_watch(None), "")

    def test_display_limit_and_escaping(self):
        watch = [{"name": f"종목<{index}>", "code": str(1000 + index), "themes": [],
                  "change_rate": 8.0 + index, "change_rate_basis": "live_intraday",
                  "price": 1000} for index in range(7)]
        text = self.render({"saved_days": 1, "saved_themes": 0,
                            "analysis_status": self.analysis(watch)})
        self.assertIn(f"관찰 7종목 중 {CHASE_WATCH_LIMIT}개 표시", text)
        self.assertEqual(text.count("• "), CHASE_WATCH_LIMIT)
        self.assertIn("종목&lt;0&gt;", text)
        self.assertNotIn("종목<0>", text)

    def test_recommended_stock_shows_signal_price_line(self):
        blocks = [{"theme": {"name": "방산", "score": 80, "reason": "fixture", "articles": []},
                   "ranked": [{"name": "한화시스템", "code": "272210", "final_score": 85,
                               "grade": "A", "reason": [], "signal_quote": live_quote()}]}]
        text = self.render({"saved_days": 2, "saved_themes": 1}, results=blocks)
        self.assertIn("발송 시점가 79,400원 (당일 +2.27%)", text)

    def test_premarket_stock_says_signal_price_is_absent(self):
        blocks = [{"theme": {"name": "방산", "score": 80, "reason": "fixture", "articles": []},
                   "ranked": [{"name": "한화시스템", "code": "272210", "final_score": 85,
                               "grade": "A", "reason": [], "signal_quote": premarket_quote()}]}]
        text = self.render({"saved_days": 2, "saved_themes": 1}, results=blocks)
        self.assertIn("장전·휴장 발송 · 실시간 체결가 없음", text)
        self.assertNotIn("발송 시점가", text)


def disclosure(receipt="20270104000200", stock_code="272210", corp_name="한화시스템",
               kind="CONTRACT", report_name="단일판매ㆍ공급계약체결"):
    return {"title": f"{corp_name}, {report_name}", "summary": "DART 공시 원문",
            "source": "DART", "market": "KR",
            "link": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={receipt}",
            "published": "2027-01-04", "published_at": "2027-01-04T00:00:00+09:00",
            "corp_code": "00114992", "stock_code": stock_code, "corp_name": corp_name,
            "rcept_no": receipt, "report_name": report_name,
            "disclosure_kind": kind, "score_effect": 0}


class DartIntradayWatchTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.state_path = str(Path(self.directory.name) / "dart_state.json")
        self.sent = []
        self.quote = live_quote(price=81300, rate=2.52, traded_at="2027-01-04T09:24:00+09:00")

    def tearDown(self):
        self.directory.cleanup()

    def check(self, now, articles, *, ok=True, send=None, quote=None):
        status = {}
        def fetch(**kwargs):
            status.update(kwargs.get("status") or {})
            status.clear()
            status.update({"ok": ok, "calls": 2 if ok else 0, "failures": 0 if ok else 2,
                           "rows": len(articles)})
            if isinstance(kwargs.get("status"), dict):
                kwargs["status"].update(status)
            return [{"rcept_no": a["rcept_no"]} for a in articles]
        collect = Mock(return_value=list(articles))
        sender = send or Mock(side_effect=self.sent.append)
        quote_fetcher = quote or Mock(return_value=self.quote)
        report = watcher.check(
            now, fetch=fetch, collect=collect, send=sender,
            quote_fetcher=quote_fetcher, state_path=self.state_path)
        return report, sender, quote_fetcher

    def test_first_run_before_open_records_baseline_without_alert(self):
        now = datetime(2027, 1, 4, 8, 4, tzinfo=KST)
        report, sender, quote_fetcher = self.check(now, [disclosure(), disclosure("20270104000100", "018260", "삼성에스디에스")])
        self.assertTrue(report["baseline"])
        self.assertEqual(report["baseline_count"], 2)
        self.assertEqual(report["alerts"], 0)
        sender.assert_not_called()
        quote_fetcher.assert_not_called()
        state = json.loads(Path(self.state_path).read_text(encoding="utf-8"))
        self.assertEqual(state["baseline_date"], "2027-01-04")
        self.assertEqual(len(state["seen"]["2027-01-04"]), 2)

    def test_new_disclosure_after_baseline_alerts_once(self):
        old = disclosure("20270104000100", "018260", "삼성에스디에스")
        self.check(datetime(2027, 1, 4, 8, 4, tzinfo=KST), [old])
        new = disclosure("20270104000200")
        now = datetime(2027, 1, 4, 9, 24, tzinfo=KST)
        report, sender, quote_fetcher = self.check(now, [old, new])
        self.assertEqual(report["alerts"], 1)
        self.assertFalse(report["baseline"])
        sender.assert_called_once()
        message = self.sent[0]
        self.assertIn("⚡ ORION 장중 DART 공시", message)
        self.assertIn("수주·공급계약", message)
        self.assertIn("한화시스템 (272210)", message)
        self.assertIn("단일판매ㆍ공급계약체결", message)
        self.assertIn("현재가 81,300원 (당일 +2.52%)", message)
        self.assertIn("https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20270104000200", message)
        self.assertIn("점수·추천 아님", message)
        quote_fetcher.assert_called_once_with("272210")
        # 같은 공시가 다시 보이면 두 번 알리지 않는다.
        self.sent.clear()
        report, sender, _ = self.check(now, [old, new])
        self.assertEqual(report["alerts"], 0)
        sender.assert_not_called()

    def test_first_run_after_open_alerts_todays_disclosures(self):
        now = datetime(2027, 1, 4, 9, 24, tzinfo=KST)
        report, sender, _ = self.check(now, [disclosure()])
        self.assertFalse(report["baseline"])
        self.assertEqual(report["alerts"], 1)
        sender.assert_called_once()

    def test_fetch_failure_leaves_state_unchanged(self):
        now = datetime(2027, 1, 4, 10, 4, tzinfo=KST)
        report, sender, _ = self.check(now, [], ok=False)
        self.assertEqual(report["status"], "unavailable")
        sender.assert_not_called()
        self.assertFalse(os.path.exists(self.state_path))

    def test_alerts_are_capped_per_run_and_rest_go_next_run(self):
        now = datetime(2027, 1, 4, 9, 24, tzinfo=KST)
        articles = [disclosure(f"2027010400{index:04d}", corp_name=f"회사{index}")
                    for index in range(12)]
        report, sender, _ = self.check(now, articles)
        self.assertTrue(report.get("capped"))
        self.assertEqual(report["alerts"], watcher.MAX_ALERTS_PER_RUN)
        self.assertEqual(sender.call_count, watcher.MAX_ALERTS_PER_RUN)
        report, sender, _ = self.check(now, articles)
        self.assertEqual(report["alerts"], 2)

    def test_send_failure_is_not_marked_seen_and_retries(self):
        now = datetime(2027, 1, 4, 9, 24, tzinfo=KST)
        failing = Mock(side_effect=RuntimeError("telegram down"))
        report, _, _ = self.check(now, [disclosure()], send=failing)
        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["alerts"], 0)
        report, sender, _ = self.check(now + timedelta(minutes=10), [disclosure()])
        self.assertEqual(report["alerts"], 1)
        sender.assert_called_once()

    def test_old_seen_dates_are_pruned(self):
        state = watcher.empty_state()
        state["seen"] = {"2026-12-01": ["1"], "2027-01-02": ["2"]}
        watcher.prune_seen(state, date(2027, 1, 4))
        self.assertNotIn("2026-12-01", state["seen"])
        self.assertIn("2027-01-02", state["seen"])

    def test_format_alert_escapes_html_and_handles_missing_quote(self):
        article = disclosure(corp_name="삼성<전기>", report_name="신규시설투자<공시>", kind="CAPEX")
        message = watcher.format_alert(article, None)
        self.assertIn("삼성&lt;전기&gt;", message)
        self.assertIn("신규시설투자&lt;공시&gt;", message)
        self.assertIn("시설투자", message)
        self.assertNotIn("<전기>", message)
        self.assertIn("현재가 확인불가", watcher.format_alert(article, {"price": None}))

    def test_fetch_dart_rows_status_distinguishes_empty_from_failure(self):
        response = Mock()
        response.raise_for_status = Mock()
        response.json = Mock(return_value={"status": "000", "total_page": 1,
                                           "list": [{"rcept_no": "1"}]})
        status = {}
        with patch.object(ds.requests, "get", return_value=response):
            rows = ds.fetch_dart_rows("20270104", "20270104", api_key="test-key",
                                      today=date(2027, 1, 4), status=status)
        self.assertEqual(len(rows), 2)  # 유가증권·코스닥 두 번 조회
        self.assertTrue(status["ok"])
        self.assertEqual(status["failures"], 0)
        failed = {}
        with patch.object(ds.requests, "get", side_effect=OSError("down")):
            rows = ds.fetch_dart_rows("20270104", "20270104", api_key="test-key",
                                      today=date(2027, 1, 4), status=failed)
        self.assertEqual(rows, [])
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["failures"], 2)


class WorkflowScheduleTests(unittest.TestCase):
    def workflow(self, name):
        return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")

    def test_morning_bot_runs_weekday_pre_market_0820_kst(self):
        text = self.workflow("bot.yml")
        self.assertIn("cron: '20 23 * * 0-4'", text)
        self.assertNotIn("cron: '0 23 * * *'", text)
        self.assertIn("workflow_dispatch", text)
        self.assertIn("python main.py", text)

    def test_intraday_dart_watch_covers_weekday_market_hours_kst(self):
        text = self.workflow("dart-intraday-watch.yml")
        self.assertIn("cron: '4-54/10 23 * * 0-4'", text)
        self.assertIn("cron: '4-54/10 0-8 * * 1-5'", text)
        self.assertIn("dart_intraday_watch.py", text)
        self.assertIn("ORION_TELEGRAM_BOT_TOKEN", text)
        self.assertIn("ORION_DART_API_KEY", text)
        self.assertIn("data/dart_intraday_state.json", text)
        self.assertIn("git pull --rebase origin main", text)
        # 정각(:00분) 크론은 GitHub Actions 혼잡 시간대라 쓰지 않는다.
        for line in text.splitlines():
            if "cron:" in line:
                self.assertNotIn("'0 ", line)
                self.assertNotRegex(line, r"\*/\d+")

    def kst_times(self, cron_line):
        fields = re.search(r"cron: '([^']+)'", cron_line).group(1).split()
        def values(field, limit):
            if field == "*":
                return list(range(limit))
            base, _, step = field.partition("/")
            if base == "*":
                start, end = 0, limit - 1
            elif "-" in base:
                start, end = (int(x) for x in base.split("-"))
            else:
                start, end = int(base), int(base)
            return list(range(start, end + 1, int(step) if step else 1))
        minutes, hours, dows = values(fields[0], 60), values(fields[1], 24), values(fields[4], 7)
        result = set()
        for dow in dows:
            for hour in hours:
                kst_hour = (hour + 9) % 24
                kst_dow = (dow + 1) % 7 if hour + 9 >= 24 else dow
                for minute in minutes:
                    result.add((kst_dow, kst_hour, minute))
        return result

    def test_cron_conversion_is_weekday_premarket_and_session(self):
        bot_cron = "    - cron: '20 23 * * 0-4'"
        self.assertEqual(self.kst_times(bot_cron), {(dow, 8, 20) for dow in range(1, 6)})
        first = self.kst_times("    - cron: '4-54/10 23 * * 0-4'")
        second = self.kst_times("    - cron: '4-54/10 0-8 * * 1-5'")
        combined = first | second
        self.assertTrue(all(dow in range(1, 6) for dow, _, _ in combined))
        self.assertEqual({hour for _, hour, _ in combined}, set(range(8, 18)))
        self.assertTrue(all(minute % 10 == 4 for _, _, minute in combined))
        # 평일(5일) × 10시간(08~17시) × 시간당 6회 = 300회/주
        self.assertEqual(len(combined), 5 * 10 * 6)
        self.assertTrue(all(dow in range(1, 6) for dow, _, _ in first))
        self.assertTrue(all(hour == 8 for _, hour, _ in first))
        self.assertTrue(all(dow in range(1, 6) for dow, _, _ in second))
        self.assertFalse(any(hour in (8, 18) for _, hour, _ in second))


if __name__ == "__main__":
    unittest.main()
