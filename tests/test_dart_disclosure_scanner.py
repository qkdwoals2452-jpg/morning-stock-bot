"""ORION DART 수주·실적·시설투자 공시 직결 스캐너 회귀 테스트.

리플레이 픽스처는 2026-12 실제 공시(네이버금융 공시 미러로 확인한 DART 공시명·
접수일, 2026-12-30 추적 14종목 검증 보고서의 계약 내용)를 쓴다:
  - 한화시스템 12-30 단일판매ㆍ공급계약체결 (K1E2전차 포수조준경 양산 1,491억)
  - 현대로템   12-28 단일판매ㆍ공급계약체결 (K2전차 4차 양산 3,729억)
  - SNT에너지  12-28 단일판매ㆍ공급계약체결 (용인 열병합 1,173억)
  - 태성       12-22·12-23 단일판매ㆍ공급계약체결 (137억·133억)
  - 대덕전자   12-18 신규시설투자등 (5,040억)
  - SNT에너지  11-02 연결재무제표기준영업(잠정)실적(공정공시)

종목코드·회사명·업종은 저장소 `data/krx_stocks.json`과 1:1 대조한다.
corp_code·접수번호(rcept_no)는 리플레이용 8자리/14자리 고정값이다.
"""
import contextlib
import csv
import importlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import date
from unittest.mock import Mock, patch

import requests

import config as config_module
import dart_disclosure_scanner as ds
from company_verify_engine import verify_direct_company_event
from event_engine import build_events, calc_event_score
from event_understanding_engine import understand_event
from impact_engine import assess_company_event_relation, get_news_impact_score
from stock_engine import build_analysis_routes

REPO_ROOT = Path(__file__).resolve().parent.parent
KRX_INDEX = REPO_ROOT / 'data' / 'krx_stocks.json'

# 리플레이 대상 상장사: 종목코드·회사명·업종은 krx_stocks.json의 실제 값.
TARGETS = {
    '272210': {'corp_code': '00114992', 'corp_name': '한화시스템'},
    '064350': {'corp_code': '00164742', 'corp_name': '현대로템'},
    '100840': {'corp_code': '00361706', 'corp_name': 'SNT에너지'},
    '323280': {'corp_code': '01160334', 'corp_name': '태성'},
    '353200': {'corp_code': '00362464', 'corp_name': '대덕전자'},
}


def dart_row(code, report_nm, rcept_no, rcept_dt, corp_cls='K', **changes):
    target = TARGETS[code]
    row = {'corp_code': target['corp_code'], 'corp_name': target['corp_name'],
           'stock_code': code, 'corp_cls': corp_cls, 'report_nm': report_nm,
           'rcept_no': rcept_no, 'flr_nm': target['corp_name'], 'rcept_dt': rcept_dt,
           'rm': ''}
    row.update(changes)
    return row


REPLAY_ROWS = [
    dart_row('272210', '단일판매ㆍ공급계약체결', '20261230000123', '20261230', corp_cls='Y'),
    dart_row('064350', '단일판매ㆍ공급계약체결', '20261228000333', '20261228', corp_cls='Y'),
    dart_row('100840', '단일판매ㆍ공급계약체결', '20261228000444', '20261228'),
    dart_row('323280', '단일판매ㆍ공급계약체결', '20261222000555', '20261222'),
    dart_row('323280', '단일판매ㆍ공급계약체결', '20261223000556', '20261223'),
    dart_row('353200', '신규시설투자등', '20261218000666', '20261218'),
    dart_row('100840', '연결재무제표기준영업(잠정)실적(공정공시)', '20261102000777', '20261102'),
]

# 돈 되는 신규 사건이 아니므로 절대 입력으로 들어가면 안 되는 공시.
BLOCKED_ROWS = [
    dart_row('272210', '단일판매ㆍ공급계약해지', '20261230000801', '20261230', corp_cls='Y'),
    dart_row('272210', '(정정)단일판매ㆍ공급계약체결', '20261203000802', '20261203', corp_cls='Y'),
    dart_row('272210', '주주명부폐쇄기간 또는 기준일 설정', '20261216000803', '20261216', corp_cls='Y'),
    dart_row('100840', '자기주식취득 신탁계약 해지 결정', '20261202000804', '20261202'),
    dart_row('272210', '자기주식 처분 결정', '20261222000805', '20261222', corp_cls='Y'),
    dart_row('272210', '기업설명회(IR) 개최(안내공시)', '20261228000806', '20261228', corp_cls='Y'),
    dart_row('272210', '주식선물ㆍ주식옵션 2단계 가격제한폭 확대요건 도달(상승)',
             '20261229000807', '20261229', corp_cls='Y'),
    dart_row('353200', '기타 경영사항(자율공시)', '20261222000808', '20261222'),
    dart_row('353200', '변경상장(주식소각)', '20261224000809', '20261224'),
]

# 거래소·상장 유형 필터용(실제 krx_stocks.json·공시 사례).
FILTER_ROWS = [
    {'corp_code': '00126380', 'corp_name': '삼성전자', 'stock_code': '005930',
     'corp_cls': 'Y', 'report_nm': '단일판매ㆍ공급계약체결', 'rcept_no': '20261230000901',
     'flr_nm': '삼성전자', 'rcept_dt': '20261230'},
    {'corp_code': '01302693', 'corp_name': '한화플러스제5호스팩', 'stock_code': '498390',
     'corp_cls': 'K', 'report_nm': '단일판매ㆍ공급계약체결', 'rcept_no': '20261230000902',
     'flr_nm': '한화플러스제5호스팩', 'rcept_dt': '20261230'},
    {'corp_code': '01395916', 'corp_name': '한화리츠', 'stock_code': '451800',
     'corp_cls': 'Y', 'report_nm': '신규시설투자등', 'rcept_no': '20261230000903',
     'flr_nm': '한화리츠', 'rcept_dt': '20261230'},
    {'corp_code': '00130000', 'corp_name': '비상장테스트', 'stock_code': '',
     'corp_cls': 'N', 'report_nm': '단일판매ㆍ공급계약체결', 'rcept_no': '20261230000904',
     'flr_nm': '비상장테스트', 'rcept_dt': '20261230'},
    {'corp_code': '00114992', 'corp_name': '한화시스템', 'stock_code': '272210',
     'corp_cls': 'Y', 'report_nm': '단일판매ㆍ공급계약체결', 'rcept_no': '20261230000905',
     'flr_nm': '한화시스템', 'rcept_dt': '20261230', 'wrong': True},
    {'corp_code': '00130001', 'corp_name': '없는종목', 'stock_code': '999999',
     'corp_cls': 'K', 'report_nm': '단일판매ㆍ공급계약체결', 'rcept_no': '20261230000906',
     'flr_nm': '없는종목', 'rcept_dt': '20261230'},
]


def write_test_inputs(directory, codes=None):
    """임시 작업폴더에 krx_stocks.json과 corp_code.csv를 만든다."""
    codes = list(TARGETS) if codes is None else list(codes)
    index = json.loads(KRX_INDEX.read_text(encoding='utf-8'))
    by_code = {stock['code']: stock for stock in index['stocks']}
    (Path(directory) / 'data').mkdir(exist_ok=True)
    (Path(directory) / 'data' / 'krx_stocks.json').write_text(
        json.dumps({'stocks': [by_code[code] for code in codes]}, ensure_ascii=False),
        encoding='utf-8')
    with open(Path(directory) / 'corp_code.csv', 'w', encoding='utf-8', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(['stock_code', 'corp_code', 'corp_name'])
        for code in codes:
            writer.writerow([code, TARGETS[code]['corp_code'], TARGETS[code]['corp_name']])
    return [dict(by_code[code]) for code in codes]


def in_temp_dir_with_inputs(test_case, codes=None):
    directory = tempfile.TemporaryDirectory()
    previous = os.getcwd()
    os.chdir(directory.name)
    stocks = write_test_inputs(directory.name, codes)
    test_case.addCleanup(directory.cleanup)
    test_case.addCleanup(os.chdir, previous)
    return stocks, directory.name


class DisclosureClassificationTests(unittest.TestCase):
    def test_contract_disclosure_names(self):
        for name in ['단일판매ㆍ공급계약체결', '단일판매·공급계약체결', '단일판매ㆍ공급계약 체결',
                     '단일판매ㆍ공급계약체결(자율공시)', '단일판매ㆍ공급계약체결 (2026.12.30)']:
            with self.subTest(name=name):
                self.assertEqual(ds.classify_disclosure(name), 'CONTRACT')

    def test_earnings_disclosure_names(self):
        for name in ['영업(잠정)실적(공정공시)', '연결재무제표기준영업(잠정)실적(공정공시)',
                     '별도재무제표기준영업(잠정)실적(공정공시)',
                     '매출액또는손익구조30%(대규모법인은15%)이상변경']:
            with self.subTest(name=name):
                self.assertEqual(ds.classify_disclosure(name), 'EARNINGS')

    def test_capex_disclosure_names(self):
        for name in ['신규시설투자등', '신규시설투자등(자율공시)', '신규시설투자등 (2026.12.18)']:
            with self.subTest(name=name):
                self.assertEqual(ds.classify_disclosure(name), 'CAPEX')

    def test_blocked_disclosures(self):
        blocked = ['단일판매ㆍ공급계약해지', '단일판매ㆍ공급계약체결 중단',
                   '(정정)단일판매ㆍ공급계약체결', '기재정정 신규시설투자등',
                   '(정정)연결재무제표기준영업(잠정)실적(공정공시)', '신규시설투자등 철회',
                   '주주명부폐쇄기간 또는 기준일 설정', '자기주식 처분 결정',
                   '자기주식취득 신탁계약 해지 결정', '기업설명회(IR) 개최(안내공시)',
                   '주식선물ㆍ주식옵션 2단계 가격제한폭 확대요건 도달(상승)',
                   '기타 경영사항(자율공시)', '변경상장(주식소각)', '현금ㆍ현물 배당 결정', '']
        for name in blocked:
            with self.subTest(name=name):
                self.assertIsNone(ds.classify_disclosure(name))

    def test_display_report_name_strips_only_trailing_date(self):
        self.assertEqual(ds.display_report_name('단일판매ㆍ공급계약체결 (2026.12.30)'),
                         '단일판매ㆍ공급계약체결')
        self.assertEqual(ds.display_report_name('단일판매ㆍ공급계약체결(자율공시)'),
                         '단일판매ㆍ공급계약체결(자율공시)')
        self.assertEqual(ds.display_report_name('  영업(잠정)실적(공정공시)  '),
                         '영업(잠정)실적(공정공시)')

    def test_enabled_flag_env(self):
        with patch.dict(os.environ, {'ORION_DART_DISCLOSURES': '0'}):
            self.assertFalse(ds.dart_disclosures_enabled())
        with patch.dict(os.environ, {'ORION_DART_DISCLOSURES': '1'}):
            self.assertTrue(ds.dart_disclosures_enabled())
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('ORION_DART_DISCLOSURES', None)
            self.assertTrue(ds.dart_disclosures_enabled())


class ListingResolutionTests(unittest.TestCase):
    def setUp(self):
        self.stocks, _ = in_temp_dir_with_inputs(self)
        self.stock_index = ds.load_stock_index()
        self.corp_index = ds.load_corp_csv()

    def test_maps_stock_code_to_krx_official_name_not_dart_name(self):
        # DART corp_name이 '에스엔티에너지'처럼 달라도 KRX 공식명 'SNT에너지'로 정규화한다.
        row = dart_row('100840', '단일판매ㆍ공급계약체결', '20261228000444', '20261228',
                       corp_name='에스엔티에너지(주)')
        listing, reason = ds.resolve_listing(row, self.stock_index, self.corp_index)
        self.assertEqual(reason, '')
        self.assertEqual(listing['code'], '100840')
        self.assertEqual(listing['name'], 'SNT에너지')
        self.assertEqual(listing['sector'], '일반 목적용 기계 제조업')
        self.assertEqual(listing['corp_name'], '에스엔티에너지(주)')

    def test_fills_missing_stock_code_from_corp_code_csv(self):
        row = dart_row('272210', '단일판매ㆍ공급계약체결', '20261230000123', '20261230',
                       corp_cls='Y', stock_code='')
        listing, reason = ds.resolve_listing(row, self.stock_index, self.corp_index)
        self.assertEqual(reason, '')
        self.assertEqual(listing['code'], '272210')

    def test_excludes_unlisted_spac_reit_largecap_and_mismatch(self):
        # 업종·회사명 대조는 전체 krx_stocks.json으로 하고, corp_code.csv는 아래 종목만 있다고 본다.
        stock_index = ds.load_stock_index(str(KRX_INDEX))
        corp_index = {'by_stock': {}, 'by_corp': {}, 'names': {}}
        for code, corp, name in [('272210', '00114992', '한화시스템'),
                                  ('353200', '00362464', '대덕전자'),
                                  ('005930', '00126380', '삼성전자'),
                                  ('498390', '01302693', '한화플러스제5호스팩'),
                                  ('451800', '01395916', '한화리츠'),
                                  ('999999', '00130001', '없는종목')]:
            corp_index['by_stock'][code] = corp
            corp_index['by_corp'][corp] = code
            corp_index['names'][code] = name
        rows = []
        for row in FILTER_ROWS:
            row = dict(row)
            wrong = row.pop('wrong', False)
            if wrong:
                row['corp_code'] = '99999999'   # corp_code.csv와 불일치
            rows.append(row)
        with contextlib.redirect_stdout(io.StringIO()):
            articles = ds.collect_disclosures(rows=rows, stock_index=stock_index,
                                              corp_index=corp_index)
        self.assertEqual(articles, [])
        reasons = {}
        for row in rows:
            _, reason = ds.resolve_listing(row, stock_index, corp_index)
            reasons[row['stock_code'] or '비상장'] = reason
        self.assertEqual(reasons['005930'], 'large_cap')
        self.assertEqual(reasons['498390'], 'spac')
        self.assertEqual(reasons['451800'], 'reit')
        self.assertEqual(reasons['비상장'], 'unlisted_class')
        self.assertEqual(reasons['272210'], 'corp_code_mismatch')
        self.assertEqual(reasons['999999'], 'not_in_krx_index')

    def test_missing_csv_and_index_are_tolerated(self):
        row = dart_row('272210', '단일판매ㆍ공급계약체결', '20261230000123', '20261230', corp_cls='Y')
        # 인덱스가 없으면 DART 공시 회사명으로 대체하고, CSV가 없으면 corp_code 일치 검사를 건너뛴다.
        listing, reason = ds.resolve_listing(row, None, None)
        self.assertEqual(reason, '')
        self.assertEqual(listing['name'], '한화시스템')
        self.assertIsNone(ds.load_stock_index('missing/krx_stocks.json'))
        self.assertIsNone(ds.load_corp_csv('missing/corp_code.csv'))


class DartPipelineReplayTests(unittest.TestCase):
    """2026-12 실제 공시 → DIRECT_EVENT 정밀검증 입력까지 통과하는지 확인한다."""

    def setUp(self):
        self.stocks, _ = in_temp_dir_with_inputs(self)
        self.stock_by_code = {stock['code']: stock for stock in self.stocks}
        self.stock_index = ds.load_stock_index()
        self.corp_index = ds.load_corp_csv()
        with contextlib.redirect_stdout(io.StringIO()):
            self.articles = ds.collect_disclosures(
                rows=REPLAY_ROWS, stock_index=self.stock_index, corp_index=self.corp_index)

    def test_collect_keeps_only_three_money_disclosures(self):
        titles = [article['title'] for article in self.articles]
        self.assertEqual(titles, [
            '한화시스템, 단일판매ㆍ공급계약체결',
            '현대로템, 단일판매ㆍ공급계약체결',
            'SNT에너지, 단일판매ㆍ공급계약체결',
            '태성, 단일판매ㆍ공급계약체결',
            '태성, 단일판매ㆍ공급계약체결',
            '대덕전자, 신규시설투자등',
            'SNT에너지, 연결재무제표기준영업(잠정)실적(공정공시)',
        ])
        kinds = [article['disclosure_kind'] for article in self.articles]
        self.assertEqual(kinds, ['CONTRACT', 'CONTRACT', 'CONTRACT', 'CONTRACT', 'CONTRACT',
                                 'CAPEX', 'EARNINGS'])

    def test_article_format_matches_news_and_dart_source(self):
        article = self.articles[0]
        self.assertEqual(article['source'], 'DART')
        self.assertEqual(article['market'], 'KR')
        self.assertEqual(article['link'],
                         'https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261230000123')
        self.assertEqual(article['published'], '2026-12-30')
        self.assertEqual(article['published_at'], '2026-12-30T00:00:00+09:00')
        self.assertEqual(article['corp_code'], '00114992')
        self.assertEqual(article['stock_code'], '272210')
        self.assertEqual(article['corp_name'], '한화시스템')
        self.assertEqual(article['report_name'], '단일판매ㆍ공급계약체결')
        self.assertEqual(article['score_effect'], 0)
        self.assertIn('접수번호 20261230000123', article['summary'])
        for key in ('title', 'summary', 'source', 'link', 'published_at'):
            self.assertIn(key, article)

    def test_blocked_disclosures_never_enter_input(self):
        with contextlib.redirect_stdout(io.StringIO()):
            articles = ds.collect_disclosures(
                rows=BLOCKED_ROWS, stock_index=self.stock_index, corp_index=self.corp_index)
        self.assertEqual(articles, [])

    def test_forged_article_with_blocked_report_name_is_rejected(self):
        base = dict(self.articles[0])
        for report_name in ('단일판매ㆍ공급계약해지', '(정정)단일판매ㆍ공급계약체결',
                            '주주명부폐쇄기간 또는 기준일 설정', '자기주식 처분 결정'):
            forged = dict(base, report_name=report_name,
                          title='한화시스템, ' + report_name)
            with self.subTest(report_name=report_name):
                # DART 공시 빠른 경로는 어떤 경우에도 이 공시명을 인정하지 않는다.
                self.assertIsNone(ds.dart_disclosure_event_type(forged))
        # 해지·단순 안내 공시는 DART 표지가 있어도 사건이 아니다.
        for report_name in ('단일판매ㆍ공급계약해지', '주주명부폐쇄기간 또는 기준일 설정',
                            '자기주식 처분 결정'):
            forged = dict(base, report_name=report_name,
                          title='한화시스템, ' + report_name)
            with self.subTest(no_event=report_name):
                self.assertEqual(understand_event(forged)['event_type'], 'NO_EVENT')
        # 선언한 disclosure_kind가 공시명 재분류와 다르면 인정하지 않는다.
        forged = dict(base, report_name='주주명부폐쇄기간 또는 기준일 설정',
                      disclosure_kind='CONTRACT')
        self.assertIsNone(ds.dart_disclosure_event_type(forged))

    def test_non_dart_source_does_not_take_dart_branch(self):
        forged = dict(self.articles[0], source='한국경제_증권',
                      title='오늘의 시장 이야기', summary='')
        self.assertIsNone(ds.dart_disclosure_event_type(forged))
        self.assertEqual(understand_event(forged)['event_type'], 'NO_EVENT')

    def test_contract_disclosures_pass_contract_and_direct_event(self):
        contract_articles = [article for article in self.articles
                             if article['disclosure_kind'] == 'CONTRACT']
        self.assertEqual({article['stock_code'] for article in contract_articles},
                         {'272210', '064350', '100840', '323280'})
        for article in contract_articles:
            stock = self.stock_by_code[article['stock_code']]
            with self.subTest(stock=stock['name']):
                self.assertEqual(understand_event(article)['event_type'], 'CONTRACT')
                self.assertTrue(understand_event(article)['is_real_event'])
                self.assertEqual(calc_event_score(article)[0], 80)
                relation = assess_company_event_relation(stock, [article])
                self.assertTrue(relation['pass'])
                self.assertEqual(relation['role'], 'EVENT_ACTOR')
                verify = verify_direct_company_event(stock, [article])
                self.assertTrue(verify['pass'])
                self.assertEqual(verify['score'], 0)
                impact = get_news_impact_score(
                    stock, {'name': '기업 직접사건', 'score': 80, 'event_score': 80,
                            'articles': [article]}, [article],
                    {'matched': {'business': verify['matched']}})
                self.assertFalse(impact['exclude'])
                self.assertGreaterEqual(impact['score'], 70)

    def test_capex_disclosure_passes_capex_and_direct_event(self):
        article = next(article for article in self.articles
                       if article['disclosure_kind'] == 'CAPEX')
        stock = self.stock_by_code['353200']
        self.assertEqual(understand_event(article)['event_type'], 'CAPEX')
        self.assertEqual(calc_event_score(article)[0], 80)
        self.assertTrue(assess_company_event_relation(stock, [article])['pass'])
        self.assertTrue(verify_direct_company_event(stock, [article])['pass'])

    def test_earnings_disclosure_passes_earnings_and_direct_event(self):
        article = next(article for article in self.articles
                       if article['disclosure_kind'] == 'EARNINGS')
        stock = self.stock_by_code['100840']
        self.assertEqual(understand_event(article)['event_type'], 'EARNINGS')
        self.assertTrue(understand_event(article)['is_real_event'])
        self.assertEqual(calc_event_score(article)[0], 70)
        relation = assess_company_event_relation(stock, [article])
        self.assertTrue(relation['pass'])
        self.assertEqual(relation['role'], 'EVENT_ACTOR')
        self.assertTrue(verify_direct_company_event(stock, [article])['pass'])
        impact = get_news_impact_score(
            stock, {'name': '기업 직접사건', 'score': 70, 'event_score': 70,
                    'articles': [article]}, [article],
            {'matched': {'business': verify_direct_company_event(stock, [article])['matched']}})
        self.assertFalse(impact['exclude'])

    def test_replay_events_build_direct_event_routes_for_each_company(self):
        with contextlib.redirect_stdout(io.StringIO()):
            events = build_events([dict(article) for article in self.articles])
            routes = build_analysis_routes(events, [], self.stocks, [], 3)
        self.assertEqual(len(events), len(self.articles))
        strengths = {'CONTRACT': 'STRONG', 'CAPEX': 'MEDIUM', 'EARNINGS': 'MEDIUM'}
        for event in events:
            self.assertGreaterEqual(event['event_score'], 70)
            self.assertEqual(event['evidence_strength'], strengths[event['event_type']])
        direct = [route for route in routes if route.get('analysis_route') == 'DIRECT_EVENT']
        self.assertEqual(len(direct), len(self.articles))
        codes = {code for route in direct for code in route['candidate_codes']}
        self.assertEqual(codes, {'272210', '064350', '100840', '323280', '353200'})
        for route in direct:
            self.assertEqual(route['name'], '기업 직접사건')
            self.assertEqual(route['frequency_score'], 0)
            self.assertGreaterEqual(route['event_score'], 70)
            self.assertEqual(len(route['candidate_codes']), 1)

    def test_news_existing_contract_articles_unchanged_by_dart_branch(self):
        # DART 표지가 없는 일반 기사는 기존 판정 경로 그대로다.
        news = {'title': '한화시스템, 1,491억원 규모 K1E2 조준경 공급계약 체결',
                'summary': '', 'market': 'KR', 'source': '한국경제_증권'}
        self.assertEqual(understand_event(news)['event_type'], 'CONTRACT')
        self.assertEqual(calc_event_score(news)[0], 80)


class FetchFailSafeTests(unittest.TestCase):
    def test_missing_api_key_returns_empty_without_network(self):
        env = {key: value for key, value in os.environ.items()
               if key not in ('ORION_DART_API_KEY', 'DART_API_KEY')}
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=True), \
                patch.object(config_module, 'DART_API_KEY', ''), \
                patch('requests.get', side_effect=AssertionError('network called')) as get_mock, \
                contextlib.redirect_stdout(output):
            rows = ds.fetch_dart_rows(api_key='')
            articles = ds.collect_disclosures(api_key='')
        get_mock.assert_not_called()
        self.assertEqual(rows, [])
        self.assertEqual(articles, [])
        self.assertIn('API 키 없음', output.getvalue())

    def test_http_errors_are_swallowed_and_key_not_logged(self):
        secret = 'SECRET-DART-KEY-1234'
        for error in (requests.Timeout('timeout'), requests.ConnectionError(
                f'https://opendart.fss.or.kr/api/list.json?crtfc_key={secret}'),
                requests.HTTPError('500')):
            with self.subTest(error=type(error).__name__):
                output = io.StringIO()
                with patch('requests.get', side_effect=error), \
                        contextlib.redirect_stdout(output):
                    rows = ds.fetch_dart_rows(api_key=secret, today=date(2026, 12, 30))
                self.assertEqual(rows, [])
                self.assertNotIn(secret, output.getvalue())
                self.assertIn('조회 실패', output.getvalue())

    def test_api_error_status_and_empty_result(self):
        cases = [({'status': '010', 'message': '등록되지 않은 인증키입니다.'}, 'status=010'),
                 ({'status': '013', 'message': '조회된 데이터가 없습니다.'}, None)]
        for payload, expected in cases:
            with self.subTest(status=payload['status']):
                response = Mock()
                response.raise_for_status.return_value = None
                response.json.return_value = payload
                output = io.StringIO()
                with patch('requests.get', return_value=response), \
                        contextlib.redirect_stdout(output):
                    rows = ds.fetch_dart_rows(api_key='key', today=date(2026, 12, 30))
                self.assertEqual(rows, [])
                if expected:
                    self.assertIn(expected, output.getvalue())

    def test_pagination_collects_all_pages_for_y_and_k(self):
        calls = []

        def fake_get(url, params=None, timeout=None):
            calls.append(dict(params))
            response = Mock()
            response.raise_for_status.return_value = None
            if params['page_no'] == 1:
                response.json.return_value = {
                    'status': '000', 'total_page': 2, 'list': [
                        dart_row('272210', '단일판매ㆍ공급계약체결', '20261230000123',
                                 '20261230', corp_cls=params['corp_cls'])]}
            else:
                response.json.return_value = {
                    'status': '000', 'total_page': 2, 'list': [
                        dart_row('064350', '단일판매ㆍ공급계약체결', '20261228000333',
                                 '20261228', corp_cls=params['corp_cls'])]}
            return response

        with patch('requests.get', side_effect=fake_get), \
                contextlib.redirect_stdout(io.StringIO()):
            rows = ds.fetch_dart_rows(api_key='key', today=date(2026, 12, 30))
        self.assertEqual(len(rows), 4)
        self.assertEqual([call['corp_cls'] for call in calls], ['Y', 'Y', 'K', 'K'])
        self.assertEqual({call['bgn_de'] for call in calls}, {'20261229'})
        self.assertEqual({call['end_de'] for call in calls}, {'20261230'})
        self.assertEqual({call['page_count'] for call in calls}, {100})
        self.assertEqual({call['crtfc_key'] for call in calls}, {'key'})

    def test_corp_code_query_skips_corp_cls_and_filters_company(self):
        calls = []

        def fake_get(url, params=None, timeout=None):
            calls.append(dict(params))
            response = Mock()
            response.raise_for_status.return_value = None
            response.json.return_value = {'status': '000', 'total_page': 1, 'list': [
                dart_row('272210', '단일판매ㆍ공급계약체결', '20261230000123',
                         '20261230', corp_cls='Y')]}
            return response

        with patch('requests.get', side_effect=fake_get), \
                contextlib.redirect_stdout(io.StringIO()):
            rows = ds.fetch_dart_rows(api_key='key', bgn_de='20261201', end_de='20261230',
                                      corp_code='00114992')
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['corp_code'], '00114992')
        self.assertNotIn('corp_cls', calls[0])
        with patch('requests.get', side_effect=AssertionError('network called')) as get_mock, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ds.fetch_dart_rows(api_key='key', corp_code='123'), [])
        get_mock.assert_not_called()

    def test_default_window_is_previous_business_day_to_today(self):
        self.assertEqual(ds.default_window(date(2026, 12, 30)),
                         (date(2026, 12, 29), date(2026, 12, 30)))  # 수 → 화
        self.assertEqual(ds.default_window(date(2026, 12, 28)),
                         (date(2026, 12, 25), date(2026, 12, 28)))  # 월 → 금
        self.assertEqual(ds.default_window(date(2026, 12, 27)),
                         (date(2026, 12, 25), date(2026, 12, 27)))  # 일 → 금

    def test_collect_dedupes_receipts_and_merges_by_link(self):
        stocks, _ = in_temp_dir_with_inputs(self)
        duplicate = [REPLAY_ROWS[0], dict(REPLAY_ROWS[0])]
        with contextlib.redirect_stdout(io.StringIO()):
            articles = ds.collect_disclosures(rows=duplicate)
        self.assertEqual(len(articles), 1)
        existing = [{'title': '기존 DART 기사', 'link': articles[0]['link'], 'market': 'KR'}]
        merged = ds.merge_dart_disclosures(existing, articles=articles)
        self.assertEqual(len(merged), 1)
        merged = ds.merge_dart_disclosures([{'title': 'RSS 기사', 'link': 'https://x/1'}],
                                           articles=articles)
        self.assertEqual([article['title'] for article in merged],
                         ['RSS 기사', '한화시스템, 단일판매ㆍ공급계약체결'])


class MainRunDartIntegrationTests(unittest.TestCase):
    """main.run()이 DART 공시를 입력에 합치되 기존 게이트·news_override를 지키는지 확인."""

    def _run_main(self, collect_mock, stocks=None, extra_env=None):
        directory = tempfile.TemporaryDirectory()
        previous = os.getcwd()
        os.chdir(directory.name)
        modules = ('main', 'finance_engine', 'quality_engine')
        try:
            stocks = stocks or write_test_inputs(directory.name)
            for name in modules:
                sys.modules.pop(name, None)
            main = importlib.import_module('main')
            finance_module = importlib.import_module('finance_engine')
            finance = Mock(return_value={'score': 10, 'exclude': False,
                                         'op_margin': 8, 'debt_ratio': 50})
            env = {'ORION_SECTOR_RADAR_ENABLED': '0'}
            env.update(extra_env or {})
            calls = dict(
                load_korean_stocks=Mock(return_value=stocks),
                last_load_status=Mock(return_value={'degraded': None}),
                get_us_news=Mock(return_value=[]),
                get_korea_news=Mock(return_value=[]),
                update_backtest_prices=Mock(), save_today_result=Mock(),
                save_recommendations=Mock(), save_prediction=Mock(), send_telegram=Mock(),
                get_project_status=Mock(return_value={'saved_days': 0, 'saved_themes': 0}),
                get_market_score=Mock(return_value={'score': 0, 'trading_value': 40_0000_0000}),
                get_chart_score=Mock(return_value={'score': 0, 'memo': '차트 중립',
                                                   'details': {'high_52w_gap': -10,
                                                               'current': 100, 'ma120': 90}}),
                get_learning_score=Mock(return_value={'score': 0}),
                get_pre_news_activity=Mock(return_value={'status': 'mocked', 'score_effect': 0}),
                pass_theme_sector_filter=Mock(return_value=(True, '')),
            )
            with patch.multiple(main, **calls), \
                    patch.object(finance_module, 'get_finance_score', finance), \
                    patch.object(ds, 'collect_disclosures', collect_mock), \
                    patch.dict(os.environ, env), \
                    contextlib.redirect_stdout(io.StringIO()):
                results, status = main.run(notify=False, track_history=False)
            return results, status, main, calls, finance
        finally:
            os.chdir(previous)
            directory.cleanup()
            for name in modules:
                sys.modules.pop(name, None)

    def test_main_run_merges_dart_disclosures_through_direct_event_gates(self):
        real_collect = ds.collect_disclosures
        collect_mock = Mock(side_effect=lambda *args, **kwargs: real_collect(
            rows=REPLAY_ROWS[:3], stock_index=ds.load_stock_index(),
            corp_index=ds.load_corp_csv()))
        results, status, _, calls, finance = self._run_main(collect_mock)
        collect_mock.assert_called_once()
        self.assertEqual(status['analysis_status']['dart_disclosure_count'], 3)
        by_code = {block['ranked'][0]['code']: block for block in results}
        self.assertEqual(set(by_code), {'272210', '064350', '100840'})
        for block in results:
            self.assertEqual(block['theme']['name'], '기업 직접사건')
            self.assertEqual(block['theme']['analysis_route'], 'DIRECT_EVENT')
            self.assertGreaterEqual(block['theme']['event_score'], 70)
        self.assertEqual(finance.call_count, 3)
        # 기존 하드 게이트는 그대로다: 세 종목 모두 재무·거래대금·차트 검증을 거쳤다.
        for block in results:
            ranked = block['ranked'][0]
            self.assertEqual(ranked['verify']['score'], 0)
            self.assertGreaterEqual(ranked['impact']['score'], 70)
            self.assertFalse(ranked['impact']['exclude'])

    def test_existing_gates_still_block_dart_candidates(self):
        # 거래대금 30억 미만이면 DART 수주라도 추천하지 않는다.
        real_collect = ds.collect_disclosures
        collect_mock = Mock(side_effect=lambda *args, **kwargs: real_collect(
            rows=REPLAY_ROWS[:1], stock_index=ds.load_stock_index(),
            corp_index=ds.load_corp_csv()))
        directory = tempfile.TemporaryDirectory()
        previous = os.getcwd()
        os.chdir(directory.name)
        modules = ('main', 'finance_engine', 'quality_engine')
        try:
            stocks = write_test_inputs(directory.name)
            for name in modules:
                sys.modules.pop(name, None)
            main = importlib.import_module('main')
            finance_module = importlib.import_module('finance_engine')
            calls = dict(
                load_korean_stocks=Mock(return_value=stocks),
                last_load_status=Mock(return_value={'degraded': None}),
                get_us_news=Mock(return_value=[]), get_korea_news=Mock(return_value=[]),
                update_backtest_prices=Mock(), save_today_result=Mock(),
                save_recommendations=Mock(), save_prediction=Mock(), send_telegram=Mock(),
                get_project_status=Mock(return_value={}),
                get_market_score=Mock(return_value={'score': 0, 'trading_value': 1_0000_0000}),
                get_chart_score=Mock(return_value={'score': 0, 'details': {
                    'high_52w_gap': -10, 'current': 100, 'ma120': 90}}),
                get_learning_score=Mock(return_value={'score': 0}),
                get_pre_news_activity=Mock(return_value={'status': 'mocked', 'score_effect': 0}),
                pass_theme_sector_filter=Mock(return_value=(True, '')),
            )
            with patch.multiple(main, **calls), \
                    patch.object(finance_module, 'get_finance_score',
                                 Mock(return_value={'score': 10, 'exclude': False,
                                                    'op_margin': 8, 'debt_ratio': 50})), \
                    patch.object(ds, 'collect_disclosures', collect_mock), \
                    patch.dict(os.environ, {'ORION_SECTOR_RADAR_ENABLED': '0'}), \
                    contextlib.redirect_stdout(io.StringIO()):
                results, status = main.run(notify=False, track_history=False)
            self.assertEqual(results, [])
            self.assertEqual(status['analysis_status']['selected_count'], 0)
            reasons = [(item['name'], item['reason'])
                       for item in status['analysis_status']['excluded']]
            self.assertIn(('한화시스템', '거래대금 30억 미만'), reasons)
        finally:
            os.chdir(previous)
            directory.cleanup()
            for name in modules:
                sys.modules.pop(name, None)

    def test_news_override_does_not_collect_dart_disclosures(self):
        collect_mock = Mock(side_effect=AssertionError('collect must not be called'))
        article = {'title': '한화시스템, 1,491억원 규모 K1E2 조준경 공급계약 체결',
                   'summary': '', 'market': 'KR', 'source': 'fixture', 'link': 'https://x/1'}
        directory = tempfile.TemporaryDirectory()
        previous = os.getcwd()
        os.chdir(directory.name)
        modules = ('main', 'finance_engine', 'quality_engine')
        try:
            stocks = write_test_inputs(directory.name)
            for name in modules:
                sys.modules.pop(name, None)
            main = importlib.import_module('main')
            finance_module = importlib.import_module('finance_engine')
            calls = dict(
                load_korean_stocks=Mock(return_value=stocks),
                last_load_status=Mock(return_value={'degraded': None}),
                get_us_news=Mock(), get_korea_news=Mock(),
                update_backtest_prices=Mock(), save_today_result=Mock(),
                save_recommendations=Mock(), save_prediction=Mock(), send_telegram=Mock(),
                get_project_status=Mock(return_value={}),
                get_market_score=Mock(return_value={'score': 0, 'trading_value': 40_0000_0000}),
                get_chart_score=Mock(return_value={'score': 0, 'details': {
                    'high_52w_gap': -10, 'current': 100, 'ma120': 90}}),
                get_learning_score=Mock(return_value={'score': 0}),
                get_pre_news_activity=Mock(return_value={'status': 'mocked', 'score_effect': 0}),
                pass_theme_sector_filter=Mock(return_value=(True, '')),
            )
            with patch.multiple(main, **calls), \
                    patch.object(finance_module, 'get_finance_score',
                                 Mock(return_value={'score': 10, 'exclude': False,
                                                    'op_margin': 8, 'debt_ratio': 50})), \
                    patch.object(ds, 'collect_disclosures', collect_mock), \
                    patch.dict(os.environ, {'ORION_SECTOR_RADAR_ENABLED': '0',
                                            'ORION_DART_DISCLOSURES': '1'}), \
                    contextlib.redirect_stdout(io.StringIO()):
                results, status = main.run(news_override=[article], notify=False,
                                           track_history=False)
            collect_mock.assert_not_called()
            calls['get_korea_news'].assert_not_called()
            self.assertEqual(status['analysis_status']['dart_disclosure_count'], 0)
            self.assertEqual(results[0]['ranked'][0]['code'], '272210')
        finally:
            os.chdir(previous)
            directory.cleanup()
            for name in modules:
                sys.modules.pop(name, None)

    def test_main_run_survives_missing_key_and_network_error(self):
        # 키 없음: 네트워크 호출 없이 빈 목록.
        env = {key: value for key, value in os.environ.items()
               if key not in ('ORION_DART_API_KEY', 'DART_API_KEY')}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(config_module, 'DART_API_KEY', ''), \
                patch('requests.get', side_effect=AssertionError('network called')) as get_mock, \
                contextlib.redirect_stdout(io.StringIO()):
            results, status, _, _, _ = self._run_main(
                ds.collect_disclosures, extra_env={'ORION_DART_DISCLOSURES': '1'})
        get_mock.assert_not_called()
        self.assertEqual(results, [])
        self.assertEqual(status['analysis_status']['dart_disclosure_count'], 0)

        # HTTP 실패: 예외를 삼키고 기존 실행 완료.
        with patch('requests.get', side_effect=requests.Timeout('timeout')), \
                contextlib.redirect_stdout(io.StringIO()):
            results, status, _, _, _ = self._run_main(
                ds.collect_disclosures,
                extra_env={'ORION_DART_DISCLOSURES': '1',
                           'ORION_DART_API_KEY': 'test-key'})
        self.assertEqual(results, [])
        self.assertEqual(status['analysis_status']['dart_disclosure_count'], 0)

        # 수집 중 예외가 나도 main.run은 끝까지 간다.
        results, status, _, _, _ = self._run_main(
            Mock(side_effect=RuntimeError('boom')),
            extra_env={'ORION_DART_DISCLOSURES': '1'})
        self.assertEqual(results, [])
        self.assertEqual(status['analysis_status']['dart_disclosure_count'], 0)

    def test_disabled_flag_skips_dart_collection(self):
        collect_mock = Mock(side_effect=AssertionError('collect must not be called'))
        results, status, _, _, _ = self._run_main(
            collect_mock, extra_env={'ORION_DART_DISCLOSURES': '0'})
        self.assertEqual(results, [])
        self.assertEqual(status['analysis_status']['dart_disclosure_count'], 0)


if __name__ == '__main__':
    unittest.main()
