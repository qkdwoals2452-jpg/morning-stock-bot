"""ORION 2단계: event_engine 오탐 3종 제거 + 국내 상장사 영문 별칭 매핑 회귀.

2026-12-29 실전 A등급 출력에서 나온 실제 헤드라인을 고정한다.
1) 경고·인터뷰·전망 인용의 CAPEX 오인
2) 임원 근로계약 수정의 CONTRACT 오인
3) 국내 상장사와 무관한 해외 내수 M&A
4) SK Hynix 등 영문 별칭 → KRX 종목코드 DIRECT_EVENT 매핑
"""
import json
import unittest
from pathlib import Path

from company_identity_engine import (EN_COMPANY_ALIASES, has_company_mention,
                                     mentions_korean_company_english)
from event_engine import build_events, calc_event_score
from event_understanding_engine import understand_event
from impact_engine import assess_company_event_relation
from stock_engine import build_analysis_routes, find_direct_mentions

KRX_PATH = Path(__file__).with_name('data') / 'krx_stocks.json'


def article(title, summary='', market='US', source='fixture'):
    return {'title': title, 'summary': summary, 'market': market,
            'source': source, 'link': 'https://example.com/' + str(abs(hash(title)))}


def load_stocks():
    return json.loads(KRX_PATH.read_text())['stocks']


class CapexCommentaryTests(unittest.TestCase):
    def test_interview_bubble_warning_is_not_capex(self):
        title = '마이클 버리 "AI 거품 이미 터졌다…내년 설비투자 정점 찍을 수도"'
        a = article(title, market='KR')
        self.assertEqual(understand_event(a)['event_type'], 'NO_EVENT')
        self.assertEqual(calc_event_score(a)[0], 0)
        self.assertEqual(build_events([dict(a)]), [])

    def test_other_forecast_or_warning_capex_titles_are_excluded(self):
        for title in [
            '마이클 버리 "AI 설비투자 정점 경고"',
            '월가 "내년 설비투자 거품 꺼질 수도"',
            '젠슨 황 "AI 설비투자 계속 늘어날 것" 전망',
            'Company warns capital spending bubble could peak next year',
        ]:
            with self.subTest(title=title):
                a = article(title)
                self.assertNotEqual(understand_event(a)['event_type'], 'CAPEX')
                self.assertLess(calc_event_score(a)[0], 70)

    def test_actual_capex_announcements_remain(self):
        for title, expected in [
            ("[단독] 기아, 공장 건설로 '브라질 稅분쟁' 돌파…", 80),
            ('삼성전자, 평택 P4 설비투자 3조 확정', 80),
            ('엔비디아, 데이터센터에 50억달러 투자 결정', 80),
        ]:
            with self.subTest(title=title):
                a = article(title, market='KR')
                result = understand_event(a)
                self.assertTrue(result['is_real_event'])
                self.assertEqual(result['event_type'], 'CAPEX')
                self.assertEqual(calc_event_score(a)[0], expected)


class EmploymentAgreementTests(unittest.TestCase):
    ADTRAN = ('ADTRAN Holdings, Inc. Enters into Amendment to Employment Agreement '
              'with Chief Technology Officer Christoph Glingener - Nasdaq')

    def test_executive_employment_agreement_is_not_contract(self):
        summaries = [
            '',
            'ADTRAN Holdings, Inc. (NASDAQ: ADTN) entered into an amendment to the '
            'employment agreement with its Chief Technology Officer.',
        ]
        for summary in summaries:
            with self.subTest(summary=summary):
                a = article(self.ADTRAN, summary)
                self.assertEqual(understand_event(a)['event_type'], 'NO_EVENT')
                self.assertEqual(calc_event_score(a)[0], 0)
                self.assertEqual(build_events([dict(a)]), [])

    def test_other_executive_pay_agreements_are_excluded(self):
        for title in [
            'Acme Corp Enters into Employment Agreement with New CFO',
            'Company Amends CEO Compensation Agreement',
            'A사, CTO 근로계약 체결',
        ]:
            with self.subTest(title=title):
                self.assertNotEqual(understand_event(article(title))['event_type'], 'CONTRACT')
                self.assertLess(calc_event_score(article(title))[0], 70)

    def test_real_orders_and_defense_agreements_remain(self):
        for title, expected_type, expected_score in [
            ('삼성물산, 1.9조원 규모 싱가포르 복합화력발전소 공사 수주', 'CONTRACT', 80),
            ('삼성전기, 8793억원 MLCC 공급계약 체결', 'CONTRACT', 80),
            ('한화시스템, 233억원 자율전투체계 협약', 'DEFENSE_ORDER', 60),
        ]:
            with self.subTest(title=title):
                a = article(title, market='KR')
                result = understand_event(a)
                self.assertTrue(result['is_real_event'])
                self.assertEqual(result['event_type'], expected_type)
                self.assertEqual(calc_event_score(a)[0], expected_score)


class ForeignDomesticMATests(unittest.TestCase):
    SURGERY = 'Surgery Partners Receives Unsolicited Takeover Bid from UnitedHealth Group'
    SURGERY_SUMMARY = (
        'Surgery Partners has a merger agreement to be acquired by HealthSpan Partners, '
        'and received an unsolicited takeover bid from UnitedHealth Group.')

    def test_us_healthcare_domestic_ma_is_not_core_event(self):
        a = article(self.SURGERY, self.SURGERY_SUMMARY)
        self.assertEqual(understand_event(a)['event_type'], 'NO_EVENT')
        self.assertEqual(calc_event_score(a)[0], 0)
        self.assertEqual(build_events([dict(a)]), [])

    def test_other_nonstrategic_foreign_domestic_ma_is_excluded(self):
        for title, summary in [
            ('Kroger acquires Albertsons in $25 billion supermarket merger', ''),
            ('UnitedHealth acquires Surgery Partners in unsolicited takeover bid', ''),
            ('Progressive acquires a regional insurance company', ''),
        ]:
            with self.subTest(title=title):
                a = article(title, summary)
                self.assertNotEqual(understand_event(a)['event_type'], 'M&A')
                self.assertLess(calc_event_score(a)[0], 70)

    def test_strategic_or_korean_linked_ma_remains(self):
        for title, summary in [
            ('Salesforce to Buy Customer-Engagement Platform for Nearly $5.7 Billion',
             'Salesforce signed a deal to buy Braze for about $5.66 billion including debt.'),
            ('Kingspan agrees to buy data center firm BMC for €900 million', ''),
            ('Meta acquires AI data platform Sundial', ''),
            ('Nvidia acquires AI startup for $2 billion', ''),
            ('Company agrees to acquire startup for $5 billion', ''),
            ('Samsung Biologics acquires US biotech firm for $1 billion', ''),
            ('Hanwha Systems acquires US drone company', ''),
        ]:
            with self.subTest(title=title):
                a = article(title, summary)
                self.assertEqual(understand_event(a)['event_type'], 'M&A')
                self.assertEqual(calc_event_score(a)[0], 85)

    def test_korean_company_in_korean_ma_remains(self):
        for title in ['A사, B사 인수 확정', 'A사, B사 합병 완료', '한화시스템, 방산업체 인수']:
            with self.subTest(title=title):
                self.assertEqual(understand_event(article(title, market='KR'))['event_type'], 'M&A')


class EnglishAliasMappingTests(unittest.TestCase):
    def test_every_alias_key_exists_in_krx_cache(self):
        stocks = load_stocks()
        by_name = {s['name']: s['code'] for s in stocks}
        expected_codes = {
            'SK하이닉스': '000660', '삼성전자': '005930', '삼성물산': '028260',
            '한화시스템': '272210', '한화에어로스페이스': '012450', '한화오션': '042660',
            '현대자동차': '005380', '현대로템': '064350', '기아': '000270',
            '한국항공우주': '047810', 'LG에너지솔루션': '373220', 'LG전자': '066570',
            'POSCO홀딩스': '005490', '포스코DX': '022100', '셀트리온': '068270',
            '삼성바이오로직스': '207940', 'NAVER': '035420', '카카오': '035720',
            '두산에너빌리티': '034020', 'HD현대일렉트릭': '267260', '알테오젠': '196170',
        }
        for name, code in EN_COMPANY_ALIASES.items():
            with self.subTest(name=name):
                self.assertIn(name, by_name)
                if name in expected_codes:
                    self.assertEqual(by_name[name], expected_codes[name])

    def test_sk_hynix_hbm4e_headline_maps_to_000660_direct_event(self):
        a = article(
            'SK Hynix Begins Mass Production Of Next-Gen HBM4E DRAM For AI Ahead Of Schedule - Nasdaq',
            'SK Hynix Begins Mass Production Of Next-Gen HBM4E DRAM For AI Ahead Of Schedule Nasdaq',
            source='Nasdaq_GoogleRSS')
        events = build_events([dict(a)])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['event_type'], 'PRODUCTION')
        self.assertEqual(events[0]['event_score'], 75)

        stocks = [s for s in load_stocks() if s['code'] == '000660']
        self.assertEqual(len(stocks), 1)
        self.assertTrue(assess_company_event_relation(stocks[0], [a])['pass'])
        self.assertEqual(find_direct_mentions(events[0], stocks, [a]), {'SK하이닉스': 100})
        routes = build_analysis_routes(events, [], stocks, [a], 3)
        self.assertEqual([(r['analysis_route'], r['candidate_codes']) for r in routes],
                         [('DIRECT_EVENT', ['000660'])])

    def test_word_boundaries_do_not_mismatch(self):
        self.assertFalse(has_company_mention('기아', 'Nokia launches new smartphone'))
        self.assertFalse(has_company_mention('기아', 'Kian Capital acquires a company'))
        self.assertTrue(has_company_mention('기아', 'Kia launches its first electric pickup'))
        self.assertTrue(has_company_mention('기아', 'KIA wins award'))
        for text in ['LG announces new AI chip', 'LG Group restructures']:
            for name in ['LG전자', 'LG에너지솔루션', 'LG화학']:
                with self.subTest(text=text, name=name):
                    self.assertFalse(has_company_mention(name, text))
        self.assertTrue(has_company_mention('LG전자', 'LG Electronics unveils new TV'))
        self.assertFalse(has_company_mention('삼성전자', 'Samsung C&T wins order'))
        self.assertTrue(has_company_mention('삼성물산', 'Samsung C&T wins order'))
        self.assertTrue(has_company_mention('삼성전자', 'Samsung Electronics starts HBM4 line'))

    def test_english_alias_finds_stock_without_korean_name(self):
        stocks = [{'name': '한화시스템', 'code': '272210', 'sector': '방산'},
                  {'name': '기아', 'code': '000270', 'sector': '자동차'}]
        texts = ['Hanwha Systems wins a defense contract.',
                 'Kia signs supply contract worth $1 billion.']
        found = find_direct_mentions({'articles': [article(t) for t in texts]}, stocks, [])
        self.assertEqual(set(found), {'한화시스템', '기아'})
        self.assertTrue(mentions_korean_company_english(' '.join(texts)))
        self.assertFalse(mentions_korean_company_english('A generic company acquires a bakery'))


if __name__ == '__main__':
    unittest.main()
