import json
import os
from pathlib import Path
from datetime import datetime, timedelta, timezone

import requests
import pandas as pd
import time
import io
import re
from theme_engine import expand_theme_words
from impact_engine import assess_company_event_relation
from company_identity_engine import COMPANY_ALIASES, has_company_mention

HEADERS = {
    "User-Agent": "Mozilla/5.0"
}

KRX_URL = "https://kind.krx.co.kr/corpgeneral/corpList.do?method=download"
# 마지막 성공 목록을 남겨 두고, KRX가 죽은 날에는 이 목록으로 계속 실행한다.
KRX_CACHE_ENV = 'ORION_KRX_CACHE_PATH'
KRX_CACHE_PATH = os.path.join("data", "krx_stocks.json")
KRX_CACHE_MAX_AGE = timedelta(days=7)
KRX_ATTEMPTS = 3
KRX_TIMEOUT = (5, 20)
KRX_BACKOFF = (2, 4)

_LAST_LOAD = {'source': 'unknown', 'degraded': None, 'attempts': 0,
              'error': None, 'cached_at': None, 'count': 0}


def last_load_status():
    """이번 프로세스의 마지막 KRX 목록 로드 결과(비밀값 없음)."""
    return dict(_LAST_LOAD)


def cache_path(path=None):
    return Path(path or os.environ.get(KRX_CACHE_ENV) or KRX_CACHE_PATH)


def _valid_stocks(stocks):
    if not isinstance(stocks, list) or not stocks:
        return False
    for row in stocks:
        if not isinstance(row, dict):
            return False
        if not str(row.get('name') or '').strip():
            return False
        if not re.fullmatch(r'[0-9A-Z]{6}', str(row.get('code') or '')):
            return False
        if not isinstance(row.get('sector'), str):
            return False
    return True


def load_cached_stocks(cache=None, now=None):
    """7일 이내의 마지막 성공 목록. 없거나 오래됐거나 형식이 깨졌으면 None."""
    try:
        payload = json.loads(cache_path(cache).read_text())
        saved = datetime.fromisoformat(str(payload['saved_at']))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if saved.tzinfo is None:
        saved = saved.replace(tzinfo=timezone.utc)
    age = (now or datetime.now(timezone.utc)) - saved
    # 미래 시각은 시계 오류로 보고 신뢰하지 않는다(하루 이내 오차만 허용).
    if age > KRX_CACHE_MAX_AGE or age < -timedelta(days=1):
        return None
    stocks = payload.get('stocks')
    return stocks if _valid_stocks(stocks) else None


def save_cached_stocks(stocks, cache=None, now=None):
    """캐시 저장 실패가 실행을 막지 않는다."""
    if not _valid_stocks(stocks):
        return False
    path = cache_path(cache)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(
            {'saved_at': (now or datetime.now(timezone.utc)).isoformat(),
             'source': 'kind.krx.co.kr', 'stocks': stocks}, ensure_ascii=False))
        temporary.replace(path)
        return True
    except OSError:
        return False


def _fetch_krx_stocks(url=KRX_URL):
    res = None
    try:
        res = requests.get(url, headers=HEADERS, timeout=KRX_TIMEOUT)
        res.raise_for_status()
        res.encoding = "euc-kr"
        tables = pd.read_html(io.StringIO(res.text), header=0, flavor="lxml",
                              converters={"종목코드": str})
        df = next((frame for frame in tables if
                   {"회사명", "종목코드", "업종"}.issubset(frame.columns)), None)
        if df is None or df.empty:
            raise ValueError("invalid stock table")
        stocks = []
        codes = set()
        for _, row in df.iterrows():
            name = row["회사명"]
            code = str(row["종목코드"]).strip()
            if re.fullmatch(r"[0-9]{1,6}", code):
                code = code.zfill(6)
            if (pd.isna(name) or not str(name).strip()
                    or not re.fullmatch(r"[0-9A-Z]{6}", code) or code in codes):
                raise ValueError("invalid stock row")
            codes.add(code)
            sector = row["업종"]
            stocks.append({"name": str(name).strip(), "code": code,
                           "sector": "" if pd.isna(sector) else str(sector).strip()})
        return stocks
    finally:
        if res is not None:
            res.close()


def load_korean_stocks(cache=None, now=None):
    """KRX 목록. 실패해도 예외로 실행을 끝내지 않는다.

    순서: 공식 목록 3회(2·4초 백오프) → `data/krx_stocks.json` 캐시(7일 이내)
    → 빈 목록(종목 검증 생략 모드). 마지막 결과는 `last_load_status()`에 남는다.
    """
    now = now or datetime.now(timezone.utc)
    last_error = "unknown"
    first_snapshot = None
    for attempt in range(1, KRX_ATTEMPTS + 1):
        try:
            stocks = _fetch_krx_stocks()
            if first_snapshot is not None:
                # Only backfill the same issuer; a retry may reflect a listing change.
                refreshed = {(row["code"], row["name"]): row["sector"] for row in stocks}
                for row in first_snapshot:
                    if not row["sector"]:
                        row["sector"] = refreshed.get((row["code"], row["name"]), "")
                stocks = first_snapshot
            elif any(not row["sector"] for row in stocks):
                first_snapshot = stocks
                print("KRX 업종 누락: 공식 목록 재조회")
                if attempt < KRX_ATTEMPTS:
                    time.sleep(KRX_BACKOFF[min(attempt - 1, len(KRX_BACKOFF) - 1)])
                    continue
            print("KRX 종목 수:", len(stocks))
            save_cached_stocks(stocks, cache, now)
            _LAST_LOAD.update(source='live', degraded=None, attempts=attempt,
                              error=None, cached_at=None, count=len(stocks))
            return stocks
        except (requests.RequestException, ValueError, KeyError) as exc:
            # 요청 URL이나 응답 본문 대신 오류 종류만 기록한다.
            last_error = type(exc).__name__
            print(f"KRX 목록 조회 실패: 시도 {attempt}/{KRX_ATTEMPTS} | 사유={last_error}")
        if attempt < KRX_ATTEMPTS:
            time.sleep(KRX_BACKOFF[min(attempt - 1, len(KRX_BACKOFF) - 1)])
    if first_snapshot is not None:
        print("KRX 종목 수:", len(first_snapshot), "(업종 일부 누락)")
        save_cached_stocks(first_snapshot, cache, now)
        _LAST_LOAD.update(source='partial_live', degraded=None, attempts=KRX_ATTEMPTS,
                          error=last_error, cached_at=None, count=len(first_snapshot))
        return first_snapshot
    cached = load_cached_stocks(cache, now)
    if cached:
        saved_at = None
        try:
            saved_at = json.loads(cache_path(cache).read_text()).get('saved_at')
        except (OSError, ValueError):
            saved_at = None
        print("KRX 목록 캐시 폴백:", len(cached), "종목 | 저장:", saved_at,
              "| 사유=", last_error)
        _LAST_LOAD.update(source='cache', degraded='krx_unavailable',
                          attempts=KRX_ATTEMPTS, error=last_error,
                          cached_at=saved_at, count=len(cached))
        return cached
    print("KRX 목록·캐시 없음 → 이번 실행은 종목 검증 생략 | 사유=", last_error)
    _LAST_LOAD.update(source='none', degraded='krx_unavailable',
                      attempts=KRX_ATTEMPTS, error=last_error,
                      cached_at=None, count=0)
    return []


def search_naver_related(theme_name, stocks):
    found = {}

    queries = [
        f"{theme_name} 관련주",
        f"{theme_name} 수혜주",
        f"{theme_name} 대장주",
        f"{theme_name} 테마주",
    ]

    for query in queries:
        try:
            res = requests.get(
                "https://search.naver.com/search.naver",
                params={"query": query},
                headers=HEADERS,
                timeout=5
            )

            text = res.text

            for stock in stocks:
                name = stock["name"]

                if name and name in text:
                    found.setdefault(name, 0)
                    found[name] += 5

            time.sleep(0.1)

        except Exception:
            pass

    return found



def _has_company_mention(name, text, code=None):
    # 하이브리드의 '하이브'처럼 다른 단어의 일부는 기업 언급이 아니다.
    # 한국어 조사는 허용하되 조사 뒤에도 단어 경계를 요구한다.
    return has_company_mention(name, text, code)


def select_analysis_themes(themes, stocks, news, limit):
    """사건 점수 순서를 유지하되 국내 직접 후보가 있는 분야를 먼저 검증한다."""
    return sorted(themes, key=lambda theme: bool(find_direct_mentions(theme, stocks, news)),
                  reverse=True)[:limit]


def build_analysis_routes(events, themes, stocks, news, limit):
    """분야 경로에서 빠진 국내 사건 당사자를 사건별로 직접 분석한다."""
    from company_verify_engine import THEME_VERIFY_WORDS

    selected = select_analysis_themes(themes, stocks, news, limit)
    direct_routes = []
    seen = set()
    for event in events:
        if event.get('event_score', 0) < 70:
            continue
        articles = event.get('articles', [])
        mentions = find_direct_mentions({'articles': articles}, stocks, news)
        for stock in stocks:
            if stock['name'] not in mentions:
                continue
            code = stock.get('code', '')
            if not re.fullmatch(r'[0-9]{6}', code):
                continue
            # 업종이나 회사명만으로 사건 당사자 자격을 만들지 않는다.
            relevant = [article for article in articles
                        if assess_company_event_relation(stock, [article])['pass']]
            if not relevant:
                continue
            represented = any(
                THEME_VERIFY_WORDS.get(theme['name'])
                and any(article in theme.get('articles', []) for article in relevant)
                and stock['name'] in find_direct_mentions(theme, [stock], news)
                for theme in selected)
            if represented:
                continue
            key = (code, event.get('event_key') or tuple(
                article.get('link') or article.get('title', '') for article in relevant))
            if key in seen:
                continue
            seen.add(key)
            route = {
                'name': '기업 직접사건', 'analysis_route': 'DIRECT_EVENT',
                'candidate_codes': [code], 'articles': relevant,
                'score': event['event_score'], 'event_score': event['event_score'],
                'frequency_score': 0,
                'event_keys': [event['event_key']] if event.get('event_key') else [],
                'reason': '기사에 확인된 국내 상장사 직접사건 검증',
            }
            print('국내 직접사건 분석 연결:', stock['name'], code,
                  '사건:', event.get('event_key', ''), '점수:', event['event_score'])
            direct_routes.append(route)
    # 표시 테마 개수 제한으로 확인된 직접 사건 당사자를 버리지 않는다.
    return direct_routes + selected


def find_direct_mentions(theme, stocks, news):
    found = {}

    articles = theme.get("articles", [])

    text_parts = []

    for article in articles:
        text_parts.append(article.get("title", ""))
        text_parts.append(article.get("summary", ""))
        text_parts.append(article.get("description", ""))

    text = " ".join(text_parts)

    # 기존 약칭 탐색은 유지하되 분석 경로는 실제 KRX 행이 있어야 생성한다.
    for official_name, aliases in COMPANY_ALIASES.items():
        if any(_has_company_mention(alias, text) for alias in aliases):
            found[official_name] = 100

    # =====================================================
    # ORION COMPANY ALIAS MAP
    # 언론에서 자주 사용하는 회사 약칭 → KRX 정식 회사명
    # =====================================================
    # =====================================================
    # 2. KRX 정식 회사명 매칭
    #
    # 긴 회사명을 먼저 찾는다.
    # 이미 더 긴 회사명 안에서 발견된 짧은 회사명은 제외한다.
    #
    # 예:
    # SK하이닉스 → SK 제외
    # SK하이닉스 → 이닉스 제외
    # =====================================================

    matched_names = []

    sorted_stocks = sorted(
        stocks,
        key=lambda x: len(x.get("name", "")),
        reverse=True
    )

    for stock in sorted_stocks:
        name = stock.get("name", "").strip()

        if not name:
            continue

        if not _has_company_mention(name, text, stock.get('code')):
            continue

        # 두 글자 이름도 확정 사건의 당사자 근거가 있으면 허용한다.
        # 원익을 원익IPS의 일부로 찾거나 SK를 SK하이닉스로 오인하지 않는다.
        if len(name) <= 2 or re.fullmatch(r'[A-Za-z][A-Za-z0-9& .-]*', name):
            if assess_company_event_relation(stock, articles)["pass"]:
                found[name] = 100
            continue

        # 이미 발견한 더 긴 회사명의 일부라면 제외
        is_substring = False

        for matched_name in matched_names:
            if name != matched_name and name in matched_name:
                is_substring = True
                break

        if is_substring:
            continue

        found[name] = 100
        matched_names.append(name)

    return found   
def find_sector_match(theme_name, stocks):
    found = {}
    words = expand_theme_words(theme_name)

    for stock in stocks:
        name = stock["name"]
        sector = stock.get("sector", "")

        score = 0

        for word in words:
            if not word:
                continue

            if word in name:
                score += 5

            if word in sector:
                score += 5

        lower_words = [w.lower() for w in words]

        if any(w in lower_words for w in ["ai", "gpu", "hbm", "semiconductor"]):
            if any(x in sector for x in ["반도체", "전자", "전기", "기계"]):
                score += 2

           
        if any(w in lower_words for w in ["data center", "datacenter", "power demand", "electricity demand", "grid", "transformer"]):
           if any(x in sector for x in ["전기", "전자", "기계", "건설", "전력", "에너지"]):
               score += 15

        if any(w in lower_words for w in ["nuclear", "smr"]):
            if any(x in sector for x in ["전기", "기계", "건설", "엔지니어링"]):
                score += 2

        if score > 0:
            found[name] = score

    return found


def merge_scores(stocks, score_maps):
    stock_map = {s["name"]: s for s in stocks}
    merged = {}

    for score_map in score_maps:
        if not score_map:
            continue

        for name, score in score_map.items():
            if name not in stock_map:
                continue

            merged.setdefault(name, 0)
            merged[name] += score

    candidates = []

    for name, score in merged.items():
        stock = stock_map[name].copy()
        stock["relation_score"] = score
        candidates.append(stock)

    candidates = sorted(
        candidates,
        key=lambda x: x["relation_score"],
        reverse=True
    )

    return candidates[:50]
    
def find_related_stocks(theme, stocks, news):
    theme_name = theme["name"]

    # =====================================================
    # ORION DIRECT RELATION CANDIDATE GATE
    # 기사에 실제로 등장한 한국 상장사만 1차 후보 허용
    # =====================================================

    direct = find_direct_mentions(
        theme,
        stocks,
        news
    )

    candidates = merge_scores(
        stocks,
        [direct]
    )

    print(
        "직접 언급 후보 수:",
        theme_name,
        len(candidates)
    )

    if candidates:
        print(
            "직접 언급 후보:",
            [
                stock["name"]
                for stock in candidates[:20]
            ]
        )

    return candidates
