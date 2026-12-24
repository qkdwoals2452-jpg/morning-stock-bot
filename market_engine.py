import math
from datetime import datetime, timedelta, time
from statistics import mean
from zoneinfo import ZoneInfo

import requests
from chart_engine import get_price_history

# 1단계 sector_radar_engine의 수급 파서·수집 헬퍼를 그대로 재사용한다(중복 구현 방지).
from sector_radar_engine import fetch_supply_trend, supply_for_date

HEADERS = {
    "User-Agent": "Mozilla/5.0"
}

# 직전 20거래일 평균 대비 배수(개편안 C 관측 필드)
RATIO_BASELINE_SESSIONS = 20


def to_float(value):
    try:
        return float(str(value).replace(",", "").replace("%", ""))
    except:
        return None


def to_int(value):
    try:
        return int(str(value).replace(",", ""))
    except:
        return None


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _bar_volume(row):
    return _finite(row.get("volume")) if isinstance(row, dict) else None


def _bar_trading_value(row):
    if not isinstance(row, dict):
        return None
    close, volume = _finite(row.get("close")), _finite(row.get("volume"))
    if close is None or volume is None:
        return None
    return close * volume


def _history_ratio(rows, value_getter, sessions=RATIO_BASELINE_SESSIONS):
    """당일 값 / 직전 N거래일 평균. 계산할 수 없으면 None."""
    if not isinstance(rows, list) or len(rows) < sessions + 1:
        return None
    today = value_getter(rows[-1])
    window = [value_getter(row) for row in rows[-sessions - 1:-1]]
    if today is None or any(value is None for value in window):
        return None
    base = mean(window)
    if base <= 0:
        return None
    return round(today / base, 2)


def _empty_supply_fields():
    return {"foreign_net": None, "institution_net": None, "individual_net": None,
            "supply_available": False}


def _supply_fields(code, trading_date, supply_fetcher=None):
    """네이버 trend 수급(외국인·기관·개인 순매수). 실패·미조회 시 None + supply_available=False."""
    fields = _empty_supply_fields()
    try:
        fetcher = supply_fetcher or fetch_supply_trend
        rows = fetcher(code) or []
        row = supply_for_date(rows, trading_date)
        if row is None:
            print("MARKET SUPPLY:", code, trading_date, "미조회")
            return fields
        return {
            "foreign_net": row.get("foreign_net"),
            "institution_net": row.get("institution_net"),
            "individual_net": row.get("individual_net"),
            "supply_available": True,
        }
    except Exception as exc:
        print("MARKET SUPPLY ERROR:", code, type(exc).__name__)
        return fields


def get_naver_market(code, *, price_cache=None, include_supply=False, supply_fetcher=None):
    """기존 호출 이름을 유지하며 차트와 같은 검증된 정규장 일봉을 사용한다.

    기존 키(change_rate, volume, trading_value, trading_date, trading_value_is_estimate,
    close_price, price_date, price_source)는 그대로 두고, 관측 필드만 덧붙인다:
    volume_ratio_20d, value_ratio_20d, foreign_net, institution_net, individual_net,
    supply_available. 수급은 include_supply=True일 때만 조회한다(기본 꺼짐 — 기존 호출·
    테스트의 네트워크 동작을 바꾸지 않기 위해서다). 계산 불가 시 None.
    """
    try:
        rows = get_price_history(code, cache=price_cache)
        if not rows:
            raise ValueError("완료된 거래일 데이터 없음")
        latest = rows[-1]
        volume = int(latest["volume"]) if latest.get("volume") is not None else None
        close = latest["close"]
        previous = rows[-2]["close"] if len(rows) >= 2 else None
        change_rate = round((close / previous - 1) * 100, 2) if close is not None and previous else None
        value = int(volume * close) if volume is not None and close is not None else None
        supply_fields = (_supply_fields(code, latest["date"], supply_fetcher)
                         if include_supply else _empty_supply_fields())
        print("MARKET VALUE:", code, "date:", latest["date"], "close:", close,
              "source:", latest["source"], "change_rate:", change_rate, "estimated:", value)
        return {
            "change_rate": change_rate, "volume": volume, "trading_value": value,
            "trading_date": latest["date"].replace("-", ""), "trading_value_is_estimate": True,
            "close_price": close, "price_date": latest["date"], "price_source": latest["source"],
            "volume_ratio_20d": _history_ratio(rows, _bar_volume),
            "value_ratio_20d": _history_ratio(rows, _bar_trading_value),
            **supply_fields,
        }
    except Exception as e:
        print("MARKET ERROR:", code, type(e).__name__)
        return {"change_rate": None, "volume": None, "trading_value": None,
                "trading_date": None, "trading_value_is_estimate": True,
                "close_price": None, "price_date": None, "price_source": None,
                "volume_ratio_20d": None, "value_ratio_20d": None,
                **_empty_supply_fields()}


def get_market_score(stock, *, price_cache=None, include_supply=False, supply_fetcher=None):
    code = stock["code"]

    market = get_naver_market(code, price_cache=price_cache, include_supply=include_supply,
                              supply_fetcher=supply_fetcher)

    score = 0
    memo = []

    change = market["change_rate"]
    value = market["trading_value"]

    if change is not None:
        if change >= 7:
            score += 20
            memo.append("급등 강세")
        elif change >= 5:
            score += 15
            memo.append("강한 상승")
        elif change >= 3:
            score += 10
            memo.append("상승 반응")
        elif change >= 1:
            score += 5
            memo.append("초기 반응")
        elif change <= -7:
            score -= 10
            memo.append("급락 주의")
        elif change <= -3:
            score -= 5
            memo.append("약세")

    if value is not None:
        if value >= 3000_0000_0000:
            score += 25
            memo.append("거래대금 폭발")
        elif value >= 1500_0000_0000:
            score += 20
            memo.append("거래대금 강함")
        elif value >= 500_0000_0000:
            score += 10
            memo.append("거래대금 양호")
        elif value >= 100_0000_0000:
            score += 5
            memo.append("거래대금 발생")
        else:
            score -= 3
            memo.append("거래대금 약함")

    if not memo:
        memo.append("시장 데이터 확인불가")

    return {
        "score": score,
        "memo": ", ".join(memo),
        "change_rate": change,
        "volume": market["volume"],
        "trading_value": value,
        "trading_date": market.get("trading_date"),
        "trading_value_is_estimate": market.get("trading_value_is_estimate", True),
        "close_price": market.get("close_price"), "price_date": market.get("price_date"),
        "price_source": market.get("price_source"),
        # 개편안 C 관측 필드 (점수·순위·원장에 영향 없음, score_effect=0)
        "volume_ratio_20d": market.get("volume_ratio_20d"),
        "value_ratio_20d": market.get("value_ratio_20d"),
        "foreign_net": market.get("foreign_net"),
        "institution_net": market.get("institution_net"),
        "individual_net": market.get("individual_net"),
        "supply_available": bool(market.get("supply_available")),
    }
