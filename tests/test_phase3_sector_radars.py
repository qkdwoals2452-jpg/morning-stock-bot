"""ORION 3단계 섹터 레이더 — 반도체(semiconductor)·전력(power_infra)·바이오(bio) 회귀 테스트.

- 3개 신규 바스켓 20종목은 data/krx_stocks.json 실재 코드·공식 종목명과 100% 일치
- semiconductor 바스켓에는 삼성전자(005930)·SK하이닉스(000660) 미포함(초대형주 제외)
  두 초대형주 뉴스는 촉매(신호탄) 키워드로만 잡힌다.
- 'SK Hynix Begins Mass Production Of Next-Gen HBM4E DRAM' → semiconductor 촉매
- power_infra·bio 촉매 매칭, 시황·칼럼·전망·추천·소비자 제품 제목 제외
- build_sector_radar 5개 테마 평가, 발화한 테마 카드만 텔레그램으로(미발화 카드 미발송)
- main.py 초대형주 제외 규칙({'005930','000660','034730','402340'}) 불변
"""
import contextlib
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from breaking_news import ALERT_TYPES, RADAR_OBSERVED_TYPES
from sector_radar_engine import (
    CHASE_FIRST_IGNITION,
    THEME_UNIVERSES,
    build_sector_radar,
    build_sector_radar_summary,
    evaluate_theme_radar,
    format_sector_radar_card,
    match_catalyst_news,
)
from tests.test_sector_radar import supply_rows, trading_sessions_ending
from theme_engine import (
    BIO_CATALYST_KEYWORDS,
    BIO_EXCLUDE_TITLE_TERMS,
    POWER_INFRA_CATALYST_KEYWORDS,
    POWER_INFRA_EXCLUDE_TITLE_TERMS,
    SEMICONDUCTOR_CATALYST_KEYWORDS,
    SEMICONDUCTOR_EXCLUDE_TITLE_TERMS,
    SECTOR_NOISE_TITLE_TERMS,
)

ROOT = Path(__file__).resolve().parent.parent
KRX_STOCKS_PATH = ROOT / "data" / "krx_stocks.json"
MAIN_PATH = ROOT / "main.py"

NEW_THEME_KEYS = ("semiconductor", "power_infra", "bio")
ALL_THEME_KEYS = ["cyber_security", "defense_drone", "semiconductor", "power_infra", "bio"]

NOW_1229 = datetime.fromisoformat("2026-12-29T23:40:00+09:00")
SIGNAL_DAY = date(2026, 12, 29)

SK_HYNIX_HBM4E_TITLE = "SK Hynix Begins Mass Production Of Next-Gen HBM4E DRAM"
SEMI_CATALYST_TITLES = [
    SK_HYNIX_HBM4E_TITLE,
    "한미반도체, HBM4 TC본더 양산 공급 확대",
]
POWER_CATALYST_TITLES = [
    "HD현대일렉트릭, 북미 초고압 변압기 대형 수주",
    "AI 데이터센터 전력 수요에 전력망 투자 확대",
]
BIO_CATALYST_TITLES = [
    "알테오젠, 글로벌 제약사와 기술수출 계약 체결",
    "비만 치료제 GLP-1 임상 3상 결과 공개…FDA 허가 기대",
]

SEMI_NOISE_TITLES = [
    "[특징주] 한미반도체, HBM4 기대감에 급등",
    "SK하이닉스 HBM4 전망…증권가 리포트 총정리",
    "HBM4 전쟁의 승자는? [칼럼]",
    "반도체 추천주 5선, 지금 사야 할까",
    "삼성전자, 갤럭시 스마트폰 신제품 공개…HBM4E도 지원",
    "Why Samsung's HBM4E matters for memory stocks",
    "지난해 HBM 급등 돌아보니",
]
POWER_NOISE_TITLES = [
    "[특징주] 전력기기주, 변압기 수주 기대에 급등",
    "AI 데이터센터 전력 수요 전망과 투자 분석",
    "변압기 관련주 추천주 정리",
    "SMR 원전주, 오를까?",
]
BIO_NOISE_TITLES = [
    "[특징주] 바이오주, 신약 기술수출 기대감에 급등",
    "비만 다이어트 보조제 화장품 인기",
    "신약 개발 전망과 칼럼: FDA 허가 가능성",
    "GLP-1 비만약 관련주 추천주",
]


def news_item(title, *, published_at="2026-12-29T09:00:00+09:00", summary="",
              market="KR", link=None):
    return {
        "title": title,
        "summary": summary,
        "market": market,
        "source": "fixture",
        "published_at": published_at,
        "link": link or "https://example.test/phase3/" + str(abs(hash(title))),
    }


def catalyst_news(titles, *, start_hour=9):
    return [
        news_item(title, published_at=f"2026-12-29T{start_hour + index:02d}:00:00+09:00")
        for index, title in enumerate(titles)
    ]


def _synthetic_bars(sessions, *, last_close, last_volume,
                    base_close=10000, base_volume=100000):
    bars = [{"date": day.isoformat(), "close": base_close, "volume": base_volume}
            for day in sessions[:-1]]
    bars.append({"date": sessions[-1].isoformat(), "close": last_close,
                 "volume": last_volume})
    return bars


def trigger_histories(theme_key):
    """신호일(2026-12-29)에 6조건을 모두 채우는 합성 일봉.

    대장주(첫 종목): +12%, 거래량 6배 → +10% 조건·🟢 초기 점화.
    나머지 19종목: +6%, 거래량 4배.
    """
    sessions = trading_sessions_ending(SIGNAL_DAY, 25)
    histories = {}
    for index, stock in enumerate(THEME_UNIVERSES[theme_key]["stocks"]):
        if index == 0:
            histories[stock["code"]] = _synthetic_bars(
                sessions, last_close=11200, last_volume=600000)
        else:
            histories[stock["code"]] = _synthetic_bars(
                sessions, last_close=10600, last_volume=400000)
    return histories


def positive_supply(code):
    return supply_rows("20261229", 15000, 8000, -20000)


def evaluate_trigger(theme_key, news):
    return evaluate_theme_radar(
        theme_key, trigger_histories(theme_key), supply_provider=positive_supply,
        news=news, now=NOW_1229)


class Phase3UniverseTests(unittest.TestCase):
    def test_baskets_match_krx_stocks_exactly(self):
        krx = {stock["code"]: stock["name"]
               for stock in json.loads(KRX_STOCKS_PATH.read_text(encoding="utf-8"))["stocks"]}
        limits = {"semiconductor": (18, 22), "power_infra": (15, 20), "bio": (15, 20)}
        for key, (low, high) in limits.items():
            stocks = THEME_UNIVERSES[key]["stocks"]
            codes = [stock["code"] for stock in stocks]
            with self.subTest(theme=key):
                self.assertGreaterEqual(len(stocks), low)
                self.assertLessEqual(len(stocks), high)
                self.assertEqual(len(codes), len(set(codes)))
                for stock in stocks:
                    self.assertEqual(krx.get(stock["code"]), stock["name"],
                                     f"{key} {stock['code']} {stock['name']}")

    def test_semiconductor_basket_excludes_samsung_and_sk_hynix(self):
        codes = [stock["code"] for stock in THEME_UNIVERSES["semiconductor"]["stocks"]]
        self.assertNotIn("005930", codes)
        self.assertNotIn("000660", codes)
        for key in NEW_THEME_KEYS:
            theme_codes = [stock["code"] for stock in THEME_UNIVERSES[key]["stocks"]]
            self.assertNotIn("005930", theme_codes, key)
            self.assertNotIn("000660", theme_codes, key)

    def test_core_semiconductor_small_and_mid_caps_are_in_basket(self):
        by_code = {stock["code"]: stock["name"]
                   for stock in THEME_UNIVERSES["semiconductor"]["stocks"]}
        expected = {
            "042700": "한미반도체",
            "007660": "이수페타시스",
            "058470": "리노공업",
            "403870": "HPSP",
            "399720": "가온칩스",
            "036930": "주성엔지니어링",
            "240810": "원익IPS",
            "095610": "테스",
            "084370": "유진테크",
            "319660": "피에스케이",
            "003160": "디아이",
            "067310": "하나마이크론",
            "131970": "두산테스나",
            "440110": "파두",
            "394280": "오픈엣지테크놀로지",
            "080220": "제주반도체",
            "005290": "동진쎄미켐",
            "357780": "솔브레인",
            "039440": "에스티아이",
            "232140": "와이씨",
        }
        self.assertEqual(by_code, expected)
        self.assertEqual(THEME_UNIVERSES["semiconductor"]["name"], "반도체·HBM")

    def test_core_power_infra_and_bio_leaders_are_in_basket(self):
        power = {stock["code"]: stock["name"]
                 for stock in THEME_UNIVERSES["power_infra"]["stocks"]}
        for code, name in (("267260", "HD현대일렉트릭"), ("298040", "효성중공업"),
                           ("010120", "엘에스일렉트릭"), ("001440", "대한전선"),
                           ("062040", "산일전기"), ("033100", "제룡전기"),
                           ("034020", "두산에너빌리티"), ("052690", "한전기술"),
                           ("051600", "한전KPS")):
            self.assertEqual(power.get(code), name)
        bio = {stock["code"]: stock["name"] for stock in THEME_UNIVERSES["bio"]["stocks"]}
        for code, name in (("196170", "알테오젠"), ("141080", "리가켐바이오"),
                           ("298380", "에이비엘바이오"), ("128940", "한미약품"),
                           ("000100", "유한양행"), ("028300", "HLB"),
                           ("087010", "펩트론"), ("347850", "디앤디파마텍"),
                           ("326030", "에스케이바이오팜")):
            self.assertEqual(bio.get(code), name)
        # 셀트리온(068270)·삼성바이오로직스(207940) 같은 저변동 대형주는 바스켓에서 뺐다.
        self.assertNotIn("068270", bio)
        self.assertNotIn("207940", bio)

    def test_phase3_themes_reuse_shared_dictionaries(self):
        semi = THEME_UNIVERSES["semiconductor"]
        power = THEME_UNIVERSES["power_infra"]
        bio = THEME_UNIVERSES["bio"]
        self.assertIs(semi["catalyst_keywords"], SEMICONDUCTOR_CATALYST_KEYWORDS)
        self.assertIs(semi["catalyst_exclude_title_terms"], SEMICONDUCTOR_EXCLUDE_TITLE_TERMS)
        self.assertIs(power["catalyst_keywords"], POWER_INFRA_CATALYST_KEYWORDS)
        self.assertIs(power["catalyst_exclude_title_terms"], POWER_INFRA_EXCLUDE_TITLE_TERMS)
        self.assertIs(bio["catalyst_keywords"], BIO_CATALYST_KEYWORDS)
        self.assertIs(bio["catalyst_exclude_title_terms"], BIO_EXCLUDE_TITLE_TERMS)
        for key in NEW_THEME_KEYS:
            self.assertEqual(THEME_UNIVERSES[key]["chase_warning_terms"],
                             ("투자경고", "투자주의종목", "투자경고종목"))
        for word in ("HBM", "HBM4", "HBM4E", "CoWoS", "TC본더", "유리기판", "패키징",
                     "파운드리", "SK하이닉스", "SK Hynix", "삼성전자", "Samsung",
                     "Nvidia", "TSMC", "Micron", "마이크론"):
            self.assertIn(word, SEMICONDUCTOR_CATALYST_KEYWORDS)
        for word in ("변압기", "초고압", "전력망", "전선", "차단기", "HVDC", "SMR",
                     "원전", "수주", "북미", "한전"):
            self.assertIn(word, POWER_INFRA_CATALYST_KEYWORDS)
        for word in ("기술수출", "라이선스 아웃", "L/O", "임상", "FDA", "EMA",
                     "비만", "GLP-1", "ADC", "SC제형", "신약", "허가", "판권"):
            self.assertIn(word, BIO_CATALYST_KEYWORDS)
        for word in ("특징주", "급등", "칼럼", "전망", "추천주"):
            self.assertIn(word, SECTOR_NOISE_TITLE_TERMS)
            self.assertIn(word, SEMICONDUCTOR_EXCLUDE_TITLE_TERMS)
            self.assertIn(word, POWER_INFRA_EXCLUDE_TITLE_TERMS)
            self.assertIn(word, BIO_EXCLUDE_TITLE_TERMS)


class Phase3CatalystMatchingTests(unittest.TestCase):
    def test_sk_hynix_hbm4e_headline_is_semiconductor_catalyst(self):
        news = catalyst_news([SK_HYNIX_HBM4E_TITLE])
        matched = match_catalyst_news(news, THEME_UNIVERSES["semiconductor"], NOW_1229)
        self.assertEqual([item["title"] for item in matched], [SK_HYNIX_HBM4E_TITLE])
        self.assertIn("SK Hynix", matched[0]["keywords"])
        self.assertIn("HBM4E", matched[0]["keywords"])
        # 같은 대형주 뉴스는 다른 테마(사이버·방산·전력·바이오) 촉매로 잡히지 않는다.
        for key in ("cyber_security", "defense_drone", "power_infra", "bio"):
            self.assertEqual(
                match_catalyst_news(news, THEME_UNIVERSES[key], NOW_1229), [], key)

    def test_semiconductor_two_catalysts_trigger_and_noise_is_excluded(self):
        news = catalyst_news(SEMI_CATALYST_TITLES)
        radar = evaluate_trigger("semiconductor", news)
        self.assertEqual(radar["catalyst_count"], 2)
        self.assertIs(radar["conditions"]["catalyst"], True)
        self.assertTrue(radar["triggered"])

        noise_only = evaluate_trigger("semiconductor", catalyst_news(SEMI_NOISE_TITLES))
        self.assertEqual(noise_only["catalyst_count"], 0)
        self.assertIs(noise_only["conditions"]["catalyst"], False)
        self.assertFalse(noise_only["triggered"])

    def test_power_infra_catalysts_trigger_and_noise_is_excluded(self):
        radar = evaluate_trigger("power_infra", catalyst_news(POWER_CATALYST_TITLES))
        self.assertEqual(
            sorted(item["title"] for item in radar["catalysts"]),
            sorted(POWER_CATALYST_TITLES))
        self.assertIs(radar["conditions"]["catalyst"], True)
        self.assertTrue(radar["triggered"])

        english = [news_item("GE Vernova wins U.S. power grid transformer order",
                             market="US", published_at="2026-12-29T01:00:00+00:00")]
        matched = match_catalyst_news(english, THEME_UNIVERSES["power_infra"], NOW_1229)
        self.assertEqual(len(matched), 1)

        noise_only = evaluate_trigger("power_infra",
                                      catalyst_news(POWER_NOISE_TITLES))
        self.assertEqual(noise_only["catalyst_count"], 0)
        self.assertFalse(noise_only["triggered"])

    def test_bio_catalysts_trigger_and_noise_is_excluded(self):
        radar = evaluate_trigger("bio", catalyst_news(BIO_CATALYST_TITLES))
        self.assertEqual(
            sorted(item["title"] for item in radar["catalysts"]),
            sorted(BIO_CATALYST_TITLES))
        self.assertIs(radar["conditions"]["catalyst"], True)
        self.assertTrue(radar["triggered"])

        noise_only = evaluate_trigger("bio", catalyst_news(BIO_NOISE_TITLES))
        self.assertEqual(noise_only["catalyst_count"], 0)
        self.assertFalse(noise_only["triggered"])

    def test_catalyst_outside_36_hour_window_is_not_counted(self):
        old = [news_item(title, published_at="2026-12-27T09:00:00+09:00")
               for title in SEMI_CATALYST_TITLES]
        radar = evaluate_trigger("semiconductor", old)
        self.assertEqual(radar["catalyst_count"], 0)
        self.assertFalse(radar["triggered"])


class Phase3RadarEvaluationTests(unittest.TestCase):
    def test_six_conditions_chase_stage_and_card_for_each_theme(self):
        expectations = {
            "semiconductor": ("반도체·HBM", SEMI_CATALYST_TITLES),
            "power_infra": ("전력 인프라", POWER_CATALYST_TITLES),
            "bio": ("바이오·신약", BIO_CATALYST_TITLES),
        }
        for key, (theme_name, titles) in expectations.items():
            with self.subTest(theme=key):
                radar = evaluate_trigger(key, catalyst_news(titles))
                self.assertEqual(radar["status"], "ok")
                self.assertEqual(radar["score_effect"], 0)
                self.assertEqual(radar["theme_name"], theme_name)
                self.assertEqual(radar["as_of"], "2026-12-29")
                self.assertEqual(radar["universe_count"], 20)
                self.assertEqual(radar["evaluated_count"], 20)
                for condition in ("breadth", "average", "value_multiple",
                                  "gain10", "supply", "catalyst"):
                    self.assertIs(radar["conditions"][condition], True, condition)
                self.assertTrue(radar["triggered"])
                self.assertFalse(radar["chase_warning"])
                leader = radar["leaders"][0]
                self.assertEqual(leader["chase_stage"], CHASE_FIRST_IGNITION)
                self.assertEqual(leader["change_rate"], 12.0)
                self.assertEqual(radar["chase_summary"]["overall"], CHASE_FIRST_IGNITION)

                card = format_sector_radar_card(radar)
                self.assertIn(f"📡 어제의 쏠림 — {theme_name} · 2026-12-29(화)", card)
                self.assertIn("🟢 초기 점화", card)
                self.assertIn("촉매 2건", card)

    def test_not_triggered_returns_empty_card_and_no_telegram_card(self):
        radar = evaluate_trigger("semiconductor", [])
        self.assertEqual(radar["catalyst_count"], 0)
        self.assertFalse(radar["triggered"])
        self.assertEqual(format_sector_radar_card(radar), "")
        summary = build_sector_radar_summary([radar])
        self.assertEqual(summary["cards"], [])
        self.assertEqual(summary["triggered_themes"], [])

        messages = []
        with patch("telegram_bot.send_message", side_effect=messages.append), \
                patch("telegram_bot.time.sleep"):
            from telegram_bot import send_telegram
            send_telegram([], {"saved_days": 1, "saved_themes": 0,
                               "sector_radar": summary})
        joined = "".join(messages)
        self.assertNotIn("어제의 쏠림", joined)
        self.assertNotIn("📡", joined)

    def test_build_evaluates_all_five_themes_and_only_triggered_cards(self):
        histories = {}
        for key in NEW_THEME_KEYS:
            histories.update(trigger_histories(key))
        all_news = catalyst_news(SEMI_CATALYST_TITLES, start_hour=8)
        all_news += catalyst_news(POWER_CATALYST_TITLES, start_hour=10)
        all_news += catalyst_news(BIO_CATALYST_TITLES, start_hour=12)

        with contextlib.redirect_stdout(io.StringIO()) as output:
            radars = build_sector_radar(
                now=NOW_1229, news=all_news,
                history_fetcher=lambda code: histories.get(code, []),
                supply_fetcher=positive_supply)
        self.assertEqual([radar["theme_key"] for radar in radars], ALL_THEME_KEYS)
        self.assertTrue(all(radar["score_effect"] == 0 for radar in radars))
        by_key = {radar["theme_key"]: radar for radar in radars}
        for key in NEW_THEME_KEYS:
            self.assertTrue(by_key[key]["triggered"], key)
        self.assertEqual(by_key["cyber_security"]["status"], "insufficient_data")
        self.assertFalse(by_key["cyber_security"]["triggered"])
        self.assertFalse(by_key["defense_drone"]["triggered"])
        logs = output.getvalue()
        for key in NEW_THEME_KEYS:
            self.assertIn("SECTOR RADAR: " + key, logs)
        summary = build_sector_radar_summary(radars)
        self.assertEqual(summary["triggered_themes"],
                         ["반도체·HBM", "전력 인프라", "바이오·신약"])
        self.assertEqual(len(summary["cards"]), 3)
        self.assertTrue(all("📡 어제의 쏠림" in card for card in summary["cards"]))

        # 반도체 촉매만 있으면 반도체 카드 하나만 나간다(나머지 테마는 미발화 → 카드 없음).
        with contextlib.redirect_stdout(io.StringIO()):
            radars = build_sector_radar(
                now=NOW_1229, news=catalyst_news(SEMI_CATALYST_TITLES),
                history_fetcher=lambda code: histories.get(code, []),
                supply_fetcher=positive_supply)
        summary = build_sector_radar_summary(radars)
        self.assertEqual(summary["triggered_themes"], ["반도체·HBM"])
        self.assertEqual(len(summary["cards"]), 1)
        self.assertIn("📡 어제의 쏠림 — 반도체·HBM", summary["cards"][0])


class Phase3PolicyTests(unittest.TestCase):
    def test_main_large_cap_exclusion_rule_is_unchanged(self):
        source = MAIN_PATH.read_text(encoding="utf-8")
        self.assertIn("{'005930', '000660', '034730', '402340'}", source)
        self.assertIn("대형주·지주사 참고용 제외", source)
        # 초대형주 제외는 추천 경로(main.py)에만 적용되고, 레이더 바스켓은 별도 정책을 쓴다.
        self.assertEqual(source.count("{'005930', '000660', '034730', '402340'}"), 1)

    def test_alert_types_and_observed_types_are_unchanged(self):
        self.assertEqual(len(ALERT_TYPES), 7)
        self.assertEqual(ALERT_TYPES,
                         {"CAPEX", "CONTRACT", "M&A", "EARNINGS",
                          "PRODUCTION", "POLICY", "FOMC"})
        self.assertEqual(RADAR_OBSERVED_TYPES,
                         {"INCIDENT", "GEOPOLITICAL", "DEFENSE_ORDER"})


class Phase3MainIntegrationTests(unittest.TestCase):
    """main.run(): 신규 3개 테마 카드는 발화한 것만 project_status['sector_radar']에 붙는다."""

    def run_main(self, *, radar_result):
        previous = os.getcwd()
        modules = ("main", "finance_engine", "quality_engine")
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                Path("corp_code.csv").write_text(
                    "stock_code,corp_code\n005930,00126380\n", encoding="utf-8")
                for name in modules:
                    sys.modules.pop(name, None)
                main = importlib.import_module("main")
                sender = Mock()
                calls = dict(
                    load_korean_stocks=Mock(return_value=[]),
                    last_load_status=Mock(return_value={"degraded": None}),
                    get_us_news=Mock(return_value=[]),
                    get_korea_news=Mock(return_value=[]),
                    update_backtest_prices=Mock(),
                    save_recommendations=Mock(),
                    save_today_result=Mock(),
                    save_prediction=Mock(),
                    track_rejections=Mock(),
                    send_telegram=sender,
                    build_sector_radar=Mock(return_value=radar_result),
                    get_project_status=Mock(return_value={
                        "saved_days": 0, "saved_themes": 0}),
                )
                with patch.multiple(main, **calls), \
                        contextlib.redirect_stdout(io.StringIO()):
                    results, status = main.run(news_override=[], notify=True,
                                               track_history=True)
                return results, status, calls
            finally:
                os.chdir(previous)
                for name in modules:
                    sys.modules.pop(name, None)

    def test_main_attaches_only_triggered_phase3_cards(self):
        semi = evaluate_trigger("semiconductor", catalyst_news(SEMI_CATALYST_TITLES))
        power = evaluate_trigger("power_infra", catalyst_news(POWER_CATALYST_TITLES))
        bio = evaluate_trigger("bio", [])
        results, status, calls = self.run_main(radar_result=[semi, power, bio])
        self.assertEqual(results, [])
        self.assertEqual(status["sector_radar"]["triggered_themes"],
                         ["반도체·HBM", "전력 인프라"])
        self.assertEqual(len(status["sector_radar"]["cards"]), 2)
        joined = "\n".join(status["sector_radar"]["cards"])
        self.assertIn("어제의 쏠림 — 반도체·HBM", joined)
        self.assertIn("어제의 쏠림 — 전력 인프라", joined)
        self.assertNotIn("바이오·신약", joined)
        sent_status = calls["send_telegram"].call_args.args[1]
        self.assertEqual(sent_status["sector_radar"]["cards"],
                         status["sector_radar"]["cards"])


if __name__ == "__main__":
    unittest.main()
