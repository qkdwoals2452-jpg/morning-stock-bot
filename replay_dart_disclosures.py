"""DART 주요 공시 스캐너 리플레이 검증 (읽기 전용 · 발송·이력 변경 없음).

실제 OpenDART list.json을 상장사 corp_code별로 조회해
  collect_disclosures → build_events → build_analysis_routes(DIRECT_EVENT)
까지 기존 엔진 그대로 태우고, 2026-11~12 실제 공시 예시가 잡히는지 확인한다.
(SNT에너지 잠정실적 공시는 2026-11-02, 나머지 수주·시설투자는 2026-12.)

예시:
  python replay_dart_disclosures.py --bgn 20261101 --end 20261230 \\
      --codes 272210,064350,100840,323280,353200

- corp_code.csv가 없으면 build_corp_db()로 현재 기업코드 목록을 받는다(API 키 필요).
- 재무·차트·거래대금·수급 게이트는 이 스크립트에서 조회하지 않는다.
  리플레이는 "공시 → 사건 점수 → DIRECT_EVENT 후보 코드"까지를 검증한다.
"""
import argparse
import json
import re
import sys

import dart_disclosure_scanner as scanner
from event_engine import build_events
from stock_engine import build_analysis_routes

DEFAULT_CODES = '272210,064350,100840,323280,353200'
# 2026-12 실제 공시 예시(종목코드, 기대 유형, 메모).
EXPECTED = [
    ('272210', 'CONTRACT', '한화시스템 K1E2전차 포수조준경 양산 1,491억'),
    ('064350', 'CONTRACT', '현대로템 K2전차 4차 양산 3,729억'),
    ('100840', 'CONTRACT', 'SNT에너지 용인 열병합 HRSG·복수기 1,173억'),
    ('323280', 'CONTRACT', '태성 PCB 부품 생산라인 137억·SOCAMM HDI WET 133억'),
    ('353200', 'CAPEX', '대덕전자 신규시설투자 5,040억'),
    ('100840', 'EARNINGS', 'SNT에너지 연결 영업(잠정)실적(공정공시, 2026-11-02)'),
]


def ensure_corp_csv():
    index = scanner.load_corp_csv()
    if index and index.get('by_stock'):
        return index
    print('corp_code.csv 없음 → build_corp_db()로 기업코드 목록 생성 시도')
    try:
        from build_corp_db import build_corp_db
        build_corp_db()
    except Exception as exc:
        print('기업코드 목록 생성 실패:', type(exc).__name__)
    return scanner.load_corp_csv()


def fetch_rows_for_codes(codes, corp_index, bgn_de, end_de, api_key=None):
    rows, missing = [], []
    by_stock = (corp_index or {}).get('by_stock', {})
    for code in codes:
        corp_code = by_stock.get(code)
        if not re.fullmatch(r'[0-9]{8}', str(corp_code or '')):
            missing.append(code)
            print('corp_code 없음 → 조회 생략:', code)
            continue
        fetched = scanner.fetch_dart_rows(bgn_de=bgn_de, end_de=end_de,
                                          api_key=api_key, corp_code=corp_code)
        print('DART 조회:', code, corp_code, '→', len(fetched), '건')
        rows.extend(fetched)
    return rows, missing


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bgn', default='20261101', help='조회 시작일 YYYYMMDD')
    parser.add_argument('--end', default='20261230', help='조회 종료일 YYYYMMDD')
    parser.add_argument('--codes', default=DEFAULT_CODES, help='쉼표로 구분한 6자리 종목코드')
    parser.add_argument('--api-key', default=None, help='기본값: ORION_DART_API_KEY/DART_API_KEY')
    args = parser.parse_args(argv)

    codes = [code.strip() for code in args.codes.split(',') if code.strip()]
    stock_index = scanner.load_stock_index() or {}
    corp_index = ensure_corp_csv()
    rows, missing_codes = fetch_rows_for_codes(codes, corp_index, args.bgn, args.end,
                                               api_key=args.api_key)
    articles = scanner.collect_disclosures(rows=rows, stock_index=stock_index,
                                           corp_index=corp_index)
    stocks = [{'name': stock_index[code]['name'], 'code': code,
               'sector': stock_index[code]['sector']}
              for code in codes if code in stock_index]
    events = build_events([dict(article) for article in articles])
    routes = build_analysis_routes(events, [], stocks, [], max(len(codes), 3))
    dotted = [route for route in routes if route.get('analysis_route') == 'DIRECT_EVENT']
    routed_codes = {code for route in dotted for code in route['candidate_codes']}

    event_by_link = {}
    for event in events:
        for article in event.get('articles', []):
            event_by_link[article.get('link')] = event

    print('\n===== DART 공시 리플레이 결과 =====')
    print('조회 종목:', ','.join(codes), '| 기간:', args.bgn, '~', args.end)
    print('원시 행:', len(rows), '| 엄선 공시:', len(articles), '| 사건:', len(events),
          '| DIRECT_EVENT 경로:', len(dotted))
    for article in articles:
        event = event_by_link.get(article.get('link')) or {}
        code = article.get('stock_code')
        route_ok = code in routed_codes
        print('-', article.get('published'), article.get('disclosure_kind'), code,
              article.get('title'), '| 사건점수:', event.get('event_score'),
              '| 유형:', event.get('event_type'), '| DIRECT_EVENT:', route_ok,
              '|', event.get('evidence_strength'))
    for route in dotted:
        print('  DIRECT_EVENT route:', route.get('candidate_codes'),
              '사건점수', route.get('event_score'), '기사수', len(route.get('articles', [])))

    failures = []
    for code, kind, note in EXPECTED:
        if code in missing_codes:
            failures.append(f'corp_code 없음: {code} ({note})')
            continue
        matched = [article for article in articles
                   if article.get('stock_code') == code
                   and article.get('disclosure_kind') == kind]
        if not matched:
            failures.append(f'공시 미발견: {code} {kind} — {note}')
            continue
        if not any(article.get('stock_code') in routed_codes for article in matched):
            failures.append(f'DIRECT_EVENT 경로 미생성: {code} {kind} — {note}')
            continue
        print('PASS:', code, kind, note)
    bad_titles = [article.get('title') for article in articles
                  if any(word in str(article.get('report_name')) for word in
                         ('정정', '해지', '주주명부', '자기주식', '기업설명회'))]
    if bad_titles:
        failures.append('제외 대상 공시명이 섞임: ' + ', '.join(map(str, bad_titles)))
    print(json.dumps({'raw_rows': len(rows), 'selected': len(articles),
                      'events': len(events), 'direct_events': len(dotted),
                      'routed_codes': sorted(routed_codes), 'failures': failures},
                     ensure_ascii=False))
    if failures:
        print('REPLAY RESULT: FAIL')
        for failure in failures:
            print('  -', failure)
        return 1
    print('REPLAY RESULT: PASS')
    return 0


if __name__ == '__main__':
    sys.exit(main())
