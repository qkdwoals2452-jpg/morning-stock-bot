"""OpenDART 주요 공시(수주·실적·시설투자)를 ORION 뉴스 입력으로 바꾸는 스캐너.

흐름: OpenDART list.json → 엄선 3대 공시 → 기존 news 기사 dict로 정규화
      → main.py 국내 뉴스 입력 합류 → build_events → DIRECT_EVENT 정밀검증.

엄선 대상(돈의 흐름에 직결되는 공시만):
- CONTRACT : 단일판매ㆍ공급계약체결(자율공시 포함)
- EARNINGS : 영업(잠정)실적(공정공시), 매출액또는손익구조 변동
- CAPEX    : 신규시설투자등
기재정정·해지·취소·철회·중단 공시와 주주명부폐쇄·자기주식·IR·주가 관련
안내 공시는 분류 단계에서 버린다.

원칙:
- 이 모듈은 점수를 만들지 않는다(score_effect=0). 사건 판정·재무·차트·수급·
  초대형주 제외 같은 기존 하드 게이트는 main.py와 기존 엔진이 그대로 수행한다.
- 상장사 매핑은 OpenDART의 corp_cls(Y·K)·6자리 stock_code를 data/krx_stocks.json과
  corp_code.csv로 교차 확인한다. 스팩·리츠·초대형주(005930·000660·034730·402340)는
  해석 단계에서 제외한다.
- API 키 없음·네트워크 오류·타임아웃·API 오류는 빈 목록으로 돌려 기존 실행을
  절대 깨지 않는다(fail-safe). 예외 문자열·요청 URL에 섞인 키는 로그에 남기지 않는다.
"""
import csv
from collections import Counter
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import requests

DART_LIST_URL = 'https://opendart.fss.or.kr/api/list.json'
DART_VIEWER_URL = 'https://dart.fss.or.kr/dsaf001/main.do?rcpNo='
ALLOWED_CORP_CLS = ('Y', 'K')
EXCLUDED_LARGE_CAPS = frozenset({'005930', '000660', '034730', '402340'})
TIMEOUT = (5, 15)
PAGE_COUNT = 100
MAX_PAGES = 20
KRX_INDEX_PATH = os.path.join('data', 'krx_stocks.json')
CORP_CSV_PATH = 'corp_code.csv'
ENABLED_ENV = 'ORION_DART_DISCLOSURES'
KST = ZoneInfo('Asia/Seoul')
SCORE_EFFECT = 0

# DART 공시명의 가운뎃점 표기 혼재(ㆍ·・• 등)와 공백을 제거한 비교용 문자열을 만든다.
_DOT_CHARS = '\u318d\u00b7\u30fb\u2022\u2219\u22c5\u2027\uff65\u2024'
_EXCLUDE_WORDS = ('정정', '해지', '취소', '철회', '중단', '해제', '포기', '취하')
_TRAILING_DATE = re.compile(
    r'\s*[\(\[]?\s*\d{4}[.\-/]\s?\d{1,2}[.\-/]\s?\d{1,2}\s*[\)\]]?\s*$')

DART_EVENT_REASONS = {
    'CONTRACT': 'DART 공시 원문(단일판매ㆍ공급계약체결) 확인',
    'EARNINGS': 'DART 공시 원문(영업(잠정)실적·매출액또는손익구조 변동) 확인',
    'CAPEX': 'DART 공시 원문(신규시설투자등) 확인',
}


def _compact_report_name(report_nm):
    text = str(report_nm or '')
    text = re.sub('[' + re.escape(_DOT_CHARS) + ']', '', text)
    text = re.sub(r'[\s()\[\]{}]', '', text)
    return text


def classify_disclosure(report_nm):
    """DART 공시명 → 'CONTRACT' | 'EARNINGS' | 'CAPEX' 또는 None(제외).

    기재정정·해지·취소·철회·중단 공시는 먼저 걸러 신규 사건으로 쓰지 않는다.
    """
    raw = str(report_nm or '')
    if not raw.strip():
        return None
    compact = _compact_report_name(raw)
    if any(word in compact for word in _EXCLUDE_WORDS):
        return None
    if '단일판매' in compact and '공급계약체결' in compact:
        return 'CONTRACT'
    if '영업잠정실적' in compact or '매출액또는손익구조' in compact:
        return 'EARNINGS'
    if compact.startswith('신규시설투자'):
        return 'CAPEX'
    return None


def display_report_name(report_nm):
    """기사 제목에 쓸 공시명. 끝에 붙은 접수 날짜 꼬리표만 정리한다."""
    text = re.sub(r'\s+', ' ', str(report_nm or '')).strip()
    cleaned = _TRAILING_DATE.sub('', text).strip()
    return cleaned or text


def dart_disclosures_enabled(value=None):
    """환경변수 ORION_DART_DISCLOSURES(기본 '1') 해석."""
    if value is None:
        value = os.environ.get(ENABLED_ENV, '1')
    return str(value).strip().lower() not in ('0', 'false', 'no', 'off')


def _to_date(value, fallback=None):
    if value is None:
        return fallback
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ('%Y%m%d', '%Y-%m-%d'):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return fallback


def _previous_business_day(day):
    cursor = day - timedelta(days=1)
    while cursor.weekday() >= 5:
        cursor -= timedelta(days=1)
    return cursor


def default_window(today=None):
    """전일 영업일 ~ 당일(KST). 아침 실행이 전날 장 마감 후·당일 장 시작 전 공시를 본다."""
    end = _to_date(today) or datetime.now(KST).date()
    return _previous_business_day(end), end


def _resolve_api_key(api_key=None):
    if api_key is not None:
        return str(api_key).strip()
    for name in ('ORION_DART_API_KEY', 'DART_API_KEY'):
        value = (os.environ.get(name) or '').strip()
        if value:
            return value
    try:
        from config import DART_API_KEY
        return str(DART_API_KEY or '').strip()
    except Exception:
        return ''


def fetch_dart_rows(bgn_de=None, end_de=None, api_key=None, today=None,
                    max_pages=MAX_PAGES, corp_code=None, status=None):
    """OpenDART list.json에서 유가증권(Y)·코스닥(K) 공시 원시 행을 모은다.

    corp_code(8자리)를 주면 그 회사의 공시만 조회한다(리플레이·검증용).
    실패해도 예외를 던지지 않고 그때까지 모은 행(없으면 [])을 돌려준다.
    status dict를 주면 {'ok', 'calls', 'failures', 'rows'} 진단을 채운다(감시 워처가
    '공시 없음'과 '조회 실패'를 구분하는 데 쓴다).
    """
    diagnostics = status if isinstance(status, dict) else {}
    diagnostics.update({'ok': False, 'calls': 0, 'failures': 0, 'rows': 0})
    key = _resolve_api_key(api_key)
    if not key:
        print('DART 공시 스캔 생략: API 키 없음')
        return []
    corp_code = str(corp_code or '').strip()
    if corp_code and not re.fullmatch(r'[0-9]{8}', corp_code):
        print('DART 공시 스캔 생략: 잘못된 corp_code')
        return []
    window_start, window_end = default_window(today)
    end = _to_date(end_de, window_end)
    begin = _to_date(bgn_de, _previous_business_day(end))
    if begin > end:
        begin = end
    targets = (corp_code,) if corp_code else ALLOWED_CORP_CLS
    print('DART 공시 스캔 기간: %s~%s (%s)' % (
        begin.strftime('%Y%m%d'), end.strftime('%Y%m%d'),
        'corp_code ' + corp_code if corp_code else '유가증권·코스닥'))
    rows = []
    for corp_cls in targets:
        page = 1
        while page <= max_pages:
            params = {
                'crtfc_key': key,
                'bgn_de': begin.strftime('%Y%m%d'),
                'end_de': end.strftime('%Y%m%d'),
                'page_no': page,
                'page_count': PAGE_COUNT,
            }
            if corp_code:
                params['corp_code'] = corp_code
            else:
                params['corp_cls'] = corp_cls
            try:
                response = requests.get(DART_LIST_URL, params=params, timeout=TIMEOUT)
                diagnostics['calls'] = diagnostics.get('calls', 0) + 1
                response.raise_for_status()
                payload = response.json()
            except Exception as exc:
                # 예외 메시지에는 API 키가 든 요청 URL이 섞일 수 있어 유형만 남긴다.
                diagnostics['failures'] = diagnostics.get('failures', 0) + 1
                print('DART 공시 목록 조회 실패(%s, page %d): %s' % (
                    corp_cls, page, type(exc).__name__))
                break
            if not isinstance(payload, dict):
                diagnostics['failures'] = diagnostics.get('failures', 0) + 1
                print('DART 공시 목록 응답 형식 오류(%s)' % corp_cls)
                break
            status_code = str(payload.get('status', ''))
            if status_code == '013':  # 조회 결과 없음
                break
            if status_code != '000':
                diagnostics['failures'] = diagnostics.get('failures', 0) + 1
                message = re.sub(r'\s+', ' ', str(payload.get('message') or ''))[:120]
                print('DART 공시 목록 API 오류(%s): status=%s message=%s' % (
                    corp_cls, status_code, message))
                break
            batch = payload.get('list') or []
            if not isinstance(batch, list) or not batch:
                break
            rows.extend(row for row in batch if isinstance(row, dict))
            try:
                total_page = int(payload.get('total_page') or 1)
            except (TypeError, ValueError):
                total_page = 1
            if page >= total_page:
                break
            page += 1
        else:
            print('DART 공시 목록 페이지 상한(%d) 도달: %s' % (max_pages, corp_cls))
    diagnostics.update({'ok': bool(diagnostics.get('calls')) and not diagnostics.get('failures'),
                        'rows': len(rows)})
    print('DART 공시 원시 목록:', len(rows))
    return rows


def load_stock_index(path=None):
    """data/krx_stocks.json → {6자리 코드: {'name','sector'}}. 읽기 실패는 None."""
    path = path or KRX_INDEX_PATH
    try:
        payload = json.loads(Path(path).read_text(encoding='utf-8'))
        stocks = payload.get('stocks') if isinstance(payload, dict) else payload
        index = {}
        for stock in stocks or []:
            if not isinstance(stock, dict):
                continue
            code = str(stock.get('code') or '').strip()
            name = str(stock.get('name') or '').strip()
            if re.fullmatch(r'[0-9]{6}', code) and name:
                index[code] = {'name': name,
                               'sector': str(stock.get('sector') or '').strip()}
        return index
    except (OSError, ValueError, TypeError):
        return None


def load_corp_csv(path=None):
    """corp_code.csv → stock_code↔corp_code 교차 확인표. 읽기 실패는 None."""
    path = path or CORP_CSV_PATH
    by_stock, by_corp, names = {}, {}, {}
    try:
        with open(path, encoding='utf-8-sig', newline='') as handle:
            for row in csv.DictReader(handle):
                stock = str(row.get('stock_code') or '').strip()
                corp = str(row.get('corp_code') or '').strip()
                if (not re.fullmatch(r'[0-9A-Z]{6}', stock)
                        or not re.fullmatch(r'[0-9]{8}', corp)):
                    continue
                by_stock[stock] = corp
                by_corp[corp] = stock
                names[stock] = str(row.get('corp_name') or '').strip()
    except (OSError, UnicodeError, csv.Error):
        return None
    return {'by_stock': by_stock, 'by_corp': by_corp, 'names': names}


def resolve_listing(row, stock_index=None, corp_index=None):
    """공시 행 → (상장사 정보 dict, 제외 사유). 상장사가 아니면 (None, 사유)."""
    corp_cls = str(row.get('corp_cls') or '').strip().upper()
    if corp_cls and corp_cls not in ALLOWED_CORP_CLS:
        return None, 'unlisted_class'
    corp_code = str(row.get('corp_code') or '').strip()
    code = str(row.get('stock_code') or '').strip()
    if not re.fullmatch(r'[0-9]{6}', code) and corp_index is not None:
        # stock_code가 비어 있을 때만 corp_code.csv의 매핑으로 보완한다.
        code = corp_index.get('by_corp', {}).get(corp_code, '')
    if not re.fullmatch(r'[0-9]{6}', code):
        return None, 'unlisted'
    if corp_index is not None and corp_index.get('by_stock', {}).get(code) != corp_code:
        return None, 'corp_code_mismatch'
    dart_name = str(row.get('corp_name') or '').strip()
    if stock_index is not None:
        entry = stock_index.get(code)
        if not entry:
            return None, 'not_in_krx_index'
        name, sector = entry['name'], entry['sector']
    else:
        name, sector = dart_name, ''
    if not name:
        return None, 'missing_name'
    if code in EXCLUDED_LARGE_CAPS:
        return None, 'large_cap'
    upper = name.upper()
    if '스팩' in name or '기업인수목적' in name or 'SPAC' in upper:
        return None, 'spac'
    if '리츠' in name or 'REIT' in upper or '부동산투자회사' in name:
        return None, 'reit'
    return {'code': code, 'name': name, 'sector': sector,
            'corp_code': corp_code, 'corp_name': dart_name or name}, ''


def make_news_article(row, kind, listing):
    """DART 공시 행을 기존 news 기사 dict로 정규화한다(점수 생성 없음)."""
    rcept_no = re.sub(r'\D', '', str(row.get('rcept_no') or ''))
    day = _to_date(row.get('rcept_dt'))
    date_text = day.strftime('%Y-%m-%d') if day else ''
    report_name = str(row.get('report_nm') or '').strip()
    report = display_report_name(report_name)
    submitter = str(row.get('flr_nm') or '').strip()
    summary_parts = ['DART 공시 원문: %s.' % report]
    if rcept_no:
        summary_parts.append('접수번호 %s.' % rcept_no)
    if date_text:
        summary_parts.append('접수일 %s.' % date_text)
    if submitter:
        summary_parts.append('제출인 %s.' % submitter)
    return {
        'title': '%s, %s' % (listing['name'], report),
        'summary': ' '.join(summary_parts),
        'source': 'DART',
        'market': 'KR',
        'link': (DART_VIEWER_URL + rcept_no) if rcept_no else '',
        'published': date_text,
        'published_at': (date_text + 'T00:00:00+09:00') if date_text else '',
        'corp_code': listing['corp_code'],
        'stock_code': listing['code'],
        'corp_name': listing['corp_name'],
        'rcept_no': rcept_no,
        'report_name': report_name,
        'disclosure_kind': kind,
        'score_effect': SCORE_EFFECT,
    }


def collect_disclosures(bgn_de=None, end_de=None, api_key=None, today=None,
                        stock_index=None, corp_index=None, rows=None, corp_code=None):
    """OpenDART 주요 공시 → 정규화된 news 기사 목록. 실패 시 빈 목록."""
    if rows is None:
        rows = fetch_dart_rows(bgn_de=bgn_de, end_de=end_de, api_key=api_key,
                               today=today, corp_code=corp_code)
    if not rows:
        return []
    if stock_index is None:
        stock_index = load_stock_index()
    if corp_index is None:
        corp_index = load_corp_csv()
    counts = Counter()
    seen_receipts = set()
    articles = []
    for row in rows:
        kind = classify_disclosure(row.get('report_nm'))
        if not kind:
            counts['not_selected'] += 1
            continue
        listing, reason = resolve_listing(row, stock_index, corp_index)
        if not listing:
            counts['excluded_' + reason] += 1
            continue
        receipt = re.sub(r'\D', '', str(row.get('rcept_no') or ''))
        if not receipt or receipt in seen_receipts:
            counts['duplicate_or_invalid'] += 1
            continue
        seen_receipts.add(receipt)
        articles.append(make_news_article(row, kind, listing))
        counts[kind] += 1
    print('DART 공시 선별: %s / 원시 %d건' % (dict(counts), len(rows)))
    for article in articles:
        print('DART 공시 채택:', article['disclosure_kind'], article['stock_code'],
              article['title'], article['link'])
    return articles


def merge_dart_disclosures(news, articles=None, **kwargs):
    """기존 뉴스 목록에 DART 공시 기사를 링크·접수번호 중복 없이 합친다."""
    news = list(news or [])
    if articles is None:
        articles = collect_disclosures(**kwargs)
    seen_links = {str(article.get('link') or '').strip()
                  for article in news if isinstance(article, dict)}
    seen_receipts = set()
    for article in news:
        if not isinstance(article, dict):
            continue
        match = re.search(r'rcpNo=(\d{14})', str(article.get('link') or ''))
        if match:
            seen_receipts.add(match.group(1))
    merged = []
    for article in articles or []:
        if not isinstance(article, dict):
            continue
        link = str(article.get('link') or '').strip()
        receipt = str(article.get('rcept_no') or '')
        if (link and link in seen_links) or (receipt and receipt in seen_receipts):
            continue
        if link:
            seen_links.add(link)
        if receipt:
            seen_receipts.add(receipt)
        merged.append(article)
    return news + merged


def dart_disclosure_event_type(article):
    """understand_event가 DART 원문 공시를 확정 사건으로 인정할 때 쓰는 판별.

    source가 'DART'이고 report_name이 엄선 3대 공시로 분류될 때만 유형을 돌려준다.
    기사 제목·요약의 일반 키워드 규칙과 섞지 않으며, 선언된 disclosure_kind가
    공시명 재분류 결과와 다르면 인정하지 않는다.
    """
    if not isinstance(article, dict):
        return None
    if str(article.get('source') or '').strip().upper() != 'DART':
        return None
    kind = classify_disclosure(article.get('report_name') or article.get('report_nm') or '')
    if not kind:
        return None
    declared = str(article.get('disclosure_kind') or '').strip().upper()
    if declared and declared != kind:
        return None
    return kind
