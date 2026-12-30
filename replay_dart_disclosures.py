"""DART 주요 공시 스캐너 리플레이 검증 (읽기 전용 · 발송·이력 변경 없음).

실제 OpenDART list.json을 날짜별(유가증권 Y·코스닥 K)로 조회해
  collect_disclosures → build_events → build_analysis_routes(DIRECT_EVENT)
까지 기존 엔진 그대로 태우고, 2026-11~12 실제 공시 예시가 잡히는지 확인한다.
(SNT에너지 잠정실적 공시는 2026-11-02, 나머지 수주·시설투자는 2026-12.)

corp_code.csv 없이 동작한다(list.json의 stock_code를 data/krx_stocks.json과 대조).

예시:
  python replay_dart_disclosures.py
  python replay_dart_disclosures.py --dates 20261230,20261228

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

# 2026-12 실제 공시가 접수된 날짜(주말 제외) + SNT에너지 잠정실적 11-02.
DEFAULT_DATES = '20261230,20261228,20261223,20261222,20261218,20261102'
TARGET_CODES = ('272210', '064350', '100840', '323280', '353200')
# 2026-12 실제 공시 예시(종목코드, 기대 유형, 메모).
EXPECTED = [
    ('272210', 'CONTRACT', '한화시스템 K1E2전차 포수조준경 양산 1,491억 (12-30)'),
    ('064350', 'CONTRACT', '현대로템 K2전차 4차 양산 3,729억 (12-28)'),
    ('100840', 'CONTRACT', 'SNT에너지 용인 열병합 HRSG·복수기 1,173억 (12-28)'),
    ('323280', 'CONTRACT', '태성 PCB 부품 생산라인 137억·SOCAMM HDI WET 133억 (12-22·23)'),
    ('353200', 'CAPEX', '대덕전자 신규시설투자 5,040억 (12-18)'),
    ('100840', 'EARNINGS', 'SNT에너지 연결 영업(잠정)실적(공정공시) (11-02)'),
]


def fetch_rows_for_dates(dates, api_key=None):
    rows = []
    for day in dates:
        if not re.fullmatch(r'[0-9]{8}', day):
            print('잘못된 날짜 형식 무시:', day)
            continue
        fetched = scanner.fetch_dart_rows(bgn_de=day, end_de=day, api_key=api_key)
        print('DART 조회:', day, '→', len(fetched), '건')
        rows.extend(fetched)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dates', default=DEFAULT_DATES, help='쉼표로 구분한 YYYYMMDD 공시일')
    parser.add_argument('--api-key', default=None, help='기본값: ORION_DART_API_KEY/DART_API_KEY')
    args = parser.parse_args(argv)

    dates = [day.strip() for day in args.dates.split(',') if day.strip()]
    stock_index = scanner.load_stock_index() or {}
    corp_index = scanner.load_corp_csv()
    rows = fetch_rows_for_dates(dates, api_key=args.api_key)
    articles = scanner.collect_disclosures(rows=rows, stock_index=stock_index,
                                           corp_index=corp_index)
    # 리플레이 검증 대상 5종목만 후보 종목으로 넘긴다(전체 KRX 2,700여 종목을 모두 태우면
    # 검증이 불필요하게 느려진다). 다른 종목의 공시도 엄선·사건 판정까지는 거친다.
    stocks = [{'name': stock_index[code]['name'], 'code': code,
               'sector': stock_index[code]['sector']}
              for code in TARGET_CODES if code in stock_index]
    events = build_events([dict(article) for article in articles])
    routes = build_analysis_routes(events, [], stocks, [], max(len(stocks), 3))
    dotted = [route for route in routes if route.get('analysis_route') == 'DIRECT_EVENT']
    routed_codes = {code for route in dotted for code in route['candidate_codes']}

    event_by_link = {}
    for event in events:
        for article in event.get('articles', []):
            event_by_link[article.get('link')] = event

    print('\n===== DART 공시 리플레이 결과 =====')
    print('조회일:', ','.join(dates))
    print('원시 행:', len(rows), '| 엄선 공시:', len(articles), '| 사건:', len(events),
          '| DIRECT_EVENT 경로:', len(dotted))
    target_articles = [article for article in articles
                       if article.get('stock_code') in TARGET_CODES]
    for article in target_articles:
        event = event_by_link.get(article.get('link')) or {}
        code = article.get('stock_code')
        route_ok = code in routed_codes
        print('-', article.get('published'), article.get('disclosure_kind'), code,
              article.get('title'), '| 사건점수:', event.get('event_score'),
              '| 유형:', event.get('event_type'), '| DIRECT_EVENT:', route_ok,
              '|', event.get('evidence_strength'))
    print('대상 종목 외 엄선 공시:', len(articles) - len(target_articles), '건')
    for route in dotted:
        if set(route.get('candidate_codes', [])) <= set(TARGET_CODES):
            print('  DIRECT_EVENT route:', route.get('candidate_codes'),
                  '사건점수', route.get('event_score'), '기사수', len(route.get('articles', [])))

    failures = []
    for code, kind, note in EXPECTED:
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
                      'target_codes_routed': sorted(set(TARGET_CODES) & routed_codes),
                      'failures': failures}, ensure_ascii=False))
    if failures:
        print('REPLAY RESULT: FAIL')
        for failure in failures:
            print('  -', failure)
        return 1
    print('REPLAY RESULT: PASS')
    return 0


if __name__ == '__main__':
    sys.exit(main())
