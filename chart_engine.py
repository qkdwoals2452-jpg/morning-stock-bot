import requests
import math
import xml.etree.ElementTree as ET
from datetime import datetime, date, timedelta, time
from zoneinfo import ZoneInfo

HEADERS = {
    "User-Agent": "Mozilla/5.0"
}


def to_float(value):
    try:
        return float(str(value).replace(",", "").replace("%", ""))
    except:
        return None


def _positive_price(value):
    number = to_float(value)
    if isinstance(value, bool) or number is None or not math.isfinite(number) or number <= 0:
        raise ValueError("유효하지 않은 가격")
    return number


def _optional_price(value):
    try:
        return _positive_price(value)
    except ValueError:
        return None


def _unpriced_bar(row):
    """종가·고가·저가가 모두 비어 도착한 행(장 마감 직후 미완성 일봉)인지 확인한다."""
    if not isinstance(row, dict):
        return False
    if _optional_price(row.get("closePrice", row.get("close", row.get("endPrice")))) is not None:
        return False
    return (_optional_price(row.get("highPrice", row.get("high"))) is None
            and _optional_price(row.get("lowPrice", row.get("low"))) is None)


def _normalize_price_history(data, start, cutoff, source, max_rows=260, allow_missing_close=False):
    """완료된 거래일을 정렬하고 날짜/가격이 모호한 응답은 사용하지 않는다."""
    raw = (data.get("priceInfos") or data.get("data") or []) if isinstance(data, dict) else data
    if not isinstance(raw, list):
        raise ValueError("일별 차트 응답 형식 오류")
    grouped = {}
    for row in raw:
        if not isinstance(row, dict):
            raise ValueError("일별 차트 행 형식 오류")
        stamp = row.get("localDate")
        if not isinstance(stamp, str) or len(stamp) != 8 or not stamp.isdigit():
            raise ValueError("거래일 확인불가")
        day = datetime.strptime(stamp, "%Y%m%d").date()
        if not start <= day <= cutoff:
            continue
        grouped.setdefault(day, []).append(row)
    by_date = {}
    # 계산에서 사용하지 않는 오래된 행의 결측으로 최신 260일을 버리지 않는다.
    days = sorted(grouped)
    # 야후는 장 마감 직후 완료되지 않은 마지막 일봉을 close:None, high:0, low:0으로
    # 함께 준다. 가격이 전혀 없는 꼬리 행은 완료된 거래일이 아니므로 잘라내고 그 앞의
    # 완료된 종가로 판정한다. 중간 행의 결측은 지금처럼 엄격히 거부한다.
    dropped = []
    while days and all(_unpriced_bar(row) for row in grouped[days[-1]]):
        dropped.append(days.pop())
    if dropped:
        print("CHART TRAILING INCOMPLETE EXCLUDED:",
              ",".join(day.isoformat() for day in dropped))
    if max_rows is not None:
        days = days[-max_rows:]
    selected = [(day, row) for day in days for row in grouped[day]]
    for day, row in selected:
        try:
            close = _positive_price(row.get("closePrice", row.get("close", row.get("endPrice"))))
        except ValueError:
            if not allow_missing_close:
                raise
            close = None
        high_value = row.get("highPrice", row.get("high"))
        low_value = row.get("lowPrice", row.get("low"))
        high = _optional_price(high_value)
        low = _optional_price(low_value)
        issues = []
        if high is None:
            issues.append("high_missing_or_invalid")
        if low is None:
            issues.append("low_missing_or_invalid")
        # 종가는 이동평균에 사용하되 모순된 고가로 52주 낙폭을 만들지 않는다.
        if high is not None and close is not None and high < close:
            issues.append("high_below_close")
            high = None
        if low is not None and close is not None and low > close:
            issues.append("low_above_close")
            low = None
        if high is not None and low is not None and high < low:
            issues.append("high_below_low")
            high = low = None
        volume_value = row.get("accumulatedTradingVolume", row.get("volume"))
        volume = to_float(volume_value)
        if volume_value is not None and (isinstance(volume_value, bool) or volume is None
                                         or not math.isfinite(volume) or volume < 0):
            volume = None
        # 시가는 다음 거래일 시가 기준가(next_open_price)에만 쓰인다. 고가·저가 범위를
        # 벗어난 시가는 시세 출처가 모호하므로 None으로 둔다(종가 계산·기존 품질 플래그에
        # 영향을 주지 않도록 quality_issues는 건드리지 않는다).
        opening = _optional_price(row.get("openPrice", row.get("open")))
        if opening is not None and ((high is not None and opening > high)
                                    or (low is not None and opening < low)):
            opening = None
        item = {"date": day.isoformat(), "open": opening, "close": close, "high": high,
                "low": low, "volume": volume, "source": source}
        if issues:
            item["quality_issues"] = issues
            item["raw_high"] = high_value
            item["raw_low"] = low_value
        if day in by_date and by_date[day] != item:
            raise ValueError("동일 거래일 차트 값 충돌")
        by_date[day] = item
    return [by_date[day] for day in sorted(by_date)]


def _regular_session_rows(payload, symbol):
    """시간외 가격이 포함될 수 있는 기본 시세 대신 정규장 일봉만 사용한다."""
    data = payload["chart"]["result"][0]
    meta = data["meta"]
    if (meta.get("symbol") != symbol or meta.get("currency") != "KRW"
            or meta.get("exchangeTimezoneName") != "Asia/Seoul"
            or meta.get("dataGranularity") != "1d"):
        raise ValueError("정규장 일봉 종목/통화/시간대 확인불가")
    stamps = data.get("timestamp")
    indicators = data.get("indicators")
    quote_group = indicators.get("quote") if isinstance(indicators, dict) else None
    quote = quote_group[0] if isinstance(quote_group, list) and quote_group else None
    # Yahoo는 요청 구간에 완료된 일봉이 없으면 timestamp·가격 배열 없이 meta와
    # 빈 quote만 담은 결과를 준다(예: 상장 직후 종목을 전일 마감 기준으로 조회).
    # 형식 오류(KeyError)와 구분해 "완료된 일봉 없음"으로 처리한다.
    if (stamps is None or stamps == []) and isinstance(quote, dict) and not quote:
        return []
    if stamps is None:
        raise ValueError("일봉 timestamp 확인불가")
    fields = ("close", "high", "low", "volume")
    if not isinstance(stamps, list) or not isinstance(quote, dict) or any(
        not isinstance(quote.get(field), list) or len(quote[field]) != len(stamps)
        for field in fields
    ):
        raise ValueError("일봉 날짜와 가격 개수 불일치")
    # 시가는 선택 필드다(없거나 길이가 다르면 openPrice=None).
    opens = quote.get("open")
    open_ok = isinstance(opens, list) and len(opens) == len(stamps)
    rows = []
    for index, stamp in enumerate(stamps):
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
            raise ValueError("일봉 timestamp 확인불가")
        day = datetime.fromtimestamp(stamp, ZoneInfo("Asia/Seoul")).strftime("%Y%m%d")
        rows.append({"localDate": day, "openPrice": opens[index] if open_ok else None,
                     **{field: quote[field][index] for field in fields}})
    return rows


def _secondary_candles(xml_text, code):
    root = ET.fromstring(xml_text)
    chart = root.find('chartdata')
    if chart is None or chart.get('symbol') != code or chart.get('timeframe') != 'day':
        raise ValueError('보조 일봉 종목/주기 불일치')
    rows = {}
    for node in chart.findall('item'):
        fields = node.get('data', '').split('|')
        if len(fields) != 6:
            raise ValueError('보조 일봉 형식 오류')
        day = datetime.strptime(fields[0], '%Y%m%d').date().isoformat()
        prices = [_positive_price(value) for value in fields[1:5]]
        opening, high, low, close = prices
        volume = to_float(fields[5])
        if (not low <= opening <= high or not low <= close <= high
                or volume is None or not math.isfinite(volume) or volume <= 0):
            # 거래정지/무거래 행은 교정 근거로 사용하지 않는다.
            continue
        row = {'high': high, 'low': low, 'close': close, 'volume': volume}
        if day in rows and rows[day] != row:
            raise ValueError('보조 일봉 날짜 충돌')
        rows[day] = row
    return rows


def _repair_repeated_historical_close(code, prices):
    """전일 종가가 반복된 모순 행만 같은 고가·저가·거래량의 원본으로 교정한다."""
    targets = [index for index in range(1, len(prices) - 1)
               # After the KRX session extension, this auxiliary endpoint does not
               # identify a regular-session basis. Matching OHLCV is not sufficient.
               # https://help.pay.naver.com/faq/content.help?faqId=18245
               if prices[index]['date'] < '2026-09-14'
               and prices[index].get('quality_issues') == ['high_below_close']
               and prices[index]['close'] == prices[index - 1]['close']]
    if not targets:
        return prices
    try:
        res = requests.get('https://fchart.stock.naver.com/sise.nhn', params={
            'symbol': code, 'timeframe': 'day', 'count': 300, 'requestType': 0},
            headers=HEADERS, timeout=7)
        res.raise_for_status()
        secondary = _secondary_candles(res.text, code)
    except Exception as exc:
        print('CHART REPAIR UNAVAILABLE:', code, type(exc).__name__)
        return prices
    repaired = list(prices)
    for index in targets:
        original = prices[index]
        other = secondary.get(original['date'])
        if (not other or other['high'] != to_float(original.get('raw_high'))
                or other['low'] != to_float(original.get('raw_low'))
                or other['volume'] != original.get('volume')
                or other['close'] == original['close']):
            print('CHART REPAIR REJECTED:', code, original['date'],
                  '날짜·고가·저가·거래량 교차확인 불일치')
            continue
        item = dict(original)
        item.update(close=other['close'], high=other['high'], low=other['low'],
                    source='YAHOO_REGULAR_CLOSE_REPAIRED_NAVER_FCHART')
        item.pop('quality_issues', None)
        item['price_correction'] = {
            'method': 'repeated_previous_close_with_matching_high_low_volume',
            'source': 'NAVER_FCHART', 'original': dict(original),
            'confirmed_fields': ['date', 'high', 'low', 'volume'],
            'replacement_close': other['close'],
        }
        repaired[index] = item
        print('CHART REPAIR:', code, item['date'], 'old_close:', original['close'],
              'new_close:', item['close'], 'high:', item['high'], 'low:', item['low'],
              'volume:', item['volume'], 'source:', item['source'])
    return repaired


def get_price_history(code, now=None, *, cache=None, start_date=None, as_of=None,
                      max_rows=260, allow_missing_close=False):
    if not isinstance(code, str) or len(code) != 6 or not code.isdigit() or code == "000000":
        print("CHART ERROR:", "유효하지 않은 종목코드")
        return []
    now = now or datetime.now(ZoneInfo("Asia/Seoul"))
    if now.tzinfo is None:
        raise ValueError("차트 기준시각에 시간대 필요")
    now = now.astimezone(ZoneInfo("Asia/Seoul"))
    end = now.date()
    start = end - timedelta(days=400)
    cutoff = end if now.time() >= time(15, 30) else end - timedelta(days=1)
    if as_of is not None:
        cutoff = min(cutoff, date.fromisoformat(as_of))
    if start_date is not None:
        start = date.fromisoformat(start_date) - timedelta(days=14)
    key = (code, start.isoformat(), cutoff.isoformat(), max_rows, allow_missing_close)
    if cache is not None and key in cache:
        return cache[key]
    params = {
        "period1": int(datetime.combine(start, time.min, ZoneInfo("Asia/Seoul")).timestamp()),
        "period2": int(datetime.combine(cutoff + timedelta(days=1), time.min,
                                        ZoneInfo("Asia/Seoul")).timestamp()),
        "interval": "1d", "includePrePost": "false",
    }
    source = "YAHOO_REGULAR_CLOSE"
    # 응답의 symbol을 확인하므로 KOSPI/KOSDAQ을 잘못 매핑하지 않는다.
    # 정규장 기준을 확인할 수 없는 NAVER 통합/시간외 가격으로 대체하지 않는다.
    # KOSDAQ 종목은 .KS 조회가 404로 실패한 뒤 .KQ에서 성공하는 것이 정상 경로이므로,
    # 접미사별 실패는 모든 후보가 데이터를 주지 못했을 때만 한 줄로 기록한다.
    failures = []
    empty_suffix = None
    for suffix in (".KS", ".KQ"):
        symbol = code + suffix
        try:
            res = requests.get(
                "https://query1.finance.yahoo.com/v8/finance/chart/" + symbol,
                params=params,
                headers=HEADERS,
                timeout=7
            )

            res.raise_for_status()
            raw = _regular_session_rows(res.json(), symbol)
            prices = _normalize_price_history(raw, start, cutoff, source,
                                              max_rows, allow_missing_close)
            prices = _repair_repeated_historical_close(code, prices)
            print("CHART COUNT:", code, len(prices), "source:", source)

            if prices:
                print("CHART SNAPSHOT:", code, "date:", prices[-1]["date"],
                      "close:", prices[-1]["close"], "source:", source,
                      "symbol:", symbol, "cutoff:", cutoff.isoformat())
                for item in prices:
                    if item.get("quality_issues"):
                        print("CHART QUALITY:", code, "date:", item["date"],
                              "issues:", ",".join(item["quality_issues"]),
                              "raw_high:", repr(item.get("raw_high"))[:80],
                              "raw_low:", repr(item.get("raw_low"))[:80],
                              "close:", item["close"], "source:", source)
                if cache is not None:
                    cache[key] = prices
                return prices
            empty_suffix = suffix

        except Exception as e:
            failures.append(suffix + "=" + type(e).__name__)

    details = failures + ([empty_suffix + "=no_completed_bars"] if empty_suffix else [])
    if empty_suffix is not None:
        # 완료된 일봉이 없는 것은 오류가 아니다(예: 상장 직후 종목, 전일 마감 기준).
        print("CHART EMPTY:", code, source, "no completed daily bars",
              "(" + ", ".join(details) + ")")
    elif failures:
        print("CHART ERROR:", code, source, ", ".join(failures))

    if cache is not None:
        cache[key] = []
    return []

def moving_average(values, days):
    if len(values) < days:
        return None

    return sum(values[-days:]) / days


def pass_long_term_trend(chart):
    """120일선 데이터가 없거나 아래면 추천 제외. 등급/가산점으로 상쇄하지 않는다."""
    details = chart.get('details', {}) if isinstance(chart, dict) else {}
    if not isinstance(details, dict):
        return False, '120일선 추세 데이터 확인불가'
    values = []
    for key in ('current', 'ma120'):
        value = details.get(key)
        number = to_float(value)
        if isinstance(value, bool) or number is None or not math.isfinite(number) or number <= 0:
            return False, '120일선 추세 데이터 확인불가'
        values.append(number)
    if values[0] < values[1]:
        return False, '120일선 아래'
    return True, '120일선 이상'


def get_chart_score(stock, *, price_cache=None):
    code = stock["code"]
    name = stock.get("name", code)

    print("\n" + "=" * 50)

    print("차트 분석:", name, code)

    history = get_price_history(code, cache=price_cache)

    if len(history) < 60:
        return {
            "score": 0,
            "memo": "차트 데이터 부족",
            "details": {}
        }

    closes = [x["close"] for x in history if x["close"] is not None]

    if not closes:
        return {
            "score": 0,
            "memo": "차트 확인불가",
            "details": {}
        }

    current = closes[-1]

    ma20 = moving_average(closes, 20)
    ma60 = moving_average(closes, 60)
    ma120 = moving_average(closes, 120)

    # 52주는 최근 260개 거래일과 다르다. 최신 완료 거래일을 끝으로
    # 정확히 364일 구간만 사용하고, 그 안의 결측은 계속 판정 보류한다.
    high_end = date.fromisoformat(history[-1]["date"])
    high_start = high_end - timedelta(weeks=52)
    high_rows = [x for x in history
                 if high_start < date.fromisoformat(x["date"]) <= high_end]
    highs = [x["high"] for x in high_rows if x["high"] is not None]
    high_52w = max(highs) if highs and len(highs) == len(high_rows) else None
    high_invalid_dates = [x["date"] for x in high_rows if x["high"] is None]
    print("CHART HIGH WINDOW:", code, "start_exclusive:", high_start.isoformat(),
          "end:", high_end.isoformat(), "rows:", len(high_rows),
          "invalid_dates:", high_invalid_dates, "high:", high_52w)

    score = 0
    memo = []

    # 20일선 돌파/상회
    if ma20:
        if current > ma20:
            score += 5
            memo.append("20일선 위")
        else:
            score -= 3
            memo.append("20일선 아래")

    # 60일선 상회
    if ma60:
        if current > ma60:
            score += 7
            memo.append("60일선 위")
        else:
            score -= 5
            memo.append("60일선 아래")

    # 120일선 상회
    if ma120:
        if current > ma120:
            score += 5
            memo.append("120일선 위")
        else:
            score -= 3
            memo.append("120일선 아래")

    # 52주 고점 대비 낙폭
    high_gap = None

    if high_52w and high_52w > 0:
        high_gap = round((current - high_52w) / high_52w * 100, 2)

        if -25 <= high_gap <= -8:
            score += 10
            memo.append("고점 대비 적당한 조정")
        elif high_gap > -5:
            score -= 5
            memo.append("고점 근처 추격주의")
        elif high_gap < -40:
            score -= 5
            memo.append("장기 약세 주의")

    # 최근 20일 고점 돌파
    if len(closes) >= 21:
        recent_high = max(closes[-21:-1])

        if current > recent_high:
            score += 10
            memo.append("20일 신고가 돌파")

    if not memo:
        memo.append("차트 중립")
    print("CHART RESULT:", name, code, score, memo)
    return {
        "score": score,
        "memo": ", ".join(memo),
        "details": {
            "current": current,
            "price_date": history[-1].get("date"),
            "price_source": history[-1].get("source"),
            "ma20": round(ma20, 2) if ma20 else None,
            "ma60": round(ma60, 2) if ma60 else None,
            "ma120": round(ma120, 2) if ma120 else None,
            "high_52w": high_52w,
            "high_52w_start_exclusive": high_start.isoformat(),
            "high_52w_end": high_end.isoformat(),
            "high_52w_invalid_dates": high_invalid_dates,
            "high_52w_gap": high_gap,
            "price_corrections": [
                {'date': item['date'], **item['price_correction']}
                for item in history if item.get('price_correction')]
        }
    }


def chart_rejection_evidence(chart):
    """Keep the exact price snapshot used by a rejected chart decision."""
    details = chart.get('details', {})
    result = {k: details.get(k) for k in ('price_date', 'price_source')}
    for key in ('current', 'ma120', 'high_52w', 'high_52w_gap'):
        value = details.get(key)
        number = to_float(value)
        result[key] = (number if not isinstance(value, bool) and number is not None
                       and math.isfinite(number) else None)
    return result
