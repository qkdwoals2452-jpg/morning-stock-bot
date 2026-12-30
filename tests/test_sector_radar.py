"""섹터 쏠림 레이더 회귀 테스트.

- 2026-11-25 안랩·사이버보안 급등일(실제 네이버 일봉 픽스처) → 발화·카드 검증
- 2025-04-04 안철수 정치 테마(합성 픽스처, 평균 +2.42%) → 평균 조건 미달로 미발화
- 2026-11-18 약한 쏠림(실제 픽스처, 거래대금 1.5배) → 거래대금 조건 미달로 미발화
- 수급 API 실패·부분 실패·데이터 부족·촉매 0~1건·36시간 경계값
- main.run / send_telegram 통합(발화 시에만 카드, 레이더 예외 격리)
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

import requests

from sector_radar_engine import (
    THEME_UNIVERSES,
    build_sector_radar,
    build_sector_radar_summary,
    evaluate_theme_radar,
    fetch_supply_trend,
    format_sector_radar_card,
    match_catalyst_news,
    parse_supply_rows,
    sector_radar_enabled,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_PATH = ROOT / "fixtures" / "sector_radar_cyber_security.json"

NOW_1126 = datetime.fromisoformat("2026-11-26T08:00:00+09:00")
NOW_1119 = datetime.fromisoformat("2026-11-19T08:00:00+09:00")
NOW_0405 = datetime.fromisoformat("2025-04-05T08:00:00+09:00")
NOW_1226 = datetime.fromisoformat("2026-12-26T08:00:00+09:00")

THEME = THEME_UNIVERSES["cyber_security"]
ANLAB = "053800"
JINIANS = "263860"
RAON = "042510"

NEWS_1125 = [
    {"title": "美 CIA·ODNI 공개출처 시스템 해킹…비밀 정보 일부 노출", "market": "US",
     "source": "연합뉴스", "published_at": "2026-11-24T22:10:00+09:00",
     "link": "https://example.test/news/1", "summary": ""},
    {"title": "하나저축은행, 불법 침입으로 고객 552명 개인신용정보 유출", "market": "KR",
     "source": "전자신문", "published_at": "2026-11-25T10:30:00+09:00",
     "link": "https://example.test/news/2", "summary": ""},
    {"title": "금융위, 전자금융감독규정 개정 예고…보안 취약점 평가 연 2회로", "market": "KR",
     "source": "IT조선", "published_at": "2026-11-25T14:00:00+09:00",
     "link": "https://example.test/news/3", "summary": ""},
    # 시황 기사('특징주')는 촉매로 세지 않는다.
    {"title": "[특징주] 안랩 '상한가'… 美 CIA·국가정보국 해킹에 매수세", "market": "KR",
     "source": "파이낸셜뉴스", "published_at": "2026-11-25T13:40:00+09:00",
     "link": "https://example.test/news/4", "summary": ""},
    # 36시간 창 밖.
    {"title": "금융권 해킹 사고 잇따르자 금융위 규제 강화", "market": "KR",
     "source": "연합뉴스", "published_at": "2026-11-22T09:00:00+09:00",
     "link": "https://example.test/news/5", "summary": ""},
    # 무관 기사.
    {"title": "삼성전자, 4분기 실적 컨센서스 상회", "market": "KR",
     "source": "한국경제", "published_at": "2026-11-25T09:00:00+09:00",
     "link": "https://example.test/news/6", "summary": ""},
]

# 2026-12-25 Morning Stock Bot run 51712567262 실전 표본.
# 실제 사이버 공격 경고 1건은 촉매로 남고, 광고·뉴스레터 곁가지·CSR 3건은 촉매에서 빠져야 한다.
CANADA_CYBER_WARNING_TITLE = "Demand for cash jumps in Canada after cyber-attack warning"
SPYHUNTER_AD_TITLE = (
    "Don't Let One File Shut Down Your Business: Ransomware Protection Starts Now "
    "With SpyHunter Anti-Malware"
)
AI_JOBS_TITLE = "AI Is Killing Jobs, Just Not in the Way We Expected"
AI_JOBS_NEWSLETTER_SUMMARY = (
    "Plus, bosses are freaking out about cyberattacks, and a CEO's untimely death "
    "underscores the importance of succession planning"
)
TOSS_CSR_TITLE = "토스증권 보안팀, 해킹방어 대회 상금 600만원 기부"


def fixture_histories():
    """fixtures/sector_radar_cyber_security.json → 엔진이 받는 일봉 목록."""
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    histories = {}
    for code, item in data["stocks"].items():
        histories[code] = [
            {"date": f"{day[:4]}-{day[4:6]}-{day[6:8]}", "close": close, "volume": volume}
            for day, (close, volume) in sorted(item["bars"].items())
        ]
    return histories


def supply_rows(day, foreign, institution, individual=-1):
    return [{"date": day, "foreign_net": foreign, "institution_net": institution,
             "individual_net": individual, "foreign_hold_ratio": 20.0}]


def supply_1125():
    """2026-11-25 상위 3종목 수급. 안랩 수치는 네이버 trend 실측값."""
    return {
        ANLAB: supply_rows("20261125", 31275, 69524, -88596),
        JINIANS: supply_rows("20261125", 25000, 40000, -65000),
        RAON: supply_rows("20261125", 12000, 8000, -20000),
    }


def trading_sessions_ending(last_day, count):
    sessions, day = [], last_day
    while len(sessions) < count:
        if day.weekday() < 5:
            sessions.append(day)
        day -= timedelta(days=1)
    sessions.reverse()
    return sessions


def political_theme_histories():
    """2025-04-04 안철수 정치 테마 재현(합성).

    16종목 중 12종목 +5%↑(안랩 +20.54% 포함), +10%↑ 1종목, 평균 +2.42%,
    거래대금은 20일 평균의 5배 이상. 평균 조건 하나만 미달하는 경계 픽스처다.
    """
    stocks = THEME["stocks"][:16]
    changes = [20.54] + [5.5] * 11 + [-10.58] * 4
    assert round(sum(changes) / len(changes), 2) == 2.42
    sessions = trading_sessions_ending(date(2025, 4, 4), 21)
    histories = {}
    for index, stock in enumerate(stocks):
        bars = [{"date": session.isoformat(), "close": 100000.0, "volume": 100000}
                for session in sessions[:20]]
        close = round(100000 * (1 + changes[index] / 100), 2)
        bars.append({"date": "2025-04-04", "close": close, "volume": 500000})
        histories[stock["code"]] = bars
    return histories


POLITICAL_NEWS = [
    {"title": "美 정보기관 해킹 보도에 국내 보안주 관심", "market": "US", "source": "fixture",
     "published_at": "2025-04-03T22:00:00+09:00", "link": "https://example.test/p/1"},
    {"title": "금융권 개인정보 유출 사고 재발…보안 규제 강화 목소리", "market": "KR",
     "source": "fixture", "published_at": "2025-04-04T09:30:00+09:00",
     "link": "https://example.test/p/2"},
    {"title": "사이버 공격 대응 예산 확대 발표", "market": "KR", "source": "fixture",
     "published_at": "2025-04-04T11:00:00+09:00", "link": "https://example.test/p/3"},
    # 정치 테마 기사는 촉매에서 제외된다.
    {"title": "안철수 테마주 급등…대선 구도 변화", "market": "KR", "source": "fixture",
     "published_at": "2025-04-04T10:00:00+09:00", "link": "https://example.test/p/4"},
]


def leader_supply_branch_histories():
    """테마 배수는 2.0배 미만이지만 대장주 배수가 3.0배 이상인 합성 픽스처."""
    stocks = THEME["stocks"][:16]
    sessions = trading_sessions_ending(date(2026, 9, 15), 21)
    changes = [15.0] + [6.0] * 6 + [4.0] * 9
    histories = {}
    for index, stock in enumerate(stocks):
        bars = [{"date": session.isoformat(), "close": 100000.0, "volume": 100000}
                for session in sessions[:20]]
        close = round(100000 * (1 + changes[index] / 100), 2)
        volume = 600000 if index == 0 else 30000
        bars.append({"date": "2026-09-15", "close": close, "volume": volume})
        histories[stock["code"]] = bars
    return histories


class SectorRadarNovember2026Tests(unittest.TestCase):
    def radar_1125(self, *, supply=None, news=None, require_catalyst=True):
        provider = None if supply is None else supply.get
        return evaluate_theme_radar("cyber_security", fixture_histories(),
                                    supply_provider=provider,
                                    news=NEWS_1125 if news is None else news,
                                    now=NOW_1126, require_catalyst=require_catalyst)

    def test_2026_11_25_anlab_security_fixture_triggers_and_builds_card(self):
        radar = self.radar_1125(supply=supply_1125())
        self.assertEqual(radar["status"], "ok")
        self.assertEqual(radar["as_of"], "2026-11-25")
        self.assertEqual(radar["universe_count"], 23)
        self.assertEqual(radar["evaluated_count"], 22)
        self.assertEqual([item["name"] for item in radar["missing"]], ["엔키화이트햇"])
        self.assertEqual(radar["breadth"]["up5_count"], 13)
        self.assertEqual(radar["breadth"]["up10_count"], 7)
        self.assertAlmostEqual(radar["average_change"], 8.28, places=2)
        self.assertAlmostEqual(radar["theme_value_multiple"], 3.82, places=2)
        self.assertAlmostEqual(radar["leader_value_multiple"], 4.32, places=2)
        self.assertEqual([leader["name"] for leader in radar["leaders"]],
                         ["지니언스", "안랩", "라온시큐어"])
        for key in ("breadth", "average", "value_multiple", "gain10", "supply", "catalyst"):
            self.assertIs(radar["conditions"][key], True, key)
        self.assertTrue(radar["triggered"])
        self.assertTrue(radar["supply_available"])
        self.assertFalse(radar["unverified_supply"])
        self.assertTrue(radar["chase_warning"])
        self.assertEqual(radar["score_effect"], 0)

        card = format_sector_radar_card(radar)
        self.assertIn("📡 어제의 쏠림 — 사이버보안 · 2026-11-25(수)", card)
        self.assertIn("브레드스 13/23 +5%↑", card)
        self.assertIn("평균 +8.28%", card)
        self.assertIn("1조 123억 (20일 평균 3.8배)", card)
        self.assertIn("안랩", card)
        self.assertIn("+29.96%", card)
        self.assertIn("상한가", card)
        self.assertIn("기관 +6.95만주·외국인 +3.13만주", card)
        self.assertIn("추격 주의", card)
        self.assertIn("촉매 3건", card)
        self.assertIn('<a href="https://example.test/news/1">', card)
        self.assertIn("https://m.stock.naver.com/domestic/stock/053800/total", card)
        # 시황 기사(특징주)는 촉매로 세지 않는다.
        self.assertNotIn("특징주", card)
        self.assertEqual(radar["catalyst_count"], 3)

    def test_2026_11_18_weak_fixture_is_not_triggered_by_value_multiple(self):
        provider = (supply_1125() | {
            ANLAB: supply_rows("20261118", 22081, -16749, -5452),
            JINIANS: supply_rows("20261118", 5000, 4000, -9000),
            RAON: supply_rows("20261118", 3000, 2000, -5000),
        }).get
        radar = evaluate_theme_radar("cyber_security", fixture_histories(),
                                     supply_provider=provider, news=[], now=NOW_1119)
        self.assertEqual(radar["as_of"], "2026-11-18")
        # 폭(55%)과 평균(+4.97%)은 넓지만 돈(거래대금)이 안 붙었다 → 1.5배.
        self.assertTrue(radar["conditions"]["breadth"])
        self.assertTrue(radar["conditions"]["average"])
        self.assertAlmostEqual(radar["theme_value_multiple"], 1.48, places=2)
        self.assertLess(radar["leader_value_multiple"], 3.0)
        self.assertFalse(radar["conditions"]["value_multiple"])
        self.assertFalse(radar["triggered"])
        self.assertEqual(format_sector_radar_card(radar), "")

    def test_supply_unavailable_is_flagged_unverified_and_condition_is_held(self):
        radar = self.radar_1125(supply=None)
        self.assertEqual(radar["supply"]["status"], "unavailable")
        self.assertFalse(radar["supply_available"])
        self.assertTrue(radar["unverified_supply"])
        self.assertEqual(radar["supply"]["net_sum"], None)
        self.assertIsNone(radar["conditions"]["supply"])
        self.assertTrue(radar["triggered"])
        card = format_sector_radar_card(radar)
        self.assertIn("수급 미확인", card)
        self.assertIn("수급 조건 보류", card)

    def test_partial_supply_is_also_unverified(self):
        partial = {"263860": supply_1125()[JINIANS], "053800": supply_1125()[ANLAB]}
        radar = self.radar_1125(supply=partial)
        self.assertEqual(radar["supply"]["status"], "partial")
        self.assertFalse(radar["supply_available"])
        self.assertTrue(radar["unverified_supply"])
        self.assertIsNone(radar["conditions"]["supply"])
        self.assertTrue(radar["triggered"])

    def test_negative_top3_supply_blocks_trigger(self):
        negative = {
            ANLAB: supply_rows("20261125", -31275, -69524, 100000),
            JINIANS: supply_rows("20261125", -50000, -30000, 80000),
            RAON: supply_rows("20261125", -1000, -1000, 2000),
        }
        radar = self.radar_1125(supply=negative)
        self.assertIs(radar["conditions"]["supply"], False)
        self.assertFalse(radar["triggered"])
        self.assertEqual(format_sector_radar_card(radar), "")

    def test_single_or_zero_catalyst_gate_and_debug_flag(self):
        one_article = NEWS_1125[:1]
        gated = self.radar_1125(supply=supply_1125(), news=one_article)
        self.assertEqual(gated["catalyst_count"], 1)
        self.assertIs(gated["conditions"]["catalyst"], False)
        self.assertFalse(gated["triggered"])
        self.assertEqual(format_sector_radar_card(gated), "")

        debug = self.radar_1125(supply=supply_1125(), news=one_article, require_catalyst=False)
        self.assertIsNone(debug["conditions"]["catalyst"])
        self.assertTrue(debug["triggered"])
        self.assertTrue(debug["catalyst_unconfirmed"])
        self.assertIn("촉매 1건", format_sector_radar_card(debug))

        none_news = self.radar_1125(supply=supply_1125(), news=[], require_catalyst=False)
        self.assertEqual(none_news["catalyst_count"], 0)
        self.assertTrue(none_news["triggered"])
        self.assertIn("촉매 미확인", format_sector_radar_card(none_news))

    def test_insufficient_data_is_not_triggered(self):
        empty = evaluate_theme_radar("cyber_security", {}, news=NEWS_1125, now=NOW_1126)
        self.assertEqual(empty["status"], "insufficient_data")
        self.assertIsNone(empty["as_of"])
        self.assertFalse(empty["triggered"])
        self.assertEqual(format_sector_radar_card(empty), "")

        histories = fixture_histories()
        thin = {code: histories[code] for code in list(histories)[:3]}
        thin_radar = evaluate_theme_radar("cyber_security", thin, now=NOW_1126)
        self.assertEqual(thin_radar["status"], "insufficient_data")
        self.assertFalse(thin_radar["triggered"])

        single_day = {code: bars[-1:] for code, bars in histories.items()}
        single_radar = evaluate_theme_radar("cyber_security", single_day, now=NOW_1126)
        self.assertEqual(single_radar["status"], "insufficient_data")

    def test_future_bars_after_cutoff_are_ignored(self):
        radar = self.radar_1125(supply=supply_1125())
        # 픽스처에는 12-24까지 있지만 11-26 08:00 기준으로는 11-25까지만 본다.
        self.assertEqual(radar["as_of"], "2026-11-25")
        cutoff = evaluate_theme_radar("cyber_security", fixture_histories(),
                                      supply_provider=supply_1125().get, news=NEWS_1125,
                                      now=datetime.fromisoformat("2026-11-26T15:30:00+09:00"))
        self.assertEqual(cutoff["as_of"], "2026-11-26")


class SectorRadarPoliticalThemeTests(unittest.TestCase):
    def test_2025_04_04_ahn_cheolsoo_political_theme_is_excluded_by_average(self):
        histories = political_theme_histories()
        supply = {stock["code"]: supply_rows("20250404", 1000, 2000) for stock in THEME["stocks"]}
        radar = evaluate_theme_radar("cyber_security", histories, supply_provider=supply.get,
                                     news=POLITICAL_NEWS, now=NOW_0405)
        self.assertEqual(radar["as_of"], "2025-04-04")
        self.assertEqual(radar["evaluated_count"], 16)
        self.assertEqual(radar["breadth"]["up5_count"], 12)
        self.assertEqual(radar["breadth"]["up10_count"], 1)
        self.assertAlmostEqual(radar["average_change"], 2.42, places=2)
        # 나머지 조건은 모두 통과하지만 평균 +2.42% < +3.0%로 자동 배제.
        self.assertTrue(radar["conditions"]["breadth"])
        self.assertTrue(radar["conditions"]["value_multiple"])
        self.assertTrue(radar["conditions"]["gain10"])
        self.assertIs(radar["conditions"]["supply"], True)
        self.assertIs(radar["conditions"]["catalyst"], True)
        self.assertIs(radar["conditions"]["average"], False)
        self.assertFalse(radar["triggered"])
        self.assertEqual(format_sector_radar_card(radar), "")


class SectorRadarConditionRuleTests(unittest.TestCase):
    def test_leader_value_multiple_branch_passes_when_theme_multiple_is_low(self):
        histories = leader_supply_branch_histories()
        stocks = THEME["stocks"][:16]
        supply = {stock["code"]: supply_rows("20260915", 1000, 2000) for stock in stocks}
        now = datetime.fromisoformat("2026-09-16T08:00:00+09:00")
        radar = evaluate_theme_radar("cyber_security", histories, supply_provider=supply.get,
                                     news=[], now=now, require_catalyst=False)
        self.assertEqual(radar["as_of"], "2026-09-15")
        self.assertLess(radar["theme_value_multiple"], 2.0)
        self.assertGreaterEqual(radar["leader_value_multiple"], 3.0)
        self.assertTrue(radar["conditions"]["value_multiple"])
        self.assertTrue(radar["conditions"]["breadth"])
        self.assertTrue(radar["conditions"]["average"])
        self.assertTrue(radar["conditions"]["gain10"])
        self.assertTrue(radar["triggered"])

    def test_catalyst_window_boundary_is_36_hours(self):
        def article(title, stamp):
            return {"title": title, "published_at": stamp, "source": "fixture",
                    "link": "https://example.test/" + stamp}

        news = [
            article("해킹 피해 보도 A", "2026-11-24T20:00:00+09:00"),  # 정확히 36시간 전
            article("해킹 피해 보도 B", "2026-11-24T19:59:00+09:00"),  # 36시간 1분 전
            article("해킹 피해 보도 C", "2026-11-26T08:01:00+09:00"),  # 미래
            article("해킹 피해 보도 D", "2026-11-25T23:00:00+09:00"),
        ]
        matched = match_catalyst_news(news, THEME, NOW_1126)
        self.assertEqual([item["title"] for item in matched],
                         ["해킹 피해 보도 D", "해킹 피해 보도 A"])

    def test_catalyst_excludes_market_reaction_political_and_duplicates(self):
        news = [
            {"title": "[특징주] 보안주 급등…해킹 여파", "published_at": "2026-11-25T10:00:00+09:00",
             "source": "fixture", "link": "https://example.test/a"},
            {"title": "안철수, 해킹 대책 공약…대선 쟁점", "published_at": "2026-11-25T10:00:00+09:00",
             "source": "fixture", "link": "https://example.test/b"},
            {"title": "하나저축은행 고객정보 사고 공지", "summary": "개인신용정보 유출 확인",
             "published_at": "2026-11-25T10:00:00+09:00", "source": "fixture",
             "link": "https://example.test/c"},
            {"title": "NSA, PQC 전환 권고", "published_at": "2026-11-25T11:00:00+09:00",
             "source": "fixture", "link": "https://example.test/c"},
            {"title": "해킹 피해 복구 지원", "published_at": "not-a-time",
             "source": "fixture", "link": "https://example.test/d"},
        ]
        matched = match_catalyst_news(news, THEME, NOW_1126)
        # 요약에만 키워드가 있는 기사는 잡고, 같은 링크 중복은 한 번만 센다.
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["link"], "https://example.test/c")
        self.assertEqual(matched[0]["keywords"], ["유출"])

    def test_investment_warning_title_raises_chase_badge(self):
        histories = fixture_histories()
        news = NEWS_1125 + [
            {"title": "안랩, KRX 투자경고종목 지정예고", "market": "KR", "source": "fixture",
             "published_at": "2026-11-25T17:00:00+09:00", "link": "https://example.test/w",
             "summary": ""},
        ]
        radar = evaluate_theme_radar("cyber_security", histories,
                                     supply_provider=supply_1125().get, news=news, now=NOW_1126)
        self.assertTrue(radar["chase_warning"])
        self.assertIn("투자경고 키워드: 안랩, KRX 투자경고종목 지정예고", radar["chase_reasons"])
        self.assertIn("추격 주의", format_sector_radar_card(radar))


class SectorRadarCatalystNoiseFilterTests(unittest.TestCase):
    """섹터 레이더 촉매에 INCIDENT 노이즈 필터(광고·CSR·뉴스레터 곁가지)를 적용한 회귀 테스트."""

    def news_1225(self, *items):
        return [
            {"title": title, "summary": summary, "market": market, "source": source,
             "link": "https://example.test/catalyst-1225/" + str(index),
             "published_at": "2026-12-25T10:00:00+09:00"}
            for index, (title, summary, market, source) in enumerate(items)
        ]

    def test_2026_12_25_real_headlines_keep_canada_exclude_three(self):
        news = self.news_1225(
            (CANADA_CYBER_WARNING_TITLE, "", "US", "YahooFinance"),
            (SPYHUNTER_AD_TITLE, "", "US", "YahooFinance"),
            (AI_JOBS_TITLE, AI_JOBS_NEWSLETTER_SUMMARY, "US", "WallStreetJournal"),
            (TOSS_CSR_TITLE, "", "KR", "연합뉴스"),
        )
        matched = match_catalyst_news(news, THEME, NOW_1226)
        self.assertEqual([item["title"] for item in matched], [CANADA_CYBER_WARNING_TITLE])
        self.assertEqual(matched[0]["keywords"], ["cyber attack"])

        # 레이더 판정에서도 촉매는 1건뿐이라 2건 문턱에 못 미쳐 발화하지 않는다.
        radar = evaluate_theme_radar("cyber_security", fixture_histories(),
                                     supply_provider=supply_1125().get, news=news, now=NOW_1226)
        self.assertEqual(radar["catalyst_count"], 1)
        self.assertEqual([item["title"] for item in radar["catalysts"]],
                         [CANADA_CYBER_WARNING_TITLE])
        self.assertIs(radar["conditions"]["catalyst"], False)
        self.assertFalse(radar["triggered"])

    def test_security_product_ads_and_csr_notices_are_not_catalysts(self):
        news = self.news_1225(
            (SPYHUNTER_AD_TITLE, "", "US", "YahooFinance"),
            ("Protect Your Business From Ransomware — Free Trial of Acme Anti-Malware", "", "US", "ad"),
            ("Best Antivirus Software for Small Business in 2027", "", "US", "ad"),
            (TOSS_CSR_TITLE, "", "KR", "연합뉴스"),
            ("○○은행 보안팀, 해킹방어 대회 상금 1억원 기부", "", "KR", "fixture"),
            ("A사, 사이버보안 공모전 대상 수상", "", "KR", "fixture"),
            ("금융보안원, 해킹 대응 모의훈련 실시", "", "KR", "fixture"),
        )
        self.assertEqual(match_catalyst_news(news, THEME, NOW_1226), [])

    def test_real_attack_reports_and_harm_titles_stay_catalysts(self):
        news = self.news_1225(
            ("Hackers use fake antivirus pop-ups to spread malware, Microsoft warns", "", "US", "Microsoft"),
            ("Hospital hit by ransomware attack; patient records leaked", "", "US", "fixture"),
            ("해킹으로 고객정보 유출된 ○○은행, 피해 고객에 기부금 전달", "", "KR", "fixture"),
        )
        matched = match_catalyst_news(news, THEME, NOW_1226)
        self.assertEqual(len(matched), 3)

    def test_newsletter_plus_addendum_is_not_catalyst_evidence(self):
        news = self.news_1225(
            (AI_JOBS_TITLE, AI_JOBS_NEWSLETTER_SUMMARY, "US", "WallStreetJournal"),
        )
        self.assertEqual(match_catalyst_news(news, THEME, NOW_1226), [])

        # 'Plus,' 문장을 빼고 남은 요약 본문이 사건을 보고하면 촉매로 인정한다.
        news = self.news_1225(
            ("하나저축은행 공지문", "고객 개인정보 유출이 확인됐다. Plus, other banks reported no issue.",
             "KR", "fixture"),
            ("하나저축은행 고객정보 사고 공지", "개인신용정보 유출 확인", "KR", "fixture"),
        )
        self.assertEqual(len(match_catalyst_news(news, THEME, NOW_1226)), 2)

    def test_existing_2026_11_25_catalysts_are_kept(self):
        matched = match_catalyst_news(NEWS_1125, THEME, NOW_1126)
        self.assertEqual([item["title"] for item in matched], [
            NEWS_1125[2]["title"], NEWS_1125[1]["title"], NEWS_1125[0]["title"]])


class SectorRadarSupplyParsingTests(unittest.TestCase):
    def test_parse_supply_rows_handles_naver_string_formats(self):
        payload = [
            {"bizdate": "20261125", "foreignerPureBuyQuant": "+31,275",
             "organPureBuyQuant": "+69,524", "individualPureBuyQuant": "-88,596",
             "foreignerHoldRatio": "28.16%"},
            {"bizdate": "20261124", "foreignerPureBuyQuant": "+38,349",
             "organPureBuyQuant": "+2,163", "individualPureBuyQuant": "-41,656",
             "foreignerHoldRatio": "27.84%"},
            {"bizdate": "bad", "foreignerPureBuyQuant": "+1", "organPureBuyQuant": "+1"},
            {"bizdate": "20261123", "foreignerPureBuyQuant": "-", "organPureBuyQuant": "+1"},
        ]
        rows = parse_supply_rows(payload)
        self.assertEqual([row["date"] for row in rows], ["20261124", "20261125"])
        self.assertEqual(rows[1]["foreign_net"], 31275)
        self.assertEqual(rows[1]["institution_net"], 69524)
        self.assertEqual(rows[1]["individual_net"], -88596)
        self.assertAlmostEqual(rows[1]["foreign_hold_ratio"], 28.16)
        self.assertEqual(parse_supply_rows({"not": "a list"}), [])

    def test_fetch_supply_trend_network_failure_returns_empty(self):
        with patch("sector_radar_engine.requests.get", side_effect=requests.ConnectionError("down")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fetch_supply_trend("053800"), [])
        with patch("sector_radar_engine.requests.get") as get:
            self.assertEqual(fetch_supply_trend("bad-code"), [])
            get.assert_not_called()

    def test_fetch_supply_trend_reads_naver_payload(self):
        response = Mock()
        response.raise_for_status = Mock()
        response.json = Mock(return_value=[
            {"bizdate": "20261125", "foreignerPureBuyQuant": "+31,275",
             "organPureBuyQuant": "+69,524", "individualPureBuyQuant": "-88,596",
             "foreignerHoldRatio": "28.16%"}])
        with patch("sector_radar_engine.requests.get", return_value=response), \
                contextlib.redirect_stdout(io.StringIO()):
            rows = fetch_supply_trend("053800")
        self.assertEqual(rows[0]["date"], "20261125")
        self.assertEqual(rows[0]["foreign_net"], 31275)


class SectorRadarBuildTests(unittest.TestCase):
    def test_build_isolates_history_and_supply_failures(self):
        def failing_history(code):
            raise RuntimeError("yahoo down")

        with contextlib.redirect_stdout(io.StringIO()):
            radars = build_sector_radar(now=NOW_1126, news=NEWS_1125,
                                        history_fetcher=failing_history,
                                        supply_fetcher=lambda code: [],
                                        theme_keys=["cyber_security"])
        self.assertEqual(len(radars), 1)
        self.assertEqual(radars[0]["status"], "insufficient_data")
        self.assertFalse(radars[0]["triggered"])

        histories = fixture_histories()

        def failing_supply(code):
            raise RuntimeError("naver down")

        with contextlib.redirect_stdout(io.StringIO()):
            radars = build_sector_radar(now=NOW_1126, news=NEWS_1125,
                                        history_fetcher=lambda code: histories.get(code, []),
                                        supply_fetcher=failing_supply)
        self.assertTrue(radars[0]["triggered"])
        self.assertTrue(radars[0]["unverified_supply"])
        summary = build_sector_radar_summary(radars)
        self.assertEqual(summary["triggered_themes"], ["사이버보안"])
        self.assertEqual(len(summary["cards"]), 1)
        self.assertIn("어제의 쏠림", summary["cards"][0])

    def test_build_ignores_supply_failure_only_for_top3_codes(self):
        histories = fixture_histories()
        calls = []

        def supply(code):
            calls.append(code)
            return supply_1125().get(code, [])

        with contextlib.redirect_stdout(io.StringIO()):
            radars = build_sector_radar(now=NOW_1126, news=NEWS_1125,
                                        history_fetcher=lambda code: histories.get(code, []),
                                        supply_fetcher=supply)
        self.assertEqual(sorted(calls), sorted([JINIANS, ANLAB, RAON]))
        self.assertTrue(radars[0]["supply_available"])

    def test_summary_omits_cards_when_not_triggered(self):
        histories = fixture_histories()
        with contextlib.redirect_stdout(io.StringIO()):
            radars = build_sector_radar(now=NOW_1119, news=[],
                                        history_fetcher=lambda code: histories.get(code, []),
                                        supply_fetcher=lambda code: [])
        self.assertFalse(radars[0]["triggered"])
        summary = build_sector_radar_summary(radars)
        self.assertEqual(summary["cards"], [])
        self.assertEqual(summary["triggered_themes"], [])

    def test_enabled_flag_defaults_on_and_accepts_off_values(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ORION_SECTOR_RADAR_ENABLED", None)
            self.assertTrue(sector_radar_enabled())
        for value in ("0", "false", "FALSE", "off", "no"):
            self.assertFalse(sector_radar_enabled(value), value)
        for value in ("1", "true", "on", "", "yes"):
            self.assertTrue(sector_radar_enabled(value), value)


class SectorRadarTelegramTests(unittest.TestCase):
    def render(self, project_status):
        messages = []
        with patch("telegram_bot.send_message", side_effect=messages.append), \
                patch("telegram_bot.time.sleep"):
            from telegram_bot import send_telegram
            send_telegram([], project_status)
        return "".join(messages)

    def card(self):
        radar = evaluate_theme_radar("cyber_security", fixture_histories(),
                                     supply_provider=supply_1125().get, news=NEWS_1125,
                                     now=NOW_1126)
        return format_sector_radar_card(radar)

    def test_triggered_card_is_appended_to_briefing(self):
        card = self.card()
        text = self.render({"saved_days": 1, "saved_themes": 0,
                            "sector_radar": {"cards": [card], "triggered_themes": ["사이버보안"]}})
        self.assertIn("📡 어제의 쏠림 — 사이버보안", text)
        self.assertIn("기관 +6.95만주·외국인 +3.13만주", text)

    def test_briefing_has_no_radar_section_when_empty_or_missing(self):
        for status in ({"saved_days": 1, "saved_themes": 0},
                       {"saved_days": 1, "saved_themes": 0, "sector_radar": None},
                       {"saved_days": 1, "saved_themes": 0,
                        "sector_radar": {"cards": [], "triggered_themes": []}}):
            with self.subTest(status=status):
                self.assertNotIn("어제의 쏠림", self.render(status))


class SectorRadarMainIntegrationTests(unittest.TestCase):
    """main.run()은 레이더 결과를 상태에만 담고 추천·점수·원장은 건드리지 않는다."""

    def run_main(self, *, radar_result=None, radar_error=None, notify=True):
        previous = os.getcwd()
        modules = ("main", "finance_engine", "quality_engine")
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                Path("corp_code.csv").write_text("stock_code,corp_code\n005930,00126380\n")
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
                    send_telegram=sender,
                    get_project_status=Mock(return_value={"saved_days": 0, "saved_themes": 0}),
                )
                if radar_error is not None:
                    calls["build_sector_radar"] = Mock(side_effect=radar_error)
                else:
                    calls["build_sector_radar"] = Mock(return_value=radar_result or [])
                with patch.multiple(main, **calls), \
                        patch.dict(os.environ, {"ORION_DART_DISCLOSURES": "0"}), \
                        contextlib.redirect_stdout(io.StringIO()):
                    results, status = main.run(track_history=False, notify=notify)
                return results, status, sender
            finally:
                os.chdir(previous)
                for name in modules:
                    sys.modules.pop(name, None)

    def test_radar_exception_does_not_break_run(self):
        results, status, sender = self.run_main(radar_error=RuntimeError("radar boom"))
        self.assertEqual(results, [])
        self.assertIsNone(status["sector_radar"])
        self.assertEqual(status["analysis_status"]["selected_count"], 0)
        sender.assert_called_once()

    def test_triggered_radar_is_attached_without_touching_recommendations(self):
        radar = evaluate_theme_radar("cyber_security", fixture_histories(),
                                     supply_provider=supply_1125().get, news=NEWS_1125,
                                     now=NOW_1126)
        results, status, sender = self.run_main(radar_result=[radar])
        self.assertEqual(results, [])
        self.assertEqual(status["analysis_status"]["selected_count"], 0)
        self.assertEqual(status["sector_radar"]["triggered_themes"], ["사이버보안"])
        self.assertEqual(len(status["sector_radar"]["cards"]), 1)
        sent_status = sender.call_args.args[1]
        self.assertEqual(sent_status["sector_radar"]["cards"], status["sector_radar"]["cards"])

    def test_disabled_flag_skips_radar(self):
        previous = os.environ.get("ORION_SECTOR_RADAR_ENABLED")
        os.environ["ORION_SECTOR_RADAR_ENABLED"] = "0"
        try:
            results, status, sender = self.run_main(radar_result=None)
        finally:
            if previous is None:
                os.environ.pop("ORION_SECTOR_RADAR_ENABLED", None)
            else:
                os.environ["ORION_SECTOR_RADAR_ENABLED"] = previous
        self.assertEqual(results, [])
        self.assertIsNone(status["sector_radar"])
        sender.assert_called_once()


if __name__ == "__main__":
    unittest.main()
