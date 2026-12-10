"""사건 판정 정밀도 회귀 — code-audit.md §5 오탐 11건과 미병합 PR #33·#62.

실제 운영 알림에서 나온 오탐 문장을 그대로 고정한다. 새 규칙을 넣다가
이 목록이 다시 70점 이상이 되면 실패한다.
"""
import unittest

from event_engine import calc_event_score, build_events
from event_understanding_engine import (classify_article_role, has_unconfirmed_transaction,
                                        is_personal_investment_explainer,
                                        summary_contract_evidence, understand_event)
from financial_state_engine import assess_financial_states

FALSE_POSITIVES = [
    ('인도네시아 니켈 감산에도 가격 제자리…공급 과잉 여전',
     '니켈 공급 과잉이 이어지며 배터리 업체들의 공급 계약 조건도 악화됐다.'),
    ('한·오만 경협위 10년 만에 재개…원유·가스 공급 협력 강화',
     '양국은 에너지 공급 협력을 강화하기로 했다.'),
    ('신협, 사회연대경제기업에 2376억 대출 공급…특화 금융상품 확대', '신협이 대출 공급을 확대한다.'),
    ('초대형 IPO에 자사주 매입도 급감…美 증시 주식 공급 과잉 경고', '지난달 일부 계약 체결이 미뤄졌다.'),
    ('If I Had $9,000 to Invest Today, These Are the 3 Stocks I’d Consider', ''),
    ('3 Ways to Invest in AI Chips Without Buying Nvidia Stock', ''),
    ('삼성전자·애플, 장기공급 계약 체결 막바지', '양사는 계약 체결을 눈앞에 두고 있다.'),
    ('SK하이닉스, HBM 공급계약 체결 임박', ''),
    ('졸스, 프라이스스마트에 K-뷰티 공급 추진…아이허브 이어 유통망 확대', ''),
    ("Company didn't sign a supply contract with Micron", ''),
    ('지난해 공급계약을 맺은 바 있는 A사, 신제품 공개', ''),
]


class FalsePositiveTests(unittest.TestCase):
    def test_audit_false_positives_never_score_as_events(self):
        for title, summary in FALSE_POSITIVES:
            with self.subTest(title=title):
                score, reasons = calc_event_score({'title': title, 'summary': summary,
                                                   'market': 'KR', 'source': 'fixture'})
                self.assertLess(score, 70, (title, reasons))
                self.assertFalse(understand_event({'title': title, 'summary': summary})['is_real_event'])

    def test_real_contracts_and_macro_events_keep_their_scores(self):
        for title, summary, expected in [
                ('삼성전기, 8793억원 MLCC 공급계약 체결',
                 '삼성전기가 대형 고객사와 공급계약을 체결했다.', 80),
                ('SK하이닉스, 마이크론과 HBM 장기 공급 MOU 체결', '양해각서를 맺었다.', 0),
                ('美, 기준금리 0.25%p 인하', '', 95)]:
            with self.subTest(title=title):
                self.assertEqual(calc_event_score({'title': title, 'summary': summary,
                                                   'market': 'KR'})[0], expected)


class NegationContractionTests(unittest.TestCase):
    """PR #33: didn't/hasn't/won't 등 부정 축약형은 미체결 근거다."""

    def test_contractions_block_a_supply_contract(self):
        for text in ["Company didn't sign a supply contract with Micron",
                     "Company hasn't signed the supply agreement",
                     "Company won't sign a supply contract this year",
                     "Company cannot sign a supply contract yet",
                     "Company can't sign a contract with the buyer",
                     "Company isn't signing a new supply contract",
                     "Company doesn’t expect a supply contract"]:
            with self.subTest(text=text):
                self.assertTrue(has_unconfirmed_transaction(text))
                score, _ = calc_event_score({'title': text, 'summary': ''})
                self.assertEqual(score, 0)

    def test_not_only_is_not_a_denial(self):
        self.assertFalse(has_unconfirmed_transaction(
            'Company not only signed a supply contract but also increased production'))


class PersonalAllocationTests(unittest.TestCase):
    """PR #62 + 확장: 개인 자금 배분 안내는 기업 CAPEX가 아니다."""

    def test_personal_allocation_headlines_are_analysis(self):
        for title in ['If I Had $9,000 to Invest Today, These Are the 3 Stocks I’d Consider',
                      '3 Ways to Invest in AI Chips Without Buying Nvidia Stock',
                      'Got $5,000 to Invest? Here Are 3 Stocks to Buy',
                      'How to Invest $10,000 in AI Stocks',
                      'If You Had $1,000 to Invest, Where Would You Put It?']:
            with self.subTest(title=title):
                self.assertTrue(is_personal_investment_explainer(title))
                self.assertEqual(classify_article_role(title), 'ANALYSIS')
                self.assertEqual(calc_event_score({'title': title, 'summary': ''})[0], 0)

    def test_corporate_capex_still_detected(self):
        for title in ['엔비디아, 데이터센터에 50억달러 투자 결정',
                      '삼성전자, 평택 공장 증설 결정']:
            with self.subTest(title=title):
                self.assertFalse(is_personal_investment_explainer(title))
                self.assertGreaterEqual(calc_event_score({'title': title, 'summary': ''})[0], 70)


class ContractPrecisionTests(unittest.TestCase):
    def test_supply_nouns_are_not_contracts(self):
        for title in ['신협, 사회연대경제기업에 2376억 대출 공급…특화 금융상품 확대',
                      '한·오만 경협위…원유·가스 공급 협력 강화',
                      '초대형 IPO에 자사주 매입도 급감…주식 공급 과잉 경고']:
            with self.subTest(title=title):
                self.assertEqual(calc_event_score({'title': title, 'summary': ''})[0], 0)

    def test_amount_backed_korean_supply_headline_kept(self):
        for title, expected in [('포스코퓨처엠, 삼성SDI에 양극재 6조 공급', 80),
                                ('LG전자, 르노 첫 상용 SDV에 통합 콕핏 공급', 40)]:
            with self.subTest(title=title):
                self.assertEqual(calc_event_score({'title': title, 'summary': ''})[0], expected)

    def test_summary_cannot_promote_a_contract_without_signed_evidence(self):
        for summary in ['니켈 공급 과잉이 이어지며 배터리 업체들의 공급 계약 조건도 악화됐다.',
                        '지난달 일부 계약 체결이 미뤄졌다.',
                        'The company expects to sign a $5 billion supply agreement.',
                        'GST는 데이터센터 공급계약 체결을 검토한다.']:
            with self.subTest(summary=summary):
                self.assertEqual(summary_contract_evidence(summary), '')
                self.assertEqual(calc_event_score({'title': 'Company stock rises',
                                                   'summary': summary})[0] if
                                 understand_event({'title': 'Company stock rises',
                                                   'summary': summary})['is_real_event'] else 0, 0)

    def test_summary_confirms_only_within_one_signed_sentence(self):
        for summary in ['기가비스는 오늘 111억원 규모 공급계약을 체결했다.',
                        'The company signed a $5 billion supply contract today.',
                        'GST는 데이터센터 냉각장비 공급계약을 체결했다.']:
            with self.subTest(summary=summary):
                self.assertTrue(summary_contract_evidence(summary))


class ContractStateGateTests(unittest.TestCase):
    """financial_state_engine의 signed/planned/preliminary를 점수 상한으로 연결."""

    def test_signed_sentence_keeps_full_score(self):
        article = {'title': '기업, 500억원 공급계약 체결'}
        self.assertEqual(assess_financial_states(article)['contract_claims'][0]['state'], 'signed')
        self.assertEqual(calc_event_score(article)[0], 80)

    def test_planned_or_unproven_contract_is_capped(self):
        for title, expected in [('기업, 공급계약 체결 후 공장 증설 추진', 80),
                                ('기업, 공급계약', 40),
                                ('Company signs term sheet agreement for power supply', 40),
                                ('Company signs nonbinding supply agreement', 40)]:
            with self.subTest(title=title):
                self.assertLessEqual(calc_event_score({'title': title})[0], expected)

    def test_unsupported_contract_never_reaches_alert_threshold(self):
        for title in ['기업, 공급계약', 'Company signs term sheet agreement for power supply',
                      'Company signs nonbinding supply agreement']:
            with self.subTest(title=title):
                self.assertLess(calc_event_score({'title': title})[0], 70)

    def test_merged_event_cannot_bonus_past_the_cap(self):
        article = {'title': 'Company signs nonbinding supply agreement', 'summary': '',
                   'source': 'a', 'link': 'https://example.com/a', 'market': 'US',
                   'published_at': '2026-11-06T12:00:00Z'}
        events = build_events([dict(article), dict(article, source='b',
                                                   link='https://example.com/b')])
        for event in events:
            self.assertLessEqual(event['event_score'], 40)


if __name__ == '__main__':
    unittest.main()
