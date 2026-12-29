"""방산·드론(defense_drone) 섹터 레이더 · 지정학 공습/국방 협약 이벤트 판정 회귀 테스트.

- 2026-12-29 한화시스템(+13.12%, 79,300원) 급등일 실제 일봉·수급 픽스처로 6조건 전부 충족 발화
- 2026-12-29 실제 쿠바 공습 헤드라인 4건 + 한화시스템 국방 R&D 헤드라인 → GEOPOLITICAL /
  DEFENSE_ORDER 60점(추천 문턱 70 미만, 레이더 관측 전용)으로 잡힘
- 2026-12-29 '쿠바 사태, 하루로 끝?…이유 [김현석의 월스트리트나우]' EXPLAINER·시황·칼럼·
  회고·MOU·소비자 드론 제품 기사는 0점/촉매 제외
- 테마 바스켓 21종목은 data/krx_stocks.json 실제 코드·종목명과 일치
- main.run / send_telegram: 두 테마 평가·로그·카드, 텔레그램 3500자 분할 방어
"""
import contextlib
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from breaking_news import ALERT_TYPES, RADAR_OBSERVED_TYPES, TYPES, qualified, scan
from event_engine import build_events, calc_event_score, merge_same_events
from event_understanding_engine import (
    classify_article_role,
    detect_defense_order,
    detect_geopolitical_strike,
    is_defense_event_noise_title,
    understand_event,
)
from sector_radar_engine import (
    CHASE_EXTENDED,
    CHASE_UNCLASSIFIED,
    PERSISTENCE_SINGLE_SPIKE,
    THEME_UNIVERSES,
    build_sector_radar,
    build_sector_radar_summary,
    evaluate_theme_radar,
    format_sector_radar_card,
    match_catalyst_news,
)
from telegram_bot import split_message
from tests.test_sector_radar import (
    NEWS_1125,
    NOW_1126,
    fixture_histories,
    supply_1125,
    supply_rows,
)
from theme_engine import (
    DEFENSE_DRONE_CATALYST_KEYWORDS,
    DEFENSE_DRONE_EXCLUDE_TITLE_TERMS,
    build_event_analysis_themes,
)

ROOT = Path(__file__).resolve().parent.parent
DEFENSE_FIXTURE_PATH = ROOT / "fixtures" / "sector_radar_defense_drone.json"
KRX_STOCKS_PATH = ROOT / "data" / "krx_stocks.json"

NOW_1229 = datetime.fromisoformat("2026-12-29T23:40:00+09:00")
NOW_1229_UTC = datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)
THEME = THEME_UNIVERSES["defense_drone"]

# 2026-12-29 Morning Stock Bot run 52449372349 입력에서 확인된 실제 헤드라인.
CUBA_STRIKE_TITLES = [
    "China’s Wang Yi opposes U.S. strikes on Cuba, cites international law",
    "Trump set for showdown with Congress over Cuba strikes",
    "US gives Cuba a ‘short’ window to negotiate after strikes",
    "Australia opposes U.S. strikes on Cuba, urges diplomacy",
    "US strikes on Cuba",
]
# 같은 날 한국 언론 실제 보도 제목(연합뉴스·뉴스핌 등, 2026-12-28).
KOREAN_CUBA_TITLES = [
    "트럼프, 한밤 쿠바 제한적 공습…\"드론·미사일 프로그램 타격\"(종합3보)",
    "美, 쿠바 전격 공습...트럼프 \"아바나항 군사시설·해군 조선소 파괴\"",
    "美, 새벽 쿠바에 제한적 기습 공격…\"드론·미사일 정밀타격\"(종합2보)",
]
# 2026-12-28~29 실제 한화시스템 국방 R&D 보도 제목.
HANWHA_DEFENSE_TITLES = [
    "한화시스템, 유·무인 복합체계 이끌 '자율 전투 AI' 개발 착수",
    "한화시스템, 233억 규모 ‘자율전투 AI’ 개발 착수",
    "한화시스템, 지상·공중·우주 잇는 ‘미래형 전술통신망’ 개발 착수",
    "한화시스템, 미래 전장의 '두뇌' 자율전투 AI 개발 착수",
    "“통신 끊겨도 스스로 교전”… 한화시스템, 233억 국방 AI 개발",
    "한화시스템, 233억원 자율전투체계 협약",
]
CUBA_EXPLAINER_TITLE = (
    "쿠바 사태, 하루로 끝?…후반 회복세, 메모리만 소외된 이유 [김현석의 월스트리트나우]"
)

NOISE_TITLES = [
    CUBA_EXPLAINER_TITLE,
    "[특징주] 한화시스템, 쿠바 공습·자율전투 AI 협약에 급등",
    "방산주, 美 쿠바 공습에 일제히 강세",
    "Opinion: The US strikes on Cuba are a strategic mistake",
    "Why the US strikes on Cuba matter for defense stocks",
    "지난해 쿠바 공습 이후 방산주 흐름 돌아보니",
    "Best drones for beginners in 2027",
    "Drone light show lights up Seoul sky",
    "한화시스템·LIG, 대드론 업무협약(MOU) 체결",
    "한화시스템, 방산 수주 전망",
]


def defense_fixture_histories():
    data = json.loads(DEFENSE_FIXTURE_PATH.read_text(encoding="utf-8"))
    return {
        code: [
            {"date": f"{day[:4]}-{day[4:6]}-{day[6:8]}", "close": close, "volume": volume}
            for day, (close, volume) in sorted(item["bars"].items())
        ]
        for code, item in data["stocks"].items()
    }


def supply_1229():
    """2026-12-29 상위 3종목 수급(네이버 trend 실측값)."""
    return {
        "012450": supply_rows("20261229", 13547, 8228, -21280),
        "272210": supply_rows("20261229", 188287, 219423, -395451),
        "079550": supply_rows("20261229", 46458, -31885, -15395),
    }


def news_1229():
    """2026-12-29 리플레이 입력: 실제 헤드라인(발행시각 포함) + 오탐 방지 노이즈."""
    items = [
        ("China’s Wang Yi opposes U.S. strikes on Cuba, cites international law",
         "US", "Investing_Tech", "2026-12-29T04:20:13+00:00"),
        ("Trump set for showdown with Congress over Cuba strikes",
         "US", "FT_International", "2026-12-29T00:52:44+00:00"),
        ("US gives Cuba a ‘short’ window to negotiate after strikes",
         "US", "FT_International", "2026-12-28T18:48:58+00:00"),
        ("Australia opposes U.S. strikes on Cuba, urges diplomacy",
         "US", "Investing_Tech", "2026-12-29T04:17:00+00:00"),
        (CUBA_EXPLAINER_TITLE, "KR", "한국경제_증권", "2026-12-29T08:30:00+09:00"),
        ("한화시스템, 지상·공중·우주 잇는 '미래형 전술통신망' 개발 착수",
         "KR", "전자신문", "2026-12-28T11:06:15+09:00"),
        ("한화시스템, 유·무인 복합체계 이끌 '자율 전투 AI' 개발 착수",
         "KR", "연합뉴스", "2026-12-29T09:05:59+09:00"),
        ("한화시스템, 233억 규모 ‘자율전투 AI’ 개발 착수",
         "KR", "이투데이", "2026-12-29T08:57:00+09:00"),
        ("한화시스템, 미래 전장의 '두뇌' 자율전투 AI 개발 착수",
         "KR", "파이낸셜뉴스", "2026-12-29T13:53:48+09:00"),
        ("“통신 끊겨도 스스로 교전”… 한화시스템, 233억 국방 AI 개발",
         "KR", "매일경제", "2026-12-29T14:32:12+09:00"),
        ("한화시스템, 233억원 자율전투체계 협약",
         "KR", "fixture", "2026-12-29T10:00:00+09:00"),
        ("[특징주] 한화시스템, 쿠바 공습·자율전투 AI 협약에 급등",
         "KR", "fixture", "2026-12-29T10:30:00+09:00"),
        ("방산주, 美 쿠바 공습에 일제히 강세",
         "KR", "fixture", "2026-12-29T10:10:00+09:00"),
        ("Opinion: The US strikes on Cuba are a strategic mistake",
         "US", "fixture", "2026-12-29T02:00:00+00:00"),
        ("Why the US strikes on Cuba matter for defense stocks",
         "US", "fixture", "2026-12-29T03:00:00+00:00"),
    ]
    return [
        {"title": title, "summary": "", "market": market, "source": source,
         "published_at": stamp, "link": f"https://example.test/defense-1229/{index}"}
        for index, (title, market, source, stamp) in enumerate(items)
    ]


def article(title, *, summary="", market="KR", source="fixture", link=None,
            published_at=None):
    return {
        "title": title,
        "summary": summary,
        "market": market,
        "source": source,
        "link": link or "https://example.test/defense/" + str(abs(hash(title))),
        "published_at": published_at or (NOW_1229_UTC.isoformat()),
    }


def radar_1229(news=None, supply=None, now=NOW_1229):
    provider = None if supply is None else supply.get
    return evaluate_theme_radar(
        "defense_drone", defense_fixture_histories(), supply_provider=provider,
        news=news_1229() if news is None else news, now=now)


class DefenseDroneUniverseTests(unittest.TestCase):
    def test_basket_codes_and_names_exist_in_krx_stocks(self):
        krx = {stock["code"]: stock["name"]
               for stock in json.loads(KRX_STOCKS_PATH.read_text(encoding="utf-8"))["stocks"]}
        stocks = THEME["stocks"]
        codes = [stock["code"] for stock in stocks]
        self.assertGreaterEqual(len(stocks), 15)
        self.assertLessEqual(len(stocks), 25)
        self.assertEqual(len(codes), len(set(codes)))
        for stock in stocks:
            with self.subTest(code=stock["code"]):
                self.assertEqual(krx.get(stock["code"]), stock["name"])

    def test_core_defense_leaders_are_in_basket(self):
        by_code = {stock["code"]: stock["name"] for stock in THEME["stocks"]}
        expected = {
            "272210": "한화시스템",
            "012450": "한화에어로스페이스",
            "064350": "현대로템",
            "047810": "한국항공우주",
            "079550": "LIG디펜스앤에어로스페이스",
            "042660": "한화오션",
            "103140": "풍산",
            "003570": "SNT다이내믹스",
            "065450": "빅텍",
            "013810": "스페코",
            "010820": "퍼스텍",
            "448710": "코츠테크놀로지",
            "361390": "제노코",
            "099320": "쎄트렉아이",
            "218410": "RFHIC",
            "214430": "아이쓰리시스템",
            "211270": "AP위성",
            "189300": "인텔리안테크",
            "274090": "켄코아에어로스페이스",
            "005870": "휴니드테크놀러지스",
            "417030": "니어스랩",
        }
        self.assertEqual(by_code, expected)
        self.assertEqual(THEME["name"], "방산·드론")

    def test_theme_reuses_shared_defense_dictionary_and_noise_filter(self):
        self.assertIs(THEME["catalyst_keywords"], DEFENSE_DRONE_CATALYST_KEYWORDS)
        self.assertIs(THEME["catalyst_exclude_title_terms"], DEFENSE_DRONE_EXCLUDE_TITLE_TERMS)
        self.assertIs(THEME["catalyst_noise_filter"], is_defense_event_noise_title)
        for word in ("방산", "드론", "대드론", "미사일", "전술통신", "자율전투",
                     "방위사업청", "공습", "국방"):
            self.assertIn(word, DEFENSE_DRONE_CATALYST_KEYWORDS)


class DefenseDroneReplay20261229Tests(unittest.TestCase):
    """2026-12-29 한화시스템 +13.12% 실제 일봉·수급·뉴스 리플레이."""

    def test_2026_12_29_replay_triggers_all_six_conditions(self):
        radar = radar_1229(supply=supply_1229())
        self.assertEqual(radar["status"], "ok")
        self.assertEqual(radar["score_effect"], 0)
        self.assertEqual(radar["as_of"], "2026-12-29")
        self.assertEqual(radar["universe_count"], 21)
        self.assertEqual(radar["evaluated_count"], 14)
        self.assertEqual(
            [item["name"] for item in radar["missing"]],
            ["코츠테크놀로지", "제노코", "RFHIC", "아이쓰리시스템", "AP위성",
             "인텔리안테크", "켄코아에어로스페이스"])
        self.assertTrue(all(item["reason"] == "신호일 시세 없음" for item in radar["missing"]))

        self.assertEqual(radar["breadth"]["up5_count"], 8)
        self.assertAlmostEqual(radar["breadth"]["up5_ratio"], 0.5714, places=4)
        self.assertEqual(radar["breadth"]["up10_count"], 2)
        self.assertEqual(radar["breadth"]["up_count"], 14)
        self.assertAlmostEqual(radar["average_change"], 6.07, places=2)
        self.assertAlmostEqual(radar["theme_value_multiple"], 1.55, places=2)
        self.assertAlmostEqual(radar["leader_value_multiple"], 3.24, places=2)

        # 테마 합산 거래대금은 20일 평균 1.55배로 2.0배 미달이지만
        # 대장주 한화시스템 3.24배(>=3.0배)로 거래대금 조건을 통과한다.
        self.assertLess(radar["theme_value_multiple"], 2.0)
        self.assertGreaterEqual(radar["leader_value_multiple"], 3.0)
        self.assertEqual([leader["name"] for leader in radar["leaders"]],
                         ["한화에어로스페이스", "한화시스템", "LIG디펜스앤에어로스페이스"])
        leaders = {leader["code"]: leader for leader in radar["leaders"]}
        self.assertAlmostEqual(leaders["272210"]["change_rate"], 13.12, places=2)
        self.assertEqual(leaders["272210"]["close"], 79300.0)
        self.assertAlmostEqual(leaders["272210"]["value_multiple"], 3.24, places=2)
        self.assertAlmostEqual(leaders["272210"]["volume_multiple"], 2.71, places=2)
        self.assertEqual(leaders["272210"]["supply"]["foreign_net"], 188287)
        self.assertEqual(leaders["272210"]["supply"]["institution_net"], 219423)
        self.assertAlmostEqual(leaders["012450"]["change_rate"], 5.71, places=2)
        self.assertAlmostEqual(leaders["079550"]["change_rate"], 6.18, places=2)

        self.assertTrue(radar["supply_available"])
        self.assertFalse(radar["unverified_supply"])
        self.assertEqual(radar["supply"]["net_sum"], 444058)
        self.assertEqual(radar["catalyst_count"], 9)
        for key in ("breadth", "average", "value_multiple", "gain10", "supply", "catalyst"):
            self.assertIs(radar["conditions"][key], True, key)
        self.assertTrue(radar["triggered"])
        self.assertFalse(radar["chase_warning"])
        self.assertEqual(radar["chase_summary"]["overall"], CHASE_EXTENDED)
        self.assertEqual(radar["chase_summary"]["label"], "🟡 추세 연장 우세")
        self.assertEqual(radar["chase_summary"]["counts"],
                         {"FIRST_IGNITION": 0, CHASE_EXTENDED: 1, "EXHAUSTED": 0,
                          CHASE_UNCLASSIFIED: 2})
        self.assertEqual(leaders["272210"]["chase_stage"], CHASE_EXTENDED)
        self.assertEqual(leaders["272210"]["persistence_tag"], PERSISTENCE_SINGLE_SPIKE)
        self.assertEqual(leaders["012450"]["chase_stage"], CHASE_UNCLASSIFIED)

    def test_2026_12_29_catalysts_are_exact_headlines(self):
        radar = radar_1229(supply=supply_1229())
        self.assertEqual(
            sorted(item["title"] for item in radar["catalysts"]),
            sorted([
                "“통신 끊겨도 스스로 교전”… 한화시스템, 233억 국방 AI 개발",
                "한화시스템, 미래 전장의 '두뇌' 자율전투 AI 개발 착수",
                "China’s Wang Yi opposes U.S. strikes on Cuba, cites international law",
                "Australia opposes U.S. strikes on Cuba, urges diplomacy",
                "한화시스템, 233억원 자율전투체계 협약",
                "Trump set for showdown with Congress over Cuba strikes",
                "한화시스템, 유·무인 복합체계 이끌 '자율 전투 AI' 개발 착수",
                "한화시스템, 233억 규모 ‘자율전투 AI’ 개발 착수",
                "US gives Cuba a ‘short’ window to negotiate after strikes",
            ]))
        # 36시간 창 밖(2026-12-28 11:06 KST)인 전자신문 기사는 세지 않는다.
        titles = [item["title"] for item in radar["catalysts"]]
        self.assertNotIn("한화시스템, 지상·공중·우주 잇는 '미래형 전술통신망' 개발 착수", titles)
        # 노이즈(EXPLAINER·특징주·강세·의견·회고)는 하나도 들어오지 않는다.
        for noise in NOISE_TITLES:
            self.assertNotIn(noise, titles)
        self.assertEqual(CUBA_EXPLAINER_TITLE in titles, False)

    def test_2026_12_29_card_shows_numbers_and_excludes_noise(self):
        radar = radar_1229(supply=supply_1229())
        card = format_sector_radar_card(radar)
        self.assertIn("📡 어제의 쏠림 — 방산·드론 · 2026-12-29(화)", card)
        self.assertIn("어제의 쏠림 등급: 🟡 추세 연장 우세 — 🟢 초기 점화 0 · 🟡 추세 연장 1 · 🔴 과열·추격 주의 0", card)
        self.assertIn("브레드스 8/21 +5%↑ (평가 14/21) · 평균 +6.07% · 거래대금 4,735억 (20일 평균 1.6배)", card)
        self.assertIn("+10%↑ 2종목 · 상승 14종목", card)
        self.assertIn("1. <a href=\"https://m.stock.naver.com/domestic/stock/012450/total\">한화에어로스페이스</a> +5.71%", card)
        self.assertIn("2. <a href=\"https://m.stock.naver.com/domestic/stock/272210/total\">한화시스템</a> +13.12%", card)
        self.assertIn("기관 +21.94만주·외국인 +18.83만주", card)
        self.assertIn("🟡 추세 연장 · 거래대금 3.2배 · 거래량 2.7배 · 단발 급등·되돌림 주의(SINGLE_SPIKE)", card)
        self.assertIn("촉매 9건", card)
        for noise in ("특징주", "Opinion", "Why the US strikes", "쿠바 사태", "Best drones"):
            self.assertNotIn(noise, card)

    def test_2026_12_29_without_catalysts_does_not_trigger(self):
        radar = radar_1229(news=[], supply=supply_1229())
        self.assertEqual(radar["catalyst_count"], 0)
        self.assertIs(radar["conditions"]["catalyst"], False)
        self.assertIs(radar["conditions"]["supply"], True)
        self.assertFalse(radar["triggered"])
        self.assertEqual(format_sector_radar_card(radar), "")

    def test_2026_12_29_negative_top3_supply_blocks_trigger(self):
        negative = {
            "012450": supply_rows("20261229", -13547, -8228, 21280),
            "272210": supply_rows("20261229", -188287, -219423, 395451),
            "079550": supply_rows("20261229", -46458, 31885, 15395),
        }
        radar = radar_1229(supply=negative)
        self.assertIs(radar["conditions"]["supply"], False)
        self.assertFalse(radar["triggered"])
        self.assertEqual(format_sector_radar_card(radar), "")


class DefenseDroneCatalystFilterTests(unittest.TestCase):
    def test_2026_12_29_noise_titles_are_not_catalysts(self):
        now = NOW_1229
        news = [
            {"title": title, "summary": "", "market": "KR", "source": "fixture",
             "link": "https://example.test/noise/" + str(index),
             "published_at": "2026-12-29T10:00:00+09:00"}
            for index, title in enumerate(NOISE_TITLES)
        ]
        self.assertEqual(match_catalyst_news(news, THEME, now), [])
        for title in NOISE_TITLES:
            with self.subTest(title=title):
                self.assertTrue(is_defense_event_noise_title(title))

    def test_2026_12_29_real_headlines_are_catalysts(self):
        matched = match_catalyst_news(news_1229(), THEME, NOW_1229)
        titles = [item["title"] for item in matched]
        self.assertEqual(len(titles), 9)
        for title in CUBA_STRIKE_TITLES[:-1]:
            self.assertIn(title, titles)
        for title in ("한화시스템, 233억원 자율전투체계 협약",
                      "한화시스템, 유·무인 복합체계 이끌 '자율 전투 AI' 개발 착수",
                      "한화시스템, 233억 규모 ‘자율전투 AI’ 개발 착수",
                      "한화시스템, 미래 전장의 '두뇌' 자율전투 AI 개발 착수",
                      "“통신 끊겨도 스스로 교전”… 한화시스템, 233억 국방 AI 개발"):
            self.assertIn(title, titles)
        wang = next(item for item in matched if item["title"].startswith("China’s Wang Yi"))
        self.assertIn("strikes on", wang["keywords"])
        self.assertIn("u.s. strikes", wang["keywords"])

    def test_36h_window_boundary_and_duplicate_link_counted_once(self):
        def entry(title, stamp, link):
            return {"title": title, "summary": "", "market": "US", "source": "fixture",
                    "published_at": stamp, "link": link}

        news = [
            entry("US strikes on Cuba", "2026-12-28T11:40:00+09:00", "https://example.test/d1"),
            entry("US strikes on Cuba", "2026-12-28T11:39:00+09:00", "https://example.test/d2"),
            entry("사본: 중국, 미국의 쿠바 공습 반대", "2026-12-29T10:00:00+09:00", "https://example.test/d1"),
            entry("한화시스템, 미래 전장의 '두뇌' 자율전투 AI 개발 착수",
                  "2026-12-29T13:53:48+09:00", "https://example.test/d3"),
        ]
        matched = match_catalyst_news(news, THEME, NOW_1229)
        self.assertEqual([item["link"] for item in matched],
                         ["https://example.test/d3", "https://example.test/d1"])

    def test_defense_noise_filter_does_not_change_cyber_catalysts(self):
        canada = "Demand for cash jumps in Canada after cyber-attack warning"
        news = [{"title": canada, "summary": "", "market": "US", "source": "YahooFinance",
                 "link": "https://example.test/ca", "published_at": "2026-12-25T10:00:00+09:00"}]
        now = datetime.fromisoformat("2026-12-26T08:00:00+09:00")
        cyber_matched = match_catalyst_news(news, THEME_UNIVERSES["cyber_security"], now)
        self.assertEqual([item["title"] for item in cyber_matched], [canada])
        defense_matched = match_catalyst_news(news, THEME, now)
        self.assertEqual(defense_matched, [])


class GeopoliticalAndDefenseOrderEventTests(unittest.TestCase):
    def test_2026_12_29_cuba_strike_headlines_become_geopolitical_60(self):
        for title in CUBA_STRIKE_TITLES:
            with self.subTest(title=title):
                item = article(title, market="US", source="fixture")
                self.assertTrue(detect_geopolitical_strike(item["title"], ""))
                result = understand_event(item)
                self.assertTrue(result["is_real_event"], title)
                self.assertEqual(result["event_type"], "GEOPOLITICAL", title)
                score, reasons = calc_event_score(item)
                self.assertEqual(score, 60)
                self.assertLess(score, 70)
                self.assertTrue(any("사건유형:GEOPOLITICAL" in reason for reason in reasons))
                self.assertTrue(any("GEOPOLITICAL 상한 60" in reason for reason in reasons))

    def test_korean_cuba_strike_headlines_become_geopolitical_60(self):
        for title in KOREAN_CUBA_TITLES:
            with self.subTest(title=title):
                result = understand_event(article(title))
                self.assertTrue(result["is_real_event"], title)
                self.assertEqual(result["event_type"], "GEOPOLITICAL", title)
                self.assertEqual(calc_event_score(article(title))[0], 60)

    def test_2026_12_29_hanwha_defense_headlines_become_defense_order_60(self):
        for title in HANWHA_DEFENSE_TITLES:
            with self.subTest(title=title):
                item = article(title)
                self.assertTrue(detect_defense_order(item["title"], ""))
                result = understand_event(item)
                self.assertTrue(result["is_real_event"], title)
                self.assertEqual(result["event_type"], "DEFENSE_ORDER", title)
                score, reasons = calc_event_score(item)
                self.assertEqual(score, 60)
                self.assertLess(score, 70)
                self.assertTrue(any("사건유형:DEFENSE_ORDER" in reason for reason in reasons))

    def test_english_defense_contract_headline_becomes_defense_order(self):
        item = article("Hanwha Systems wins $233 million defense AI contract",
                       market="US", source="fixture")
        result = understand_event(item)
        self.assertEqual(result["event_type"], "DEFENSE_ORDER")
        self.assertEqual(calc_event_score(item)[0], 60)

    def test_explainer_column_opinion_reaction_titles_stay_no_event(self):
        for title in NOISE_TITLES:
            with self.subTest(title=title):
                item = article(title, market="US" if title.isascii() else "KR")
                self.assertFalse(detect_geopolitical_strike(title, ""), title)
                self.assertFalse(detect_defense_order(title, ""), title)
                result = understand_event(item)
                self.assertFalse(result["is_real_event"], title)
                self.assertEqual(result["event_type"], "NO_EVENT", title)
                self.assertEqual(calc_event_score(item)[0], 0, title)
        self.assertEqual(classify_article_role(CUBA_EXPLAINER_TITLE), "EXPLAINER")

    def test_geopolitical_observed_events_never_enter_important_events_or_theme_routes(self):
        news = [article(title, market="US") for title in CUBA_STRIKE_TITLES]
        news += [article(title) for title in HANWHA_DEFENSE_TITLES[:2]]
        events = build_events([dict(item) for item in news])
        self.assertEqual(len(events), 7)
        self.assertEqual({event["event_type"] for event in events},
                         {"GEOPOLITICAL", "DEFENSE_ORDER"})
        for event in events:
            self.assertEqual(event["event_score"], 60)
            self.assertEqual(event["event_grade"], "B")
            self.assertEqual(event["evidence_strength"], "MEDIUM")
        self.assertEqual([event for event in events if event.get("event_score", 0) >= 70], [])
        self.assertEqual(build_event_analysis_themes(events), [])

    def test_corroboration_bonus_cannot_lift_observed_events_over_60(self):
        for title in (CUBA_STRIKE_TITLES[1], HANWHA_DEFENSE_TITLES[0]):
            with self.subTest(title=title):
                item = article(title)
                with patch("event_engine.corroboration_bonus", return_value=10):
                    events = merge_same_events([dict(item)])
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["event_score"], 60)
                self.assertLess(events[0]["event_score"], 70)

    def test_breaking_news_treats_geopolitical_and_defense_order_as_radar_observed(self):
        self.assertIn("GEOPOLITICAL", RADAR_OBSERVED_TYPES)
        self.assertIn("DEFENSE_ORDER", RADAR_OBSERVED_TYPES)
        self.assertIn("GEOPOLITICAL", TYPES)
        self.assertIn("DEFENSE_ORDER", TYPES)
        self.assertEqual(ALERT_TYPES,
                         {'CAPEX', 'CONTRACT', 'M&A', 'EARNINGS',
                          'PRODUCTION', 'POLICY', 'FOMC'})
        for event_type in ("GEOPOLITICAL", "DEFENSE_ORDER"):
            with self.subTest(event_type=event_type):
                event = {
                    "event_type": event_type, "event_score": 80,
                    "event_title": "미군, 쿠바 군사시설 공습",
                    "evidence_strength": "STRONG",
                    "articles": [article(CUBA_STRIKE_TITLES[0], market="US")],
                }
                self.assertFalse(qualified(event))
                with patch("breaking_news.headline_action", return_value=True), \
                        patch("breaking_news.domestic_evidence", return_value="KOREAN_TEXT"):
                    self.assertFalse(qualified(event))

    def test_scan_observes_geopolitical_and_defense_order_without_queueing_alert(self):
        state = {"version": 1, "records": [], "activation": {"phase": "ready"}}
        news = [article(CUBA_STRIKE_TITLES[1], market="US",
                        published_at="2026-12-29T00:52:44+00:00"),
                article(HANWHA_DEFENSE_TITLES[0],
                        published_at="2026-12-29T09:05:59+09:00")]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            added, baseline = scan(state, news, NOW_1229_UTC)
        self.assertEqual((added, baseline), (0, 0))
        self.assertEqual(state["records"], [])
        self.assertIn("BREAKING RADAR-ONLY OBSERVE", output.getvalue())
        self.assertIn("GEOPOLITICAL", output.getvalue())
        self.assertIn("DEFENSE_ORDER", output.getvalue())


class DefenseDroneBuildAndReportingTests(unittest.TestCase):
    def test_build_sector_radar_evaluates_both_themes_and_logs(self):
        cyber_histories = fixture_histories()
        defense_histories = defense_fixture_histories()

        def histories(code):
            return cyber_histories.get(code) or defense_histories.get(code) or []

        def supply(code):
            if code in supply_1229():
                return supply_1229()[code]
            return supply_1125().get(code, [])

        with contextlib.redirect_stdout(io.StringIO()) as output:
            radars = build_sector_radar(now=NOW_1229, news=NEWS_1125 + news_1229(),
                                        history_fetcher=histories, supply_fetcher=supply,
                                        theme_keys=["cyber_security", "defense_drone"])
        self.assertEqual([radar["theme_key"] for radar in radars],
                         ["cyber_security", "defense_drone"])
        by_key = {radar["theme_key"]: radar for radar in radars}
        self.assertEqual(by_key["cyber_security"]["as_of"], "2026-12-24")
        self.assertTrue(by_key["defense_drone"]["triggered"])
        logs = output.getvalue()
        self.assertIn("SECTOR RADAR: cyber_security", logs)
        self.assertIn("SECTOR RADAR: defense_drone", logs)
        self.assertIn("triggered=True evaluated=14/21", logs)
        summary = build_sector_radar_summary(radars)
        self.assertIn("방산·드론", summary["triggered_themes"])

    def test_telegram_renders_both_theme_cards_and_splits_under_3500_chars(self):
        cyber = evaluate_theme_radar("cyber_security", fixture_histories(),
                                     supply_provider=supply_1125().get, news=NEWS_1125,
                                     now=NOW_1126)
        defense = radar_1229(supply=supply_1229())
        cards = [format_sector_radar_card(cyber), format_sector_radar_card(defense)]
        self.assertTrue(all(cards))
        messages = []
        with patch("telegram_bot.send_message", side_effect=messages.append), \
                patch("telegram_bot.time.sleep"):
            from telegram_bot import send_telegram
            send_telegram([], {"saved_days": 1, "saved_themes": 0,
                               "sector_radar": {"cards": cards,
                                                "triggered_themes": ["사이버보안", "방산·드론"]}})
        joined = "".join(messages)
        self.assertTrue(all(len(part) <= 3500 for part in messages))
        self.assertIn("📡 어제의 쏠림 — 사이버보안", joined)
        self.assertIn("📡 어제의 쏠림 — 방산·드론", joined)

        # 두 카드 + 긴 본문이 3500자를 넘으면 줄 단위로 나눠 보낸다.
        long_status = {"saved_days": 1, "saved_themes": 0,
                       "sector_radar": {"cards": cards + ["📡 어제의 쏠림 — 방산·드론 · 추가\n" + "가" * 2200],
                                        "triggered_themes": ["사이버보안", "방산·드론"]}}
        messages = []
        with patch("telegram_bot.send_message", side_effect=messages.append), \
                patch("telegram_bot.time.sleep"):
            send_telegram([], long_status)
        self.assertGreaterEqual(len(messages), 2)
        self.assertTrue(all(len(part) <= 3500 for part in messages))
        self.assertEqual(
            sum(1 for part in messages if "어제의 쏠림 — 방산·드론" in part), 1)
        self.assertTrue(any("어제의 쏠림 — 사이버보안" in part for part in messages))
        self.assertEqual(split_message("a\n" + "나" * 3500), ["a", "나" * 3500])


class DefenseNewsMainIntegrationTests(unittest.TestCase):
    """main.run(): 관측 전용 방산·지정학 뉴스만 들어오면 추천·이력 저장이 일어나지 않는다."""

    def run_main(self, *, news=None, radar_result=None, notify=False):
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
                    build_sector_radar=Mock(return_value=radar_result or []),
                    get_project_status=Mock(return_value={
                        "saved_days": 0, "saved_themes": 0}),
                )
                with patch.multiple(main, **calls), \
                        contextlib.redirect_stdout(io.StringIO()) as output:
                    results, status = main.run(news_override=news or [], notify=notify,
                                               track_history=True)
                return results, status, calls, output.getvalue()
            finally:
                os.chdir(previous)
                for name in modules:
                    sys.modules.pop(name, None)

    def test_observed_only_news_does_not_recommend_or_save_history(self):
        news = [article(title, market="US") for title in CUBA_STRIKE_TITLES[:3]]
        news += [article(title) for title in HANWHA_DEFENSE_TITLES[:2]]
        results, status, calls, output = self.run_main(news=news)
        self.assertEqual(results, [])
        analysis = status["analysis_status"]
        self.assertEqual(analysis["event_count"], 5)
        self.assertEqual(analysis["strong_event_count"], 0)
        self.assertEqual(analysis["analyzed_count"], 0)
        self.assertEqual(analysis["selected_count"], 0)
        self.assertEqual(calls["save_today_result"].call_args.args[0], [])
        self.assertEqual(calls["save_recommendations"].call_args.args[0], [])
        calls["save_prediction"].assert_not_called()
        self.assertIn("GEOPOLITICAL", output)
        self.assertIn("DEFENSE_ORDER", output)

    def test_main_attaches_both_theme_cards_to_sector_radar_status(self):
        cyber = evaluate_theme_radar("cyber_security", fixture_histories(),
                                     supply_provider=supply_1125().get, news=NEWS_1125,
                                     now=NOW_1126)
        defense = radar_1229(supply=supply_1229())
        results, status, calls, _ = self.run_main(news=[], radar_result=[cyber, defense],
                                                  notify=True)
        self.assertEqual(results, [])
        self.assertEqual(status["analysis_status"]["selected_count"], 0)
        self.assertEqual(status["sector_radar"]["triggered_themes"], ["사이버보안", "방산·드론"])
        self.assertEqual(len(status["sector_radar"]["cards"]), 2)
        sent_status = calls["send_telegram"].call_args.args[1]
        self.assertEqual(sent_status["sector_radar"]["cards"], status["sector_radar"]["cards"])


if __name__ == "__main__":
    unittest.main()
