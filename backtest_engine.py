import os
import json
import requests
import math
import copy
from datetime import datetime, date, timedelta, time
from zoneinfo import ZoneInfo
from performance_validation_engine import completed_performance
from chart_engine import get_price_history

BACKTEST_FILE = "orion_backtest.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0"
}

# 새 추천 기록의 가격 기준 스키마 표식. 이 표식이 없는 과거 기록은
# start_price(전일 종가) 기준의 기존 계산을 그대로 유지한다.
ENTRY_PRICE_SCHEMA = "executable_v2"
LIVE_QUOTE_SOURCE = "NAVER_POLLING_REALTIME"
LIVE_QUOTE_URL = "https://polling.finance.naver.com/api/realtime/domestic/stock/{code}"
NEXT_OPEN_SOURCE = "YAHOO_REGULAR_OPEN"
MARKET_OPEN = time(9, 0)
MARKET_CLOSE = time(15, 30)


def to_float(value):
    """쉼표, %, 문자열이 포함된 숫자를 float로 변환한다."""
    if value is None:
        return None

    try:
        cleaned = str(value).replace(",", "").replace("%", "").strip()
        number = float(cleaned)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def normalize_code(code):
    """종목코드를 항상 6자리 문자열로 맞춘다."""
    return str(code or "").strip().zfill(6)


def get_current_quote(code, *, price_cache=None):
    """정규장 종가와 실제 거래일을 함께 가져온다."""
    code = normalize_code(code)
    try:
        rows = get_price_history(code, cache=price_cache)
        if rows:
            latest = rows[-1]
            return {"price": latest["close"], "date": latest["date"], "source": latest["source"]}
    except Exception as e:
        print("정규장 종가 조회 실패:", code, type(e).__name__)
    return None


def get_current_price(code):
    """가격만 필요한 기존 호출용 래퍼."""
    quote = get_current_quote(code)
    return quote["price"] if quote else None


def _valid_price(value):
    if isinstance(value, bool):
        return None
    number = to_float(value)
    if number is None or not math.isfinite(number) or number <= 0:
        return None
    return number


def _unavailable_live_quote(reason, *, market_status=None, traded_at=None):
    return {"price": None, "change_rate": None, "source": None,
            "traded_at": traded_at, "market_status": market_status,
            "status": "unavailable", "reason": reason}


def _naver_live_quote(code, now, timeout):
    """네이버 모바일 실시간 시세에서 '지금 체결된 정규장 가격'만 꺼낸다.

    장전·휴장·거래정지처럼 당일 정규장 체결가가 없으면 전일 종가로 대신하지 않고
    price=None과 사유를 돌려준다.
    """
    try:
        res = requests.get(LIVE_QUOTE_URL.format(code=code), headers=HEADERS, timeout=timeout)
        res.raise_for_status()
        payload = res.json()
    except Exception as exc:
        print("LIVE QUOTE ERROR:", code, type(exc).__name__)
        return _unavailable_live_quote("quote_unavailable")
    rows = payload.get("datas") if isinstance(payload, dict) else None
    item = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
    if item is None:
        return _unavailable_live_quote("quote_unavailable")
    price = _valid_price(item.get("closePrice"))
    market_status = str(item.get("marketStatus") or "") or None
    traded_at, traded_day = None, None
    try:
        parsed = datetime.fromisoformat(str(item.get("localTradedAt") or "").replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone required")
        kst = parsed.astimezone(ZoneInfo("Asia/Seoul"))
        traded_at, traded_day = kst.isoformat(), kst.date()
    except (TypeError, ValueError):
        traded_at, traded_day = None, None
    if price is None:
        return _unavailable_live_quote("quote_unavailable", market_status=market_status,
                                       traded_at=traded_at)
    if now.time() < MARKET_OPEN:
        return _unavailable_live_quote("pre_market_before_open", market_status=market_status,
                                       traded_at=traded_at)
    if traded_day != now.date():
        return _unavailable_live_quote("no_today_trade", market_status=market_status,
                                       traded_at=traded_at)
    if now.time() < MARKET_CLOSE:
        if market_status != "OPEN":
            return _unavailable_live_quote("not_regular_session", market_status=market_status,
                                           traded_at=traded_at)
        tradable = item.get("tradableStatus")
        if tradable is not None and str(tradable).strip().lower() != "tradable":
            return _unavailable_live_quote("not_tradable", market_status=market_status,
                                           traded_at=traded_at)
    change_rate = to_float(item.get("fluctuationsRatio"))
    return {"price": price, "change_rate": change_rate, "source": LIVE_QUOTE_SOURCE,
            "traded_at": traded_at, "market_status": market_status,
            "status": "available", "reason": "ok"}


def fetch_live_quote(code, *, now=None, cache=None, timeout=(3, 5)):
    """텔레그램 발송(평가) 시점의 실시간 체결가. 한 실행 안에서는 cache로 1회만 조회한다."""
    code = normalize_code(code)
    if len(code) != 6 or not code.isdigit() or code == "000000":
        return _unavailable_live_quote("invalid_code")
    if cache is not None and code in cache:
        return cache[code]
    now = now or datetime.now(ZoneInfo("Asia/Seoul"))
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("Asia/Seoul"))
    now = now.astimezone(ZoneInfo("Asia/Seoul"))
    quote = _naver_live_quote(code, now, timeout)
    if cache is not None:
        cache[code] = quote
    return quote


def is_executable_price_item(item):
    """signal_price/next_open_price 기준으로 기록된 새 스키마 추천인지 확인한다."""
    return isinstance(item, dict) and item.get("entry_price_schema") == ENTRY_PRICE_SCHEMA


def return_basis_price(item):
    """수익률 계산 기준가. signal_price → next_open_price → (레거시) start_price.

    새 스키마에서 아직 기준가가 정해지지 않았으면(장전 발송 후 시가 대기) None을 돌려주어
    전일 종가로 수익률을 만들지 않는다.
    """
    if not isinstance(item, dict):
        return None
    if is_executable_price_item(item):
        basis = item.get("return_basis")
        if basis == "signal_price":
            return _valid_price(item.get("signal_price"))
        if basis == "next_open":
            return _valid_price(item.get("next_open_price"))
        return None
    return _valid_price(item.get("start_price"))


def return_basis_date(item):
    """기준가를 관측한 거래일. 이 날짜보다 오래된 정규장 종가는 기준가를 덮어쓰지 못한다."""
    if not is_executable_price_item(item):
        return None
    if item.get("return_basis") == "signal_price":
        return item.get("date")
    if item.get("return_basis") == "next_open":
        return item.get("next_open_date") or item.get("date")
    return None


def _signal_price_fields(quote):
    """발송 시점 시세 dict → 저장용 signal_price 필드 묶음."""
    quote = quote if isinstance(quote, dict) else {}
    price = _valid_price(quote.get("price")) if quote.get("status") == "available" else None
    if price is not None:
        return {"signal_price": price, "signal_price_source": quote.get("source"),
                "signal_price_at": quote.get("traded_at"), "signal_price_status": "available",
                "signal_price_reason": "ok",
                "signal_change_rate": _finite_or_none(quote.get("change_rate"))}
    reason = quote.get("reason") if quote else "not_collected"
    return {"signal_price": None, "signal_price_source": None, "signal_price_at": quote.get("traded_at"),
            "signal_price_status": "unavailable",
            "signal_price_reason": str(reason or "quote_unavailable"),
            "signal_change_rate": None}


def _finite_or_none(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _valid_regular_quote(quote):
    if not isinstance(quote, dict) or quote.get("source") != "YAHOO_REGULAR_CLOSE":
        return False
    price = to_float(quote.get("price"))
    try:
        day = date.fromisoformat(quote.get("date", ""))
    except (TypeError, ValueError):
        return False
    return (not isinstance(quote.get("price"), bool) and price is not None and price > 0
            and day <= last_completed_date())


def apply_regular_quote(item, quote):
    """옛 관측일 기준 가격은 원본을 보관하고 실제 거래일에 갱신한다."""
    if not _valid_regular_quote(quote):
        return False
    candidate = copy.deepcopy(item)
    if not candidate.get("current_price_source") and not is_executable_price_item(candidate):
        keys = ("price_history", "current_price", "current_return", "last_updated",
                "highest_price", "highest_return", "lowest_price", "max_drawdown")
        candidate.setdefault("legacy_price_snapshot", {
            "reason": "observation_dates_and_price_session_unverified",
            **{key: copy.deepcopy(item[key]) for key in keys if key in item}})
        # 예전 코드는 아침의 전일 가격도 오늘 날짜로 기록했다. 원본은 위에 보존한다.
        history = candidate.get("price_history") or []
        future = [row for row in history if row.get("date", "") > quote["date"]]
        now = datetime.now(ZoneInfo("Asia/Seoul"))
        today = now.date().isoformat()
        if ((candidate.get("last_updated") or "") > quote["date"]
                and (candidate.get("last_updated") != today or now.time() >= time(15, 30))):
            return False
        if any(row.get("price_source") or row.get("date") != today for row in future):
            return False
        if future and now.time() >= time(15, 30):
            return False
        candidate["price_history"] = [row for row in history if row.get("date", "") <= quote["date"]]
        if (candidate.get("last_updated") or "") > quote["date"]:
            candidate["last_updated"] = None
    if not update_single_item(candidate, quote["price"], quote["date"]):
        return False
    candidate["current_price_source"] = quote["source"]
    if any(item.get(key) != candidate.get(key) for key in
           ("current_price", "last_updated", "current_price_source")):
        candidate["price_observed_at"] = datetime.now(ZoneInfo("Asia/Seoul")).isoformat()
    candidate["price_history"][-1]["price_source"] = quote["source"]
    item.clear()
    item.update(candidate)
    print("BACKTEST REGULAR QUOTE:", item.get("code"), quote["date"], quote["price"], quote["source"])
    return True


def load_backtest():
    if not os.path.exists(BACKTEST_FILE):
        return []

    try:
        with open(BACKTEST_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        return data if isinstance(data, list) else []

    except (json.JSONDecodeError, OSError) as e:
        print("백테스트 파일 읽기 실패:", e)
        return []


def save_backtest(data):
    """파일 저장 중 손상을 줄이기 위해 임시 파일에 먼저 저장한다."""
    temp_file = f"{BACKTEST_FILE}.tmp"

    try:
        with open(temp_file, "w", encoding="utf-8") as file:
            json.dump(
                data,
                file,
                ensure_ascii=False,
                indent=2
            )

        os.replace(temp_file, BACKTEST_FILE)

    except OSError as e:
        print("백테스트 파일 저장 실패:", e)


def calculate_return(start_price, current_price):
    start_price = to_float(start_price)
    current_price = to_float(current_price)

    if start_price is None or current_price is None:
        return None

    if start_price <= 0:
        return None

    return round(
        (current_price - start_price) / start_price * 100,
        2
    )


def days_since(date_text):
    """추천일로부터 경과한 달력 일수를 계산한다."""
    try:
        start_date = datetime.strptime(
            date_text,
            "%Y-%m-%d"
        ).date()

        return (date.today() - start_date).days

    except (TypeError, ValueError):
        return None


def is_duplicate(data, recommendation_date, theme, code):
    """같은 날, 같은 테마, 같은 종목의 중복 저장을 막는다."""
    code = normalize_code(code)

    for item in data:
        if (
            item.get("date") == recommendation_date
            and item.get("theme") == theme
            and normalize_code(item.get("code")) == code
        ):
            return True

    return False


def save_recommendations(final_results):
    data = load_backtest()

    now = datetime.now(ZoneInfo("Asia/Seoul"))
    today = now.strftime("%Y-%m-%d")
    recommended_at = now.strftime("%Y-%m-%d %H:%M:%S")

    saved_count = 0
    skipped_count = 0

    for block in final_results:
        theme = block.get("theme", {})
        theme_name = theme.get("name", "미분류")

        ranked_stocks = block.get("ranked", [])

        for rank, stock in enumerate(ranked_stocks, start=1):
            name = stock.get("name")
            code = normalize_code(stock.get("code"))

            if not name or len(code) != 6 or not code.isdigit() or code == "000000":
                continue

            if is_duplicate(data, today, theme_name, code):
                skipped_count += 1
                continue

            market = stock.get("market") or {}

            quote = {"price": market.get("close_price"), "date": market.get("price_date"),
                     "source": market.get("price_source")}
            if not _valid_regular_quote(quote):
                quote = get_current_quote(code)
            if not _valid_regular_quote(quote):
                quote = None
            start_price = to_float(quote["price"]) if quote else None
            signal_fields = _signal_price_fields(stock.get("signal_quote"))
            signal_price = signal_fields["signal_price"]

            score_breakdown = (
                stock.get("score_breakdown")
                or stock.get("score_detail")
                or {}
            )

            item = {
                "date": today,
                "recommended_at": recommended_at,
                "date_timezone": "Asia/Seoul",
                "theme": theme_name,
                "theme_score": theme.get("score"),
                "rank": rank,
                "name": name,
                "code": code,
                "score": stock.get("final_score"),
                "grade": stock.get("grade"),
                "event_score": stock.get("event_score"),
                "frequency_score": theme.get("frequency_score"),
                "reasons": stock.get("reasons") or stock.get("reason") or [],
                "score_breakdown": score_breakdown,
                "score_version": stock.get("score_version", "legacy_unversioned"),
                "grade_status": stock.get("grade_status", "legacy_unvalidated"),

                "start_price": start_price,
                "start_price_date": quote["date"] if quote else None,
                "start_price_source": quote["source"] if quote else None,
                "prev_close_price": start_price,
                "reference_price_status": "available" if start_price is not None else "unavailable",

                # 발송 시점에 실제로 체결된 가격(신규 스키마). 장전·휴장이면 null + 사유.
                "entry_price_schema": ENTRY_PRICE_SCHEMA,
                "signal_price": signal_price,
                "signal_price_source": signal_fields["signal_price_source"],
                "signal_price_at": signal_fields["signal_price_at"],
                "signal_price_status": signal_fields["signal_price_status"],
                "signal_price_reason": signal_fields["signal_price_reason"],
                "signal_change_rate": signal_fields["signal_change_rate"],
                "signal_checked_at": recommended_at,

                # 추천 이후 첫 정규장 시가. 다음 업데이트에서 채운다.
                "next_open_price": None,
                "next_open_date": None,
                "next_open_source": None,
                "next_open_status": "pending",

                "return_basis": "signal_price" if signal_price else "next_open_pending",
                "return_basis_price": signal_price,
                "current_price": signal_price,
                "current_return": 0.0 if signal_price else None,
                "signal_return": 0.0 if signal_price else None,
                "next_open_return": None,

                "highest_price": signal_price,
                "highest_return": 0.0 if signal_price else None,

                "lowest_price": signal_price,
                "max_drawdown": 0.0 if signal_price else None,

                "result_1d": None,
                "result_3d": None,
                "result_5d": None,
                "result_10d": None,
                "result_20d": None,

                "price_history": [],
                "last_updated": None
            }

            if isinstance(stock.get("pre_news_activity"), dict):
                item["pre_news_activity"] = copy.deepcopy(stock["pre_news_activity"])
            data.append(item)
            saved_count += 1

    save_backtest(data)

    print(
        f"백테스트 추천 저장 완료: "
        f"신규 {saved_count}건 / 중복 제외 {skipped_count}건 / "
        f"누적 {len(data)}건"
    )


def update_result_by_day(item, elapsed_days, current_return):
    """경과 일수에 따라 해당 시점의 수익률을 한 번만 기록한다."""
    checkpoints = {
        1: "result_1d",
        3: "result_3d",
        5: "result_5d",
        10: "result_10d",
        20: "result_20d"
    }

    for target_day, field_name in checkpoints.items():
        if (
            elapsed_days >= target_day
            and item.get(field_name) is None
        ):
            item[field_name] = current_return


def update_single_item(item, current_price, update_date):
    start_price = return_basis_price(item)
    current_price = to_float(current_price)

    if start_price is None or current_price is None:
        return False

    if start_price <= 0 or current_price <= 0:
        return False

    try:
        observed_day = date.fromisoformat(update_date)
    except (TypeError, ValueError):
        return False
    if is_executable_price_item(item):
        # 발송 시점 기준가보다 오래된 정규장 종가(직전 거래일 종가 등)는 기준가를 덮지 못한다.
        try:
            basis_day = date.fromisoformat(return_basis_date(item) or "")
        except (TypeError, ValueError):
            return False
        if observed_day < basis_day:
            return False
    history = item.get("price_history") or []
    dated_rows = []
    for row in history:
        try:
            day = date.fromisoformat(row.get("date", ""))
        except (TypeError, ValueError, AttributeError):
            continue
        price = to_float(row.get("price"))
        if price is not None and price > 0:
            dated_rows.append(day)
    try:
        dated_rows.append(date.fromisoformat(item.get("last_updated", "")))
    except (TypeError, ValueError):
        pass
    if dated_rows and observed_day < max(dated_rows):
        return False

    current_return = calculate_return(
        start_price,
        current_price
    )

    item["current_price"] = current_price
    item["current_return"] = current_return
    item["return_basis_price"] = start_price
    if is_executable_price_item(item):
        if item.get("return_basis") == "signal_price":
            item["signal_return"] = current_return
        elif item.get("return_basis") == "next_open":
            item["next_open_return"] = current_return
    item["last_updated"] = update_date

    highest_price = to_float(item.get("highest_price"))

    if highest_price is None or current_price > highest_price:
        item["highest_price"] = current_price
        item["highest_return"] = current_return

    lowest_price = to_float(item.get("lowest_price"))

    if lowest_price is None or current_price < lowest_price:
        item["lowest_price"] = current_price
        item["max_drawdown"] = current_return

    # 같은 날 재관측한 가격은 현재가와 날짜별 이력을 함께 갱신한다.
    # 가격 하락 자체는 오래된 시세의 증거가 아니므로 정상 반영한다.
    history = [row for row in history if row.get("date") != update_date]
    history.append({
        "date": update_date,
        "price": current_price,
        "return": current_return
    })
    item["price_history"] = history

    # 관측한 현재가를 과거 1/3/5/10/20일 종가로 기록하지 않는다.
    # 거래일별 수익률은 확인된 과거 종가로만 별도 계산한다.

    return True


def last_completed_date(now=None):
    now = now or datetime.now(ZoneInfo("Asia/Seoul"))
    if now.tzinfo is not None:
        now = now.astimezone(ZoneInfo("Asia/Seoul"))
    return now.date() if now.time() >= time(15, 30) else now.date() - timedelta(days=1)


def fill_trading_checkpoints(item, daily_closes, as_of=None):
    """추천일 다음의 실제 거래일 종가로 D+1/3/5/10/20을 계산한다."""
    start = return_basis_price(item)
    if start is None and not is_executable_price_item(item):
        start = to_float(item.get("start_price"))
    try:
        recommended = date.fromisoformat(item.get("date", ""))
        # Only omission selects the live clock; malformed replay cutoffs fail closed.
        cutoff = date.fromisoformat(as_of) if as_of is not None else last_completed_date()
    except (TypeError, ValueError):
        return 0
    if start is None or start <= 0 or recommended > cutoff:
        return 0

    fields = [f"result_{n}d" for n in (1, 3, 5, 10, 20)]
    if item.get("checkpoint_method") != "trading_sessions_v1":
        legacy = {field: item.get(field) for field in fields if item.get(field) is not None}
        if legacy:
            item.setdefault("legacy_calendar_checkpoints", legacy)
        for field in fields:
            item[field] = None
        item["checkpoint_method"] = "trading_sessions_v1"
    item["checkpoint_basis"] = (item.get("return_basis") if is_executable_price_item(item)
                                  else "start_price_reference")

    prices = {}
    for day, value in daily_closes:
        try:
            day = date.fromisoformat(day)
        except (TypeError, ValueError):
            continue
        if day > cutoff:
            continue
        price = to_float(value)
        price = price if price is not None and price > 0 else None
        # 같은 날짜에 서로 다른 가격이 오면 그 날짜는 검증 보류한다.
        if day in prices and prices[day] != price:
            prices[day] = None
        else:
            prices[day] = price
    # 조회 범위가 추천일을 포함하지 않으면 N번째 거래일을 셀 수 없다.
    if not any(day <= recommended for day in prices):
        item["checkpoint_status"] = "history_unavailable"
        return 0

    later = sorted((day, price) for day, price in prices.items() if day > recommended)
    filled = 0
    dates = item.setdefault("checkpoint_dates", {})
    for n in (1, 3, 5, 10, 20):
        field = f"result_{n}d"
        if item.get(field) is None and len(later) >= n:
            day, price = later[n - 1]
            if price is not None:
                item[field] = calculate_return(start, price)
                dates[field] = day.isoformat()
                item.setdefault('checkpoint_observed_at', {})[field] = datetime.now(ZoneInfo('Asia/Seoul')).isoformat()
                filled += 1
    item["checkpoint_status"] = "complete" if all(item.get(field) is not None for field in fields) else "pending"
    return filled


def fetch_daily_closes(code, start_date=None, as_of=None):
    """차트와 같은 정규장 종가를 조회하며 결측 거래일은 None으로 보존한다."""
    code = normalize_code(code)
    if len(code) != 6 or not code.isdigit() or code == "000000":
        return []
    try:
        # Keep the same explicit-cutoff policy as checkpoint filling and reporting.
        cutoff = date.fromisoformat(as_of) if as_of is not None else last_completed_date()
        anchor = date.fromisoformat(start_date) if start_date else cutoff - timedelta(days=100)
    except (TypeError, ValueError):
        return []
    try:
        raw = get_price_history(code, start_date=anchor.isoformat(), as_of=cutoff.isoformat(),
                                max_rows=None, allow_missing_close=True)
        rows = [(row["date"], row["close"]) for row in raw]
        if rows and (start_date is None or rows[0][0] <= anchor.isoformat()):
            return rows
    except (ValueError, TypeError, KeyError) as exc:
        print("과거 종가 조회 실패:", code, type(exc).__name__)
    return []


def fetch_daily_opens(code, start_date=None, as_of=None):
    """차트와 같은 정규장 일봉의 시가를 날짜순으로 조회한다: [(date, open)].

    시가가 없거나 비정상인 행은 None으로 남기고(다른 거래일을 당기지 않는다).
    조회 실패·잘린 이력은 빈 목록을 돌려준다.
    """
    code = normalize_code(code)
    if len(code) != 6 or not code.isdigit() or code == "000000":
        return []
    try:
        cutoff = date.fromisoformat(as_of) if as_of is not None else last_completed_date()
        anchor = date.fromisoformat(start_date) if start_date else cutoff - timedelta(days=100)
    except (TypeError, ValueError):
        return []
    try:
        raw = get_price_history(code, start_date=anchor.isoformat(), as_of=cutoff.isoformat(),
                                max_rows=None, allow_missing_close=True)
        rows = [(row["date"], row.get("open")) for row in raw]
        if rows and (start_date is None or rows[0][0] <= anchor.isoformat()):
            return rows
    except (ValueError, TypeError, KeyError) as exc:
        print("과거 시가 조회 실패:", code, type(exc).__name__)
    return []


def needs_next_open(item):
    """새 스키마 추천 중 아직 다음 거래일 시가를 기록하지 않은 건."""
    return (is_executable_price_item(item)
            and item.get("next_open_status") == "pending"
            and _valid_price(item.get("next_open_price")) is None)


def fill_next_open(item, daily_opens, as_of=None):
    """추천 이후 첫 정규장 시가를 next_open_price에 기록한다.

    - 발송 시점 실시간가(signal_price)가 있으면: 다음 거래일(추천일 이후, day > date) 시가
    - 실시간가가 없으면(장전·휴장 발송): 추천일 포함 첫 거래일(day >= date) 시가가
      실제로 살 수 있었던 가격이므로 이를 수익률 기준가(return_basis='next_open')로 쓴다.
    이력이 추천일을 포함하는지(추천일 이전 거래일이 보이는지) 확인되지 않으면 채우지 않는다.
    """
    if not needs_next_open(item):
        return False
    try:
        recommended = date.fromisoformat(item.get("date", ""))
        cutoff = date.fromisoformat(as_of) if as_of is not None else last_completed_date()
    except (TypeError, ValueError):
        return False
    signal = _valid_price(item.get("signal_price"))
    sessions, opens = [], {}
    for day_text, open_value in daily_opens or []:
        try:
            day = date.fromisoformat(str(day_text))
        except (TypeError, ValueError):
            continue
        if day > cutoff:
            continue
        sessions.append(day)
        opens.setdefault(day, _valid_price(open_value))
    # 이력이 추천일을 덮지 않으면(잘린 조회 등) 첫 거래일을 넘겨 짐작하지 않고 다음 기회로 미룬다.
    if not any(day <= recommended for day in sessions):
        return False
    rule = (lambda day: day > recommended) if signal else (lambda day: day >= recommended)
    eligible = [day for day in sorted(sessions) if rule(day)]
    if not eligible:
        return False
    day = eligible[0]
    price = opens.get(day)
    if price is None:
        # 첫 거래일의 시가가 비어 있으면 다음 거래일 시가로 대신하지 않고 기다린다.
        return False
    item["next_open_price"] = price
    item["next_open_date"] = day.isoformat()
    item["next_open_source"] = NEXT_OPEN_SOURCE
    item["next_open_status"] = "filled"
    if not signal:
        item["return_basis"] = "next_open"
        item["return_basis_price"] = price
        if item.get("current_return") is None:
            item["current_price"] = price
            item["current_return"] = 0.0
            item["next_open_return"] = 0.0
            item["highest_price"] = price
            item["highest_return"] = 0.0
            item["lowest_price"] = price
            item["max_drawdown"] = 0.0
    print("BACKTEST NEXT OPEN:", item.get("code"), "basis:", item.get("return_basis"),
          "next_open:", price, item["next_open_date"])
    return True


def update_backtest_prices(stocks=None, *, price_cache=None):
    """
    추천 종목 가격을 업데이트한다.

    날짜·세션을 확인할 수 없는 종목 목록의 가격은 사용하지 않는다.
    """
    data = load_backtest()

    if not data:
        print("백테스트 업데이트 대상 없음")
        return

    # 1) 다음 거래일 시가를 먼저 채운다(장전 발송 건의 수익률 기준가).
    #    기준가가 생기기 전에 직전 종가로 수익률을 만들지 않는다.
    open_anchor = {}
    for item in data:
        if not needs_next_open(item):
            continue
        try:
            day = date.fromisoformat(item.get("date", "")).isoformat()
        except (TypeError, ValueError):
            continue
        code = normalize_code(item.get("code"))
        open_anchor[code] = min(open_anchor.get(code, day), day)
    open_cache = {code: fetch_daily_opens(code, day) for code, day in open_anchor.items()}
    open_filled = 0
    for item in data:
        if needs_next_open(item) and fill_next_open(
                item, open_cache.get(normalize_code(item.get("code")), [])):
            open_filled += 1
    if open_filled:
        print("다음 거래일 시가 기록:", open_filled, "건")

    price_map = {}

    updated_count = 0
    failed_count = 0

    for item in data:
        code = normalize_code(item.get("code"))

        if code not in price_map:
            price_map[code] = get_current_quote(code, price_cache=price_cache)
        quote = price_map[code]

        if not _valid_regular_quote(quote):
            failed_count += 1
            continue

        updated = apply_regular_quote(item, quote)

        if updated:
            updated_count += 1
        else:
            failed_count += 1

    pending = [item for item in data
               if item.get("checkpoint_method") != "trading_sessions_v1"
               or any(item.get(f"result_{n}d") is None for n in (1, 3, 5, 10, 20))]
    earliest = {}
    for item in pending:
        try:
            day = date.fromisoformat(item.get("date", "")).isoformat()
        except (TypeError, ValueError):
            continue
        code = normalize_code(item.get("code"))
        earliest[code] = min(earliest.get(code, day), day)
    history_cache = {code: fetch_daily_closes(code, day) for code, day in earliest.items()}
    checkpoint_count = 0
    for item in pending:
        missing = [f"result_{n}d" for n in (1, 3, 5, 10, 20) if item.get(f"result_{n}d") is None]
        checkpoint_count += fill_trading_checkpoints(
            item, history_cache.get(normalize_code(item.get("code")), [])
        )
        for field in missing:
            if item.get(field) is not None:
                item.setdefault("checkpoint_price_sources", {})[field] = "YAHOO_REGULAR_CLOSE"
    save_backtest(data)
    print("거래일 기준 평가 저장:", checkpoint_count, "건")

    print(
        f"백테스트 가격 업데이트 완료: "
        f"성공 {updated_count}건 / 실패 {failed_count}건"
    )


def print_backtest_summary():
    """현재 저장된 백테스트 결과를 간단히 출력한다."""
    data = load_backtest()

    if not data:
        print("백테스트 데이터 없음")
        return

    report = completed_performance(data)

    print("━━━━━━━━━━━━━━━━━━━━")
    print("📊 ORION 백테스트 현황")
    print("전체 추천:", len(data))
    print("평가 기준: 완료된 D+5 기준가 성과(비용 미포함)")
    print("검증 표본:", report['count'])
    print("수익 표본:", report.get('winners', 0))
    print("손실 표본:", report.get('losers', 0))
    print("승률:", f"{report['accuracy']}%" if report['count'] else "미확인(완료·확인 시점 근거 없음)")
    print("평균 수익률:", f"{report['average']}%" if report['count'] else "미확인")
    print("집계 제외:", report['excluded'])
    print("━━━━━━━━━━━━━━━━━━━━")
