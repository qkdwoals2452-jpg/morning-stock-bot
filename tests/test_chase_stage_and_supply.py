"""개편안 C 회귀 테스트 — 거래대금·거래량 배수, 외국인/기관 수급, 추격 등급, 지속성 태그.

- 2026-11-25 안랩(상한가 +29.96%, 5일 +51.5%, 60일 저점 +110%) → EXHAUSTED(🔴 과열·추격 주의)
- 2026-11-24 안랩(전일, +6.11%, 5일 +19.4%, 60일 저점 +61.6%, 배수 1.04배) → EXTENDED(🟡 추세 연장)
- 합성 초기 점화 픽스처(+5.38%, 거래대금 2.0배 이상, 5일 <25%, 저점 <60%) → FIRST_IGNITION(🟢 초기 점화)
- 경계값: 5일 25%/40%, 저점 60%/100%, 상한가 직전 20%/29.5%, 배수 2.0배, 수급 0/순매도
- persistence_tag: SUSTAINED / SINGLE_SPIKE / UNKNOWN
- market_engine 추가 필드(volume_ratio_20d, value_ratio_20d, 수급)와 폴백(None),
  기존 키·점수 100% 불변(score_effect=0)
- 수급 API 실패 시 전체 예외 0건, 카드에 한글 등급 배지·배수·지속성 태그 출력
- 정치 테마 배제 태그(CYBER_SECURITY_EXCLUDE_TITLE_TERMS) 유지
"""
import contextlib
import copy
import io
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import Mock, patch

import market_engine as market
import sector_radar_engine as radar_engine
from sector_radar_engine import (
    CHASE_EXHAUSTED,
    CHASE_EXTENDED,
    CHASE_FIRST_IGNITION,
    CHASE_STAGE_LABELS,
    CHASE_UNCLASSIFIED,
    PERSISTENCE_SINGLE_SPIKE,
    PERSISTENCE_SUSTAINED,
    PERSISTENCE_UNKNOWN,
    THEME_UNIVERSES,
    build_sector_radar,
    build_sector_radar_summary,
    chase_stage_label,
    classify_chase_stage,
    classify_persistence,
    evaluate_theme_radar,
    format_sector_radar_card,
    match_catalyst_news,
    parse_supply_rows,
    supply_for_date,
    summarize_chase_stages,
)
from tests.test_sector_radar import (
    ANLAB,
    JINIANS,
    NEWS_1125,
    RAON,
    fixture_histories,
    supply_1125,
    supply_rows,
)

NOW_1126 = datetime.fromisoformat("2026-11-26T08:00:00+09:00")
NOW_1125 = datetime.fromisoformat("2026-11-25T08:00:00+09:00")
SOURCE = "YAHOO_REGULAR_CLOSE"
THEME = THEME_UNIVERSES["cyber_security"]


def leader_by_code(radar, code):
    return next(leader for leader in radar["leaders"] if leader["code"] == code)


def supply_1124():
    return {
        ANLAB: supply_rows("20261124", 38349, 2163, -41656),
        JINIANS: supply_rows("20261124", -5000, -3000, 8000),
        RAON: supply_rows("20261124", 1000, 500, -1500),
    }


# ---------------------------------------------------------------- 2026-11-25 / 11-24 실측 픽스처
class ChaseStageNovember2026Tests(unittest.TestCase):
    def radar_1125(self):
        return evaluate_theme_radar("cyber_security", fixture_histories(),
                                    supply_provider=supply_1125().get, news=NEWS_1125,
                                    now=NOW_1126)

    def test_2026_11_25_anlab_is_exhausted(self):
        radar = self.radar_1125()
        self.assertEqual(radar["as_of"], "2026-11-25")
        anlab = leader_by_code(radar, ANLAB)
        self.assertAlmostEqual(anlab["change_rate"], 29.96, places=2)
        self.assertAlmostEqual(anlab["run_5d"], 51.5, places=1)
        self.assertAlmostEqual(anlab["from_low_60d"], 110.0, places=0)
        self.assertAlmostEqual(anlab["value_multiple"], 4.18, places=2)
        self.assertAlmostEqual(anlab["volume_multiple"], 2.96, places=2)
        self.assertEqual(anlab["chase_stage"], CHASE_EXHAUSTED)
        self.assertEqual(anlab["chase_label"], "🔴 과열·추격 주의")
        self.assertIn("당일 상한가(+29.96%)", anlab["chase_reasons"])
        self.assertIn("5일 누적 +51.5%", anlab["chase_reasons"])
        self.assertIn("60일 저점 대비 +110%", anlab["chase_reasons"])
        # 11-24(+6.11%) → 11-25(+29.96%) 2일 연속 상승 + 거래대금 유지
        self.assertEqual(anlab["persistence_tag"], PERSISTENCE_SUSTAINED)
        self.assertEqual(anlab["persistence_label"], "연속 2일↑ 지속(SUSTAINED)")
        # 관측·표시용: 추천 점수 영향 0
        self.assertEqual(radar["score_effect"], 0)

        summary = radar["chase_summary"]
        self.assertEqual(summary["overall"], CHASE_EXHAUSTED)
        self.assertEqual(summary["counts"][CHASE_EXHAUSTED], 2)
        self.assertEqual(summary["counts"][CHASE_FIRST_IGNITION], 1)
        # 지니언스: 전일 -3.09% 뒤 당일 +21.01% 단발 급등 → SINGLE_SPIKE
        jinians = leader_by_code(radar, JINIANS)
        self.assertEqual(jinians["chase_stage"], CHASE_EXHAUSTED)
        self.assertEqual(jinians["persistence_tag"], PERSISTENCE_SINGLE_SPIKE)
        # 라온시큐어: 5일 +4.1%, 저점 +32.8%, 배수 2.98배, 수급 순매수 → 초기 점화
        raon = leader_by_code(radar, RAON)
        self.assertEqual(raon["chase_stage"], CHASE_FIRST_IGNITION)
        self.assertEqual(raon["chase_label"], "🟢 초기 점화")

    def test_2026_11_25_card_shows_korean_grade_multiple_and_persistence(self):
        card = format_sector_radar_card(self.radar_1125())
        # 상단 섹터 전체 등급 요약 1줄
        self.assertIn("어제의 쏠림 등급: 🔴 과열 우세 — 🟢 초기 점화 1 · 🟡 추세 연장 0 · 🔴 과열·추격 주의 2",
                      card)
        # 안랩: 한글 등급 배지 + 거래대금·거래량 배수 + 지속성 태그
        self.assertIn("🔴 과열·추격 주의 · 거래대금 4.2배 · 거래량 3.0배 · 연속 2일↑ 지속(SUSTAINED)",
                      card)
        self.assertIn("🟢 초기 점화 · 거래대금 3.0배 · 거래량 3.4배 · 단발 급등·되돌림 주의(SINGLE_SPIKE)",
                      card)
        self.assertIn("거래대금 3,057억", card)
        self.assertIn("기관 +6.95만주·외국인 +3.13만주", card)
        # 기존 카드 요소 유지
        self.assertIn("📡 어제의 쏠림 — 사이버보안 · 2026-11-25(수)", card)
        self.assertIn("1조 123억 (20일 평균 3.8배)", card)

    def test_extended_label_is_rendered_on_card(self):
        radar = copy.deepcopy(self.radar_1125())
        leader = radar["leaders"][0]
        leader["chase_stage"] = CHASE_EXTENDED
        leader["chase_label"] = chase_stage_label(CHASE_EXTENDED)
        radar["chase_summary"] = summarize_chase_stages(radar["leaders"])
        card = format_sector_radar_card(radar)
        self.assertIn("🟡 추세 연장 · ", card)
        self.assertEqual(radar["chase_summary"]["counts"][CHASE_EXTENDED], 1)

    def test_2026_11_24_anlab_d_minus_1_is_extended(self):
        radar = evaluate_theme_radar("cyber_security", fixture_histories(),
                                     supply_provider=supply_1124().get, news=NEWS_1125,
                                     now=NOW_1125)
        self.assertEqual(radar["as_of"], "2026-11-24")
        self.assertFalse(radar["triggered"])
        self.assertEqual(format_sector_radar_card(radar), "")
        anlab = leader_by_code(radar, ANLAB)
        self.assertAlmostEqual(anlab["change_rate"], 6.11, places=2)
        self.assertAlmostEqual(anlab["run_5d"], 19.4, places=1)
        self.assertAlmostEqual(anlab["from_low_60d"], 61.6, places=1)
        self.assertAlmostEqual(anlab["value_multiple"], 1.04, places=2)
        # 5일 <25%지만 60일 저점 대비 60~100% 구간 → 추세 연장
        self.assertEqual(anlab["chase_stage"], CHASE_EXTENDED)
        self.assertEqual(anlab["chase_label"], "🟡 추세 연장")
        self.assertEqual(anlab["chase_reasons"],
                         ["60일 저점 대비 +61.6% (60~100% 구간)"])
        self.assertEqual(anlab["persistence_tag"], PERSISTENCE_SUSTAINED)


# ---------------------------------------------------------------- 등급 경계값
class ChaseStageRuleTests(unittest.TestCase):
    def stage(self, **overrides):
        params = dict(change_rate=5.38, run_5d=18.0, from_low_60d=40.0, value_multiple=2.5,
                      supply={"foreign_net": 500, "institution_net": 1000})
        params.update(overrides)
        return classify_chase_stage(**params)

    def test_synthetic_first_ignition_plus_5_38_percent(self):
        result = self.stage()
        self.assertEqual(result["stage"], CHASE_FIRST_IGNITION)
        self.assertEqual(result["label"], "🟢 초기 점화")
        self.assertTrue(any("기관+외국인 순매수 +1,500주" in reason for reason in result["reasons"]))
        self.assertTrue(any("5일 누적 +18.0%" in reason for reason in result["reasons"]))

    def test_first_ignition_requires_value_multiple_of_at_least_2(self):
        self.assertEqual(self.stage(value_multiple=2.0)["stage"], CHASE_FIRST_IGNITION)
        below = self.stage(value_multiple=1.99)
        self.assertEqual(below["stage"], CHASE_UNCLASSIFIED)
        self.assertEqual(below["label"], "⚪ 관찰")

    def test_run5_boundaries_25_and_40(self):
        self.assertEqual(self.stage(run_5d=24.9)["stage"], CHASE_FIRST_IGNITION)
        self.assertEqual(self.stage(run_5d=25.0)["stage"], CHASE_EXTENDED)
        self.assertEqual(self.stage(run_5d=39.9)["stage"], CHASE_EXTENDED)
        self.assertEqual(self.stage(run_5d=40.0)["stage"], CHASE_EXHAUSTED)

    def test_from_low_60d_boundaries_60_and_100(self):
        self.assertEqual(self.stage(from_low_60d=59.9)["stage"], CHASE_FIRST_IGNITION)
        self.assertEqual(self.stage(from_low_60d=60.0)["stage"], CHASE_EXTENDED)
        self.assertEqual(self.stage(from_low_60d=99.9)["stage"], CHASE_EXTENDED)
        self.assertEqual(self.stage(from_low_60d=100.0)["stage"], CHASE_EXHAUSTED)

    def test_near_limit_up_boundaries_20_and_29_5(self):
        self.assertEqual(self.stage(change_rate=19.9)["stage"], CHASE_FIRST_IGNITION)
        self.assertEqual(self.stage(change_rate=20.0)["stage"], CHASE_EXTENDED)
        self.assertEqual(self.stage(change_rate=29.4)["stage"], CHASE_EXTENDED)
        self.assertEqual(self.stage(change_rate=29.5)["stage"], CHASE_EXHAUSTED)
        self.assertEqual(self.stage(change_rate=29.96)["stage"], CHASE_EXHAUSTED)

    def test_warning_keyword_forces_exhausted(self):
        result = self.stage(warning=True)
        self.assertEqual(result["stage"], CHASE_EXHAUSTED)
        self.assertIn("투자경고·투자주의 키워드 감지", result["reasons"])

    def test_exhausted_takes_precedence_over_extended(self):
        result = self.stage(change_rate=29.96, run_5d=51.5, from_low_60d=110.0)
        self.assertEqual(result["stage"], CHASE_EXHAUSTED)
        self.assertEqual(len(result["reasons"]), 3)

    def test_supply_check_is_held_when_unavailable_and_blocks_when_net_sell(self):
        self.assertEqual(self.stage(supply=None)["stage"], CHASE_FIRST_IGNITION)
        self.assertIn("수급 미확인", self.stage(supply=None)["reasons"])
        self.assertEqual(self.stage(supply={"foreign_net": 0, "institution_net": 0})["stage"],
                         CHASE_UNCLASSIFIED)
        net_sell = self.stage(supply={"foreign_net": -1200, "institution_net": 300})
        self.assertEqual(net_sell["stage"], CHASE_UNCLASSIFIED)
        self.assertTrue(any("순매도 -900주" in reason for reason in net_sell["reasons"]))

    def test_missing_values_cannot_be_first_ignition(self):
        for key in ("run_5d", "from_low_60d", "change_rate", "value_multiple"):
            with self.subTest(key=key):
                result = self.stage(**{key: None})
                self.assertEqual(result["stage"], CHASE_UNCLASSIFIED)
                self.assertTrue(any("확인불가" in reason for reason in result["reasons"]))

    def test_stage_labels_match_brief(self):
        self.assertEqual(CHASE_STAGE_LABELS[CHASE_FIRST_IGNITION], "🟢 초기 점화")
        self.assertEqual(CHASE_STAGE_LABELS[CHASE_EXTENDED], "🟡 추세 연장")
        self.assertEqual(CHASE_STAGE_LABELS[CHASE_EXHAUSTED], "🔴 과열·추격 주의")


# ---------------------------------------------------------------- 지속성 태그
class PersistenceTagTests(unittest.TestCase):
    def bars(self, closes, volumes, highs=None):
        start = date(2026, 9, 1)
        rows = []
        for index, (close, volume) in enumerate(zip(closes, volumes)):
            bar = {"date": (start + timedelta(days=index)).isoformat(),
                   "close": close, "volume": volume}
            if highs is not None:
                bar["high"] = highs[index]
            rows.append(bar)
        return rows

    def test_two_up_days_with_volume_retention_is_sustained(self):
        rows = self.bars([100, 100, 105, 112], [1000, 1000, 1000, 800])
        result = classify_persistence(rows, 3)
        self.assertEqual(result["tag"], PERSISTENCE_SUSTAINED)
        self.assertEqual(result["label"], "연속 2일↑ 지속(SUSTAINED)")
        self.assertEqual(result["reasons"][0], "2일 연속 상승(+5.00% → +6.67%)")
        self.assertEqual(result["reasons"][1], "거래대금 유지")

    def test_volume_retention_boundary_is_50_percent(self):
        # 전일 거래대금 105*1000=105,000 → 당일 112*468=52,416(49.9%): 미달 → UNKNOWN
        below = classify_persistence(self.bars([100, 100, 105, 112], [1000, 1000, 1000, 468]), 3)
        self.assertEqual(below["tag"], PERSISTENCE_UNKNOWN)
        # 112*469=52,528(50.02%): 유지 → SUSTAINED
        kept = classify_persistence(self.bars([100, 100, 105, 112], [1000, 1000, 1000, 469]), 3)
        self.assertEqual(kept["tag"], PERSISTENCE_SUSTAINED)

    def test_flat_then_surge_is_single_spike(self):
        rows = self.bars([100, 100, 100, 115], [1000, 1000, 1000, 3000])
        result = classify_persistence(rows, 3)
        self.assertEqual(result["tag"], PERSISTENCE_SINGLE_SPIKE)
        self.assertIn("단발 급등", result["label"])
        self.assertIn("단발 급등", result["reasons"][0])

    def test_surge_then_pullback_is_single_spike(self):
        rows = self.bars([100, 100, 115, 110], [1000, 1000, 3000, 2000])
        result = classify_persistence(rows, 3)
        self.assertEqual(result["tag"], PERSISTENCE_SINGLE_SPIKE)
        self.assertIn("되돌림", result["reasons"][0])

    def test_upper_shadow_surge_is_single_spike(self):
        # 전일 보합 → 당일 +12%, 고가 121 대비 종가 112(윗꼬리 -8.0%)
        rows = self.bars([100, 100, 112], [1000, 1000, 3000], highs=[100, 100, 121])
        result = classify_persistence(rows, 2)
        self.assertEqual(result["tag"], PERSISTENCE_SINGLE_SPIKE)
        self.assertIn("윗꼬리", result["reasons"][0])

    def test_unknown_for_short_or_flat_series(self):
        single = self.bars([100], [1000])
        self.assertEqual(classify_persistence(single, 0)["tag"], PERSISTENCE_UNKNOWN)
        self.assertEqual(classify_persistence(single, 1)["tag"], PERSISTENCE_UNKNOWN)
        self.assertEqual(classify_persistence([], 0)["tag"], PERSISTENCE_UNKNOWN)
        flat = self.bars([100, 100, 100, 100], [1000, 1000, 1000, 1000])
        self.assertEqual(classify_persistence(flat, 3)["tag"], PERSISTENCE_UNKNOWN)
        self.assertEqual(classify_persistence(flat, 3)["label"], "지속성 미확인(UNKNOWN)")

    def test_previous_record_supplies_previous_day_change(self):
        rows = self.bars([100, 112], [1000, 1200])
        previous_record = {"date": rows[0]["date"], "change_rate": 11.0}
        result = classify_persistence(rows, 1, previous_record=previous_record)
        self.assertEqual(result["tag"], PERSISTENCE_SUSTAINED)
        # 기록이 없으면 전일 등락을 알 수 없어 UNKNOWN
        self.assertEqual(classify_persistence(rows, 1)["tag"], PERSISTENCE_UNKNOWN)


# ---------------------------------------------------------------- market_engine 관측 필드
def price_rows(closes, volumes):
    start = date(2026, 10, 1)
    return [{"date": (start + timedelta(days=index)).isoformat(), "close": close,
             "high": close, "low": close, "volume": volume, "source": SOURCE}
            for index, (close, volume) in enumerate(zip(closes, volumes))]


def legacy_score(change, value):
    """개편 전 market_engine 점수 공식(불변 검증용)."""
    score = 0
    if change is not None:
        if change >= 7:
            score += 20
        elif change >= 5:
            score += 15
        elif change >= 3:
            score += 10
        elif change >= 1:
            score += 5
        elif change <= -7:
            score -= 10
        elif change <= -3:
            score -= 5
    if value is not None:
        if value >= 3000_0000_0000:
            score += 25
        elif value >= 1500_0000_0000:
            score += 20
        elif value >= 500_0000_0000:
            score += 10
        elif value >= 100_0000_0000:
            score += 5
        else:
            score -= 3
    return score


class MarketEngineObservationTests(unittest.TestCase):
    LEGACY_KEYS = ("score", "memo", "change_rate", "volume", "trading_value", "trading_date",
                   "trading_value_is_estimate", "close_price", "price_date", "price_source")
    NEW_KEYS = ("volume_ratio_20d", "value_ratio_20d", "foreign_net", "institution_net",
                "individual_net", "supply_available")

    def baseline_rows(self):
        return price_rows([100.0] * 20 + [105.4], [1000] * 20 + [1500])

    def test_new_fields_and_ratios_without_changing_legacy_values(self):
        rows = self.baseline_rows()
        with patch.object(market, "get_price_history", return_value=rows), \
                contextlib.redirect_stdout(io.StringIO()):
            result = market.get_market_score({"code": "009150"})
        for key in self.LEGACY_KEYS + self.NEW_KEYS:
            self.assertIn(key, result)
        # 기존 필드 의미 그대로
        self.assertEqual(result["change_rate"], 5.4)
        self.assertEqual(result["volume"], 1500)
        self.assertEqual(result["trading_value"], int(105.4 * 1500))
        self.assertEqual(result["trading_date"], "20261021")
        self.assertEqual(result["close_price"], 105.4)
        self.assertTrue(result["trading_value_is_estimate"])
        self.assertEqual(result["score"], 12)
        self.assertEqual(result["memo"], "강한 상승, 거래대금 약함")
        # 추가 관측 필드
        self.assertAlmostEqual(result["volume_ratio_20d"], 1.5, places=2)
        self.assertAlmostEqual(result["value_ratio_20d"], 1.58, places=2)
        self.assertIsNone(result["foreign_net"])
        self.assertIsNone(result["institution_net"])
        self.assertIsNone(result["individual_net"])
        self.assertFalse(result["supply_available"])

    def test_score_is_identical_to_legacy_formula_with_new_fields_and_supply(self):
        cases = [(8.0, 70_000_000_000), (-8.0, 50_000_000_000), (5.5, 20_000_000_000),
                 (3.2, 12_000_000_000), (1.5, 8_000_000_000), (-4.0, 2_000_000_000),
                 (0.5, 500_000_000)]
        for change, value in cases:
            with self.subTest(change=change, value=value):
                close = round(1000 * (1 + change / 100), 2)
                volume = int(value / close)
                rows = price_rows([1000.0] * 20 + [close], [100_000] * 20 + [volume])
                supply_fetcher = Mock(return_value=[{
                    "date": "20261021", "foreign_net": 9000, "institution_net": 8000,
                    "individual_net": -17000}])
                with patch.object(market, "get_price_history", return_value=rows), \
                        contextlib.redirect_stdout(io.StringIO()):
                    before = market.get_market_score({"code": "009150"})
                    after = market.get_market_score({"code": "009150"}, include_supply=True,
                                                    supply_fetcher=supply_fetcher)
                self.assertEqual(before["score"], legacy_score(before["change_rate"],
                                                               before["trading_value"]))
                self.assertEqual(after["score"], before["score"])
                self.assertEqual(after["memo"], before["memo"])
                self.assertTrue(after["supply_available"])
                self.assertEqual(after["foreign_net"], 9000)
                self.assertEqual(after["institution_net"], 8000)
                self.assertEqual(after["individual_net"], -17000)
                supply_fetcher.assert_called_once_with("009150")

    def test_ratios_are_none_when_history_is_short(self):
        rows = price_rows([100.0] * 5 + [110.0], [1000] * 5 + [5000])
        with patch.object(market, "get_price_history", return_value=rows), \
                contextlib.redirect_stdout(io.StringIO()):
            result = market.get_market_score({"code": "009150"})
        self.assertIsNone(result["volume_ratio_20d"])
        self.assertIsNone(result["value_ratio_20d"])
        self.assertEqual(result["change_rate"], 10.0)

    def test_include_supply_false_never_calls_fetcher(self):
        fetcher = Mock(side_effect=AssertionError("호출되면 안 된다"))
        with patch.object(market, "get_price_history", return_value=self.baseline_rows()), \
                patch.object(market, "fetch_supply_trend", fetcher), \
                contextlib.redirect_stdout(io.StringIO()):
            result = market.get_market_score({"code": "009150"}, include_supply=False)
        fetcher.assert_not_called()
        self.assertIsNone(result["foreign_net"])
        self.assertFalse(result["supply_available"])

    def test_supply_fetcher_result_populates_fields_via_naver_parser(self):
        payload = [{"bizdate": "20261021", "foreignerPureBuyQuant": "+31,275",
                    "organPureBuyQuant": "+69,524", "individualPureBuyQuant": "-88,596",
                    "foreignerHoldRatio": "28.16%"}]
        rows = self.baseline_rows()
        with patch.object(market, "get_price_history", return_value=rows), \
                contextlib.redirect_stdout(io.StringIO()):
            result = market.get_market_score(
                {"code": "009150"}, include_supply=True,
                supply_fetcher=lambda code: parse_supply_rows(payload))
        self.assertTrue(result["supply_available"])
        self.assertEqual(result["foreign_net"], 31275)
        self.assertEqual(result["institution_net"], 69524)
        self.assertEqual(result["individual_net"], -88596)

    def test_supply_row_for_other_date_leaves_fields_none(self):
        rows = self.baseline_rows()
        with patch.object(market, "get_price_history", return_value=rows), \
                contextlib.redirect_stdout(io.StringIO()):
            result = market.get_market_score(
                {"code": "009150"}, include_supply=True,
                supply_fetcher=lambda code: [{"date": "20261020", "foreign_net": 1,
                                              "institution_net": 1, "individual_net": 0}])
        self.assertIsNone(result["foreign_net"])
        self.assertIsNone(result["institution_net"])
        self.assertFalse(result["supply_available"])

    def test_supply_api_failure_returns_none_fields_without_exception(self):
        rows = self.baseline_rows()

        def failing_fetcher(code):
            raise RuntimeError("naver down")

        with patch.object(market, "get_price_history", return_value=rows), \
                contextlib.redirect_stdout(io.StringIO()):
            result = market.get_market_score({"code": "009150"}, include_supply=True,
                                             supply_fetcher=failing_fetcher)
        self.assertEqual(result["score"], 12)
        self.assertEqual(result["change_rate"], 5.4)
        self.assertIsNone(result["foreign_net"])
        self.assertIsNone(result["institution_net"])
        self.assertIsNone(result["individual_net"])
        self.assertFalse(result["supply_available"])
        self.assertAlmostEqual(result["value_ratio_20d"], 1.58, places=2)

    def test_market_failure_fallback_contains_new_fields(self):
        with patch.object(market, "get_price_history", side_effect=ConnectionError("down")), \
                contextlib.redirect_stdout(io.StringIO()):
            result = market.get_market_score({"code": "009150"}, include_supply=True)
        for key in self.LEGACY_KEYS:
            self.assertIn(key, result)
        self.assertIsNone(result["change_rate"])
        self.assertIsNone(result["trading_value"])
        for key in ("volume_ratio_20d", "value_ratio_20d", "foreign_net",
                    "institution_net", "individual_net"):
            self.assertIsNone(result[key], key)
        self.assertFalse(result["supply_available"])
        self.assertEqual(result["score"], 0)
        self.assertEqual(result["memo"], "시장 데이터 확인불가")

        with patch.object(market, "get_price_history", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()):
            naver = market.get_naver_market("009150")
        self.assertIsNone(naver["change_rate"])
        self.assertIsNone(naver["volume_ratio_20d"])
        self.assertFalse(naver["supply_available"])

    def test_supply_helpers_are_reused_from_sector_radar_engine(self):
        self.assertIs(market.fetch_supply_trend, radar_engine.fetch_supply_trend)
        self.assertIs(market.supply_for_date, radar_engine.supply_for_date)
        self.assertIs(supply_for_date, radar_engine.supply_for_date)
        row = supply_for_date([{"date": "20261021", "foreign_net": 1}], "2026-10-21")
        self.assertEqual(row["foreign_net"], 1)
        self.assertIsNone(supply_for_date([], "2026-10-21"))


# ---------------------------------------------------------------- 실패 격리·정치 테마 배제
class BotResilienceTests(unittest.TestCase):
    def test_supply_api_failure_causes_zero_exceptions_across_radar_and_market(self):
        histories = fixture_histories()

        def failing_supply(code):
            raise RuntimeError("naver down")

        with contextlib.redirect_stdout(io.StringIO()):
            radars = build_sector_radar(now=NOW_1126, news=NEWS_1125,
                                        history_fetcher=lambda code: histories.get(code, []),
                                        supply_fetcher=failing_supply,
                                        theme_keys=["cyber_security"])
            summary = build_sector_radar_summary(radars)
        self.assertEqual(len(radars), 1)
        radar = radars[0]
        self.assertTrue(radar["triggered"])
        self.assertTrue(radar["unverified_supply"])
        self.assertEqual(len(summary["cards"]), 1)
        # 수급 미확인 상태에서도 등급·지속성 태그는 계산된다(안랩: 상한가 → EXHAUSTED)
        anlab = leader_by_code(radar, ANLAB)
        self.assertEqual(anlab["chase_stage"], CHASE_EXHAUSTED)
        self.assertIn("수급 조건 보류", summary["cards"][0])
        self.assertIn("어제의 쏠림 등급:", summary["cards"][0])
        self.assertIn("🔴 과열·추격 주의", summary["cards"][0])

        with patch.object(market, "get_price_history",
                          return_value=price_rows([100.0] * 20 + [105.4], [1000] * 20 + [1500])), \
                contextlib.redirect_stdout(io.StringIO()):
            result = market.get_market_score({"code": "009150"}, include_supply=True,
                                             supply_fetcher=failing_supply)
        self.assertFalse(result["supply_available"])
        self.assertEqual(result["score"], 12)

    def test_political_theme_title_stays_excluded_from_catalysts(self):
        political = [{
            "title": "안철수 테마주 급등…대선 구도 속 해킹 이슈",
            "market": "KR", "source": "fixture",
            "published_at": "2026-11-25T10:00:00+09:00",
            "link": "https://example.test/political", "summary": "",
        }]
        self.assertEqual(match_catalyst_news(political, THEME, NOW_1126), [])
        self.assertEqual(match_catalyst_news(NEWS_1125, THEME, NOW_1126)[0]["title"],
                         "금융위, 전자금융감독규정 개정 예고…보안 취약점 평가 연 2회로")


if __name__ == "__main__":
    unittest.main()
