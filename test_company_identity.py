import unittest
from company_identity_engine import has_company_mention
from event_engine import build_events
from impact_engine import assess_company_event_relation
from stock_engine import find_direct_mentions, build_analysis_routes

ARTICLE = {'title': '하나·우리금융, 3분기 순이익 1조 돌파', 'summary': '', 'market': 'KR'}
STOCKS = [{'name': '하나금융지주', 'code': '086790', 'sector': '금융업'},
          {'name': '우리금융지주', 'code': '316140', 'sector': '금융업'}]


class CompanyIdentityTests(unittest.TestCase):
    def test_recorded_article_connects_both_listed_actors_with_original_evidence(self):
        mentions = find_direct_mentions({'articles': [ARTICLE]}, STOCKS, [])
        self.assertEqual(set(mentions), {s['name'] for s in STOCKS})
        for stock in STOCKS:
            relation = assess_company_event_relation(stock, [ARTICLE])
            self.assertTrue(relation['pass'])
            self.assertEqual(relation['role'], 'EVENT_ACTOR')
            self.assertEqual(relation['evidence'][0]['text'], ARTICLE['title'])
        routes = build_analysis_routes(build_events([dict(ARTICLE)]), [], STOCKS, [], 3)
        self.assertEqual({r['candidate_codes'][0] for r in routes}, {'086790', '316140'})

    def test_aliases_full_joint_subjects_and_reversed_compact_subject(self):
        self.assertTrue(has_company_mention('LG전자', 'lg전자, 신규 공장에 150억원 투자 결정'))
        for title in ['하나금융·우리금융, 3분기 순이익 1조 돌파',
                      '하나금융지주·우리금융지주, 3분기 순이익 1조 돌파',
                      '우리·하나금융, 3분기 순이익 1조 돌파',
                      '하나 ㆍ 우리금융, 3분기 순이익 1조 돌파']:
            for stock in STOCKS:
                with self.subTest(title=title, stock=stock):
                    self.assertTrue(assess_company_event_relation(stock, [{'title': title}])['pass'])

    def test_generic_words_subsidiaries_and_longer_names_are_not_parent_aliases(self):
        for text in ['하나, 3분기 순이익 1조 돌파', '우리, 150억원 투자 결정',
                     '하나은행, 3분기 순이익 1조 돌파', '우리은행, 3분기 순이익 1조 돌파',
                     '하나금융투자, 150억원 투자 결정', '우리금융캐피탈, 150억원 투자 결정']:
            for stock in STOCKS:
                with self.subTest(text=text, stock=stock):
                    self.assertFalse(has_company_mention(stock['name'], text))
                    self.assertFalse(assess_company_event_relation(stock, [{'title': text}])['pass'])

    def test_joint_names_cannot_borrow_competitor_or_outlook_actions(self):
        for title in ['하나·우리금융, 경쟁사가 150억원 투자 결정',
                      '하나·우리금융, 3분기 실적 개선 기대',
                      '하나·우리금융 관련주, 경쟁사 150억원 투자 결정',
                      '하나·우리금융의 과거 실적 분석',
                      '경쟁사, 150억원 투자 결정…하나·우리금융 수혜주 관심']:
            for stock in STOCKS:
                with self.subTest(title=title, stock=stock):
                    self.assertFalse(assess_company_event_relation(stock, [{'title': title}])['pass'])

    def test_kai_press_alias_connects_korea_aerospace_as_event_actor(self):
        # 2026-12-22 13:34 KST 속보. 알려진 약칭 KAI → 한국항공우주(047810) 누락 회귀.
        article = {'title': 'KAI, 보잉과 B787 엔진 장착 구조물 공급계약…2339억 규모',
                   'summary': '한국항공우주산업(KAI)이 미국 보잉과 장기 공급계약을 연장하며 고부가가치 기체 구조물 사업 확대에 나선다. '
                              'KAI는 지난 18일 보잉과 B787 엔진 장착 부품 및 조립품 24종에 대한 공급 연장 계약을 체결했다고 22일 밝혔다. '
                              '계약 규모는 약 2339억원이다.',
                   'market': 'KR', 'source': '이데일리_기업'}
        stocks = [{'name': '한국항공우주', 'code': '047810',
                   'sector': '항공기,우주선 및 부품 제조업'}]
        mentions = find_direct_mentions({'articles': [article]}, stocks, [])
        self.assertIn('한국항공우주', mentions)
        relation = assess_company_event_relation(stocks[0], [article])
        self.assertTrue(relation['pass'])
        self.assertEqual(relation['role'], 'EVENT_ACTOR')
        routes = build_analysis_routes(build_events([dict(article)]), [], stocks, [], 3)
        self.assertEqual([route['candidate_codes'] for route in routes], [['047810']])

    def test_alias_cannot_invent_a_route_without_a_listed_krx_row(self):
        a = {'title': '삼성重, LNG 운반선 2척 수주 계약 체결'}
        self.assertEqual(build_analysis_routes(build_events([a]), [], STOCKS, [], 3), [])

    def test_both_actors_reach_finance_and_below_trend_is_penalized(self):
        from test_event_analysis_route import EventAnalysisRouteTests
        for stock in STOCKS:
            helper = EventAnalysisRouteTests()
            calls, results = helper.run_route(article=ARTICLE, stock=stock, breaking=True)
            self.assertEqual(calls, 1)
            self.assertEqual(results[0]['ranked'][0]['code'], stock['code'])
            _, results = helper.run_route(article=ARTICLE, stock=stock,
                                          breaking=True, below_ma120=True)
            self.assertEqual(results[0]['ranked'][0]['code'], stock['code'])
            self.assertTrue(results[0]['ranked'][0]['chart']['trend_below_ma120'])
            self.assertEqual(helper.last_analysis_status['excluded'], [])


if __name__ == '__main__':
    unittest.main()
