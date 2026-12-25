"""INCIDENT(사이버 침해사고·정보 유출·보안 규제) 사건 유형·사이버보안 테마 회귀 테스트.

- 2026-11-25 실제 기사 제목(미 CIA·ODNI 해킹, 하나저축은행 552명 유출,
  금융위 전자금융감독규정 개정 예고) → INCIDENT·60점(< 추천 문턱 70)
- [특징주]·주가 급등·보안주 강세·안철수 정치 테마 → NO_EVENT(0점)
- 교차보도 가산으로도 INCIDENT 60점 상한 고정 → important_events/테마 라우트 제외
- 사이버보안 테마 사전(THEME_ARTICLE_KEYWORDS·INDUSTRY_MAP·THEME_VERIFY_WORDS)과
  sector_radar_engine 촉매 키워드 공용 상수 연동
- breaking_news: INCIDENT는 레이더 관측용이며 5분 속보로 단독 발송하지 않음
- main.run: INCIDENT 기사만으로는 추천·이력 저장이 일어나지 않음
"""
import contextlib
import importlib
import io
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import breaking_news
from breaking_news import ALERT_TYPES, RADAR_OBSERVED_TYPES, TYPES, qualified, scan
from company_verify_engine import THEME_VERIFY_WORDS, verify_company_theme
from event_engine import (
    INCIDENT_SCORE_CAP,
    build_events,
    calc_event_score,
    merge_same_events,
)
from event_understanding_engine import detect_cyber_incident, understand_event
from industry_map import INDUSTRY_MAP
from sector_radar_engine import THEME_UNIVERSES, match_catalyst_news
from stock_engine import build_analysis_routes
from theme_engine import (
    CYBER_SECURITY_CATALYST_KEYWORDS,
    CYBER_SECURITY_EXCLUDE_TITLE_TERMS,
    CYBER_SECURITY_THEME_KEYWORDS,
    THEME_ARTICLE_KEYWORDS,
    article_matches_theme,
    build_event_analysis_themes,
)

NOW_KST = datetime.fromisoformat("2026-11-25T15:00:00+09:00")
NOW_UTC = datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc)

# 2026-11-25 전후 실제 보도 제목(work/orion-ahnlab-analysis.md §5-2).
INCIDENT_TITLES = [
    "美 CIA·ODNI 공개출처 시스템 해킹…비밀 정보 일부 노출",
    "NYT \"미 CIA·ODNI 공개출처(OSINT) 시스템 해킹\"…비밀 정보 일부 노출",
    "하나저축은행, 불법 침입으로 고객 552명 개인신용정보 유출",
    "금융위, 전자금융감독규정 개정 예고…보안 취약점 평가 연 2회로",
    "금융권 해킹 사고 잇따르자… 금융위, 전자금융감독규정 개정 예고",
    "NSA, PQC 전환 권고…양자내성암호 전환 본격화",
]

EXCLUDED_TITLES = [
    "[특징주] 안랩 '상한가'… 美 CIA·국가정보국 해킹에 매수세",
    "[특징주] 보안주, 국내외 잇단 해킹 피해에 급등(종합)",
    "[ET특징주] 멈추지 않는 해킹 사고… 안랩, 주가 28% 급등",
    "[ET특징주] 안랩, 해킹 사고에 따른 보안 수요 확대 기대감에 상승세",
    "美 정보기관 해킹 소식에 국내 보안주 동반 강세",
    "안철수, 해킹 대책 공약…대선 쟁점",
    "안철수 테마주 급등…대선 구도 변화",
    "[단독] 안랩, 더존비즈온과 보안 사업 업무협약(MOU)",
]


# 2026-12-25 Morning Stock Bot run 51712567262 실전 오탑 표본.
# WSJ 뉴스레터 요약의 'Plus, ...' 곁가지 문구가 cyberattack 단어를 포함해 INCIDENT로 잡혔었다.
AI_JOBS_TITLE = "AI Is Killing Jobs, Just Not in the Way We Expected"
AI_JOBS_NEWSLETTER_SUMMARY = (
    "Plus, bosses are freaking out about cyberattacks, and a CEO's untimely death "
    "underscores the importance of succession planning"
)
AD_TITLE = (
    "Don't Let One File Shut Down Your Business: Ransomware Protection Starts Now "
    "With SpyHunter Anti-Malware"
)
CSR_TITLE = "토스증권 보안팀, 해킹방어 대회 상금 600만원 기부"
REAL_WARNING_TITLE = "Demand for cash jumps in Canada after cyber-attack warning"


def article(title, *, summary="", market="KR", source="연합뉴스", link=None,
            published_at=None):
    return {
        "title": title,
        "summary": summary,
        "market": market,
        "source": source,
        "link": link or "https://example.test/incident/" + str(abs(hash(title))),
        "published_at": published_at or (NOW_UTC - timedelta(minutes=5)).isoformat(),
    }


class IncidentUnderstandingTests(unittest.TestCase):
    def test_2026_11_25_real_incident_titles_become_incident_60(self):
        for title in INCIDENT_TITLES:
            with self.subTest(title=title):
                item = article(title)
                result = understand_event(item)
                self.assertTrue(result["is_real_event"])
                self.assertEqual(result["event_type"], "INCIDENT")
                score, reasons = calc_event_score(item)
                self.assertEqual(score, 60)
                self.assertEqual(score, INCIDENT_SCORE_CAP)
                self.assertLess(score, 70)
                self.assertTrue(any("사건유형:INCIDENT" in reason for reason in reasons))

    def test_english_incident_headline_is_incident_60(self):
        item = article("CIA, ODNI systems hacked in major cyberattack: NYT",
                       market="US", source="NYT")
        result = understand_event(item)
        self.assertTrue(result["is_real_event"])
        self.assertEqual(result["event_type"], "INCIDENT")
        self.assertEqual(calc_event_score(item)[0], 60)

    def test_summary_only_leak_notice_is_incident(self):
        item = article("하나저축은행 고객정보 사고 공지",
                       summary="개인신용정보 유출 확인")
        self.assertTrue(detect_cyber_incident(item["title"], item["summary"]))
        self.assertEqual(calc_event_score(item)[0], 60)

    def test_market_reaction_political_and_mou_titles_stay_no_event(self):
        for title in EXCLUDED_TITLES:
            with self.subTest(title=title):
                item = article(title)
                result = understand_event(item)
                self.assertFalse(result["is_real_event"], title)
                self.assertEqual(result["event_type"], "NO_EVENT", title)
                self.assertEqual(calc_event_score(item)[0], 0, title)

    def test_existing_direct_event_keeps_priority_over_incident(self):
        # 안랩 3분기 실적(10-28)은 기존처럼 EARNINGS 70점이어야 한다.
        item = article("안랩, 3분기 영업이익 109억원… 전년 대비 38.7% 증가")
        result = understand_event(item)
        self.assertTrue(result["is_real_event"])
        self.assertEqual(result["event_type"], "EARNINGS")
        self.assertEqual(calc_event_score(item)[0], 70)

    def test_build_events_marks_incident_below_recommendation_threshold(self):
        events = build_events([article(INCIDENT_TITLES[0], market="US")])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "INCIDENT")
        self.assertEqual(events[0]["event_score"], 60)
        self.assertEqual(events[0]["event_grade"], "B")
        self.assertLess(events[0]["event_score"], 70)

    def test_corroboration_bonus_cannot_lift_incident_over_60(self):
        item = article(INCIDENT_TITLES[1], market="US")
        with patch("event_engine.corroboration_bonus", return_value=10):
            events = merge_same_events([dict(item)])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "INCIDENT")
        self.assertEqual(events[0]["event_score"], 60)
        self.assertLess(events[0]["event_score"], 70)

    def test_incident_alone_never_enters_important_events_or_theme_routes(self):
        news = [article(title) for title in INCIDENT_TITLES]
        events = build_events([dict(item) for item in news])
        self.assertTrue(events)
        self.assertTrue(all(event["event_type"] == "INCIDENT" for event in events))
        important_events = [event for event in events if event.get("event_score", 0) >= 70]
        self.assertEqual(important_events, [])
        self.assertEqual(build_event_analysis_themes(events), [])
        self.assertEqual(build_analysis_routes(events, [], [], news, 3), [])


class IncidentNoiseFilterTests(unittest.TestCase):
    """2026-12-25 실전 오탑 표본: 진짜 사건 1건은 남기고 노이즈 3건을 제외한다."""

    def test_2026_12_25_real_headlines_keep_one_exclude_three(self):
        real = article(REAL_WARNING_TITLE, market="US", source="YahooFinance")
        result = understand_event(real)
        self.assertTrue(result["is_real_event"], REAL_WARNING_TITLE)
        self.assertEqual(result["event_type"], "INCIDENT")
        self.assertEqual(calc_event_score(real)[0], 60)

        noise = [
            article(AI_JOBS_TITLE, summary=AI_JOBS_NEWSLETTER_SUMMARY,
                    market="US", source="WallStreetJournal"),
            article(AD_TITLE, market="US", source="YahooFinance"),
            article(CSR_TITLE),
        ]
        for item in noise:
            with self.subTest(title=item["title"]):
                self.assertFalse(detect_cyber_incident(item["title"], item["summary"]),
                                 item["title"])
                result = understand_event(item)
                self.assertFalse(result["is_real_event"], item["title"])
                self.assertEqual(result["event_type"], "NO_EVENT", item["title"])
                self.assertEqual(calc_event_score(item)[0], 0, item["title"])

    def test_newsletter_plus_addendum_in_summary_is_not_incident_evidence(self):
        # 제목은 AI·고용 칼럼이고, 사이버공격은 요약의 곁가지 문장에만 나온다.
        self.assertFalse(detect_cyber_incident(AI_JOBS_TITLE, AI_JOBS_NEWSLETTER_SUMMARY))
        # 곁가지 문장이 'Plus,'로 시작하지 않아도 제목 주제와 무관한 요약 언급은 사건이 아니다.
        self.assertFalse(detect_cyber_incident(
            "Fed holds rates steady as inflation cools",
            "Bosses are freaking out about cyberattacks, a separate survey shows."))
        # 반대로 제목이 사건 주제이고 요약 본문이 유출을 확인하면 여전히 INCIDENT다.
        self.assertTrue(detect_cyber_incident(
            "하나저축은행 고객정보 사고 공지", "개인신용정보 유출 확인"))
        # 'Plus,' 문장을 빼고 남은 요약 문장이 사건을 보고하면 인정한다.
        self.assertTrue(detect_cyber_incident(
            "하나저축은행 공지문",
            "고객 개인정보 유출이 확인됐다. Plus, other banks reported no issue."))

    def test_security_product_ads_excluded_but_attack_reports_kept(self):
        for title in (
            AD_TITLE,
            "Protect Your Business From Ransomware — Free Trial of Acme Anti-Malware",
            "Why Your Company Needs Endpoint Protection Now",
            "Best Antivirus Software for Small Business in 2027",
            "Get Protected: Norton AntiVirus Keeps Your Data Safe",
        ):
            with self.subTest(title=title):
                self.assertFalse(detect_cyber_incident(title), title)
                self.assertEqual(understand_event(article(title))["event_type"],
                                 "NO_EVENT", title)
        # 제품 이름이 보도에 나오더라도 실제 공격·유출·취약점 기사는 남긴다.
        for title in (
            "Hackers use fake antivirus pop-ups to spread malware, Microsoft warns",
            "Hospital hit by ransomware attack; patient records leaked",
            "Cisco patches zero-day vulnerability exploited in attacks",
        ):
            with self.subTest(title=title):
                self.assertTrue(detect_cyber_incident(title), title)
                self.assertEqual(understand_event(article(title))["event_type"],
                                 "INCIDENT", title)

    def test_csr_donation_and_hacking_contest_titles_excluded(self):
        for title in (
            CSR_TITLE,
            "○○은행 보안팀, 해킹방어 대회 상금 1억원 기부",
            "A사, 사이버보안 공모전 대상 수상",
            "금융보안원, 해킹 대응 모의훈련 실시",
            "Toss Securities security team donates hacking contest prize to charity",
            "Cybersecurity firm sponsors national hacking competition",
        ):
            with self.subTest(title=title):
                self.assertFalse(detect_cyber_incident(title), title)
                self.assertEqual(understand_event(article(title))["event_type"],
                                 "NO_EVENT", title)
        # 실제 피해가 제목에 함께 적힌 기사는 기부·상금 표현이 있어도 사건으로 본다.
        for title in (
            "해킹으로 고객정보 유출된 ○○은행, 피해 고객에 기부금 전달",
            "○○은행, 해킹 공격 피해… 보안팀 대회 상금도 기부",
        ):
            with self.subTest(title=title):
                self.assertTrue(detect_cyber_incident(title), title)
                self.assertEqual(understand_event(article(title))["event_type"],
                                 "INCIDENT", title)


class CyberSecurityThemeDictionaryTests(unittest.TestCase):
    def test_theme_article_keywords_and_matching(self):
        self.assertIn("사이버보안", THEME_ARTICLE_KEYWORDS)
        self.assertEqual(THEME_ARTICLE_KEYWORDS["사이버보안"],
                         list(CYBER_SECURITY_THEME_KEYWORDS))
        for title in INCIDENT_TITLES:
            with self.subTest(title=title):
                self.assertTrue(article_matches_theme("사이버보안", {"title": title}))
        self.assertTrue(article_matches_theme(
            "사이버보안", {"title": "美 정보기관 해킹에 보안주 강세"}))
        self.assertFalse(article_matches_theme(
            "사이버보안", {"title": "삼성전자, 4분기 실적 컨센서스 상회"}))

    def test_industry_map_and_verify_words_include_cyber_security(self):
        self.assertEqual(INDUSTRY_MAP["사이버보안"], ["보안", "인증", "암호", "관제"])
        self.assertIn("사이버보안", THEME_VERIFY_WORDS)
        self.assertTrue(set(INDUSTRY_MAP["사이버보안"]).issubset(
            set(THEME_VERIFY_WORDS["사이버보안"])))
        stock = {"name": "안랩", "code": "053800", "sector": "소프트웨어 개발 및 공급업"}
        with patch("company_verify_engine.search_company_text",
                   return_value="정보보호 보안솔루션 관제 인증 암호 방화벽"):
            result = verify_company_theme(stock, "사이버보안")
        self.assertTrue(result["pass"])
        self.assertGreaterEqual(len(result["matched"]), 3)

    def test_sector_radar_reuses_shared_catalyst_keywords(self):
        theme = THEME_UNIVERSES["cyber_security"]
        self.assertIs(theme["catalyst_keywords"], CYBER_SECURITY_CATALYST_KEYWORDS)
        self.assertIs(theme["catalyst_exclude_title_terms"],
                      CYBER_SECURITY_EXCLUDE_TITLE_TERMS)
        # 레이더 촉매 제외 목록과 INCIDENT 제외 목록은 같은 정치·시황 단어를 쓴다.
        for word in ("특징주", "급등", "강세", "안철수", "대선", "탄핵"):
            self.assertIn(word, CYBER_SECURITY_EXCLUDE_TITLE_TERMS)

    def test_incident_titles_are_counted_as_radar_catalysts(self):
        news = []
        for index, title in enumerate(INCIDENT_TITLES[:3]):
            news.append({
                "title": title, "summary": "", "market": "KR", "source": "fixture",
                "link": "https://example.test/catalyst/" + str(index),
                "published_at": "2026-11-25T10:00:00+09:00",
            })
        news.append({
            "title": EXCLUDED_TITLES[0], "summary": "", "market": "KR",
            "source": "fixture", "link": "https://example.test/catalyst/x",
            "published_at": "2026-11-25T13:40:00+09:00",
        })
        matched = match_catalyst_news(news, THEME_UNIVERSES["cyber_security"], NOW_KST)
        titles = [item["title"] for item in matched]
        self.assertEqual(len(titles), 3)
        self.assertNotIn(EXCLUDED_TITLES[0], titles)


class BreakingNewsIncidentSeparationTests(unittest.TestCase):
    def test_incident_is_radar_observed_type_not_alert_type(self):
        self.assertIn("INCIDENT", TYPES)
        self.assertIn("INCIDENT", RADAR_OBSERVED_TYPES)
        self.assertNotIn("INCIDENT", ALERT_TYPES)
        # 기존 7개 직접 사건 알림 유형은 그대로다.
        self.assertEqual(ALERT_TYPES,
                         {'CAPEX', 'CONTRACT', 'M&A', 'EARNINGS',
                          'PRODUCTION', 'POLICY', 'FOMC'})

    def test_incident_event_never_qualifies_even_with_high_score(self):
        def event(score):
            return {
                "event_type": "INCIDENT", "event_score": score,
                "event_title": "美 CIA·ODNI 시스템 해킹 보도",
                "evidence_strength": "STRONG",
                "articles": [article(INCIDENT_TITLES[0], market="US")],
            }

        self.assertFalse(qualified(event(60)))
        # 점수·제목 조건을 강제로 만족시켜도 유형 분리만으로 차단된다.
        with patch("breaking_news.headline_action", return_value=True), \
                patch("breaking_news.domestic_evidence", return_value="KOREAN_TEXT"):
            self.assertFalse(qualified(event(80)))

    def test_scan_observes_incident_without_queueing_alert(self):
        state = {"version": 1, "records": [], "activation": {"phase": "ready"}}
        news = [article(title) for title in INCIDENT_TITLES[:3]]
        events = build_events([dict(item) for item in news])
        self.assertTrue(events and all(e["event_type"] == "INCIDENT" for e in events))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            added, baseline = scan(state, news, NOW_UTC)
        self.assertEqual((added, baseline), (0, 0))
        self.assertEqual(state["records"], [])
        self.assertIn("BREAKING RADAR-ONLY OBSERVE", output.getvalue())


class MainRunIncidentSeparationTests(unittest.TestCase):
    """main.run(): INCIDENT 기사만 들어오면 사건은 만들어지지만 추천·이력 저장은 없다."""

    def run_main(self, news):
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
                mocks = dict(
                    load_korean_stocks=Mock(return_value=[]),
                    last_load_status=Mock(return_value={"degraded": None}),
                    get_us_news=Mock(return_value=[]),
                    get_korea_news=Mock(return_value=[]),
                    update_backtest_prices=Mock(),
                    save_recommendations=Mock(),
                    save_today_result=Mock(),
                    save_prediction=Mock(),
                    track_rejections=Mock(),
                    send_telegram=Mock(),
                    build_sector_radar=Mock(return_value=[]),
                    get_project_status=Mock(return_value={
                        "saved_days": 0, "saved_themes": 0}),
                )
                with patch.multiple(main, **mocks), \
                        contextlib.redirect_stdout(io.StringIO()) as output:
                    results, status = main.run(news_override=news, notify=False,
                                               track_history=True)
                return results, status, mocks, output.getvalue()
            finally:
                os.chdir(previous)
                for name in modules:
                    sys.modules.pop(name, None)

    def test_incident_only_news_does_not_recommend_or_save_history(self):
        news = [article(title) for title in INCIDENT_TITLES[:3]]
        results, status, mocks, output = self.run_main(news)
        self.assertEqual(results, [])
        analysis = status["analysis_status"]
        self.assertEqual(analysis["strong_event_count"], 0)
        self.assertEqual(analysis["analyzed_count"], 0)
        self.assertEqual(analysis["selected_count"], 0)
        self.assertEqual(mocks["save_today_result"].call_args.args[0], [])
        self.assertEqual(mocks["save_recommendations"].call_args.args[0], [])
        mocks["save_prediction"].assert_not_called()
        # 사건 판정 단계에서는 INCIDENT로 관측됐는지 로그로 확인한다.
        self.assertIn("INCIDENT", output)


if __name__ == "__main__":
    unittest.main()
