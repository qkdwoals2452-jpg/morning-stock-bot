"""장중 DART 수주·실적·CAPEX 공시를 얇게 감시해 텔레그램으로 알린다.

- dart_disclosure_scanner의 '엄선 3대 공시' 분류·상장사 확인 규칙을 그대로 쓴다.
  점수·추천은 만들지 않으며, 정식 검증은 다음 정규 스캔(main.py)이 맡는다.
- 상태 파일(data/dart_intraday_state.json)에 날짜별 접수번호(rcept_no)를 보관해
  같은 공시를 두 번 알리지 않는다.
- 하루 첫 실행이 장 시작(09:00 KST) 전이면 그때까지의 공시는 기준선으로만 기록하고
  알리지 않는다(08:20 장 전 정규 스캔이 정식 검증을 맡는다).
- DART 조회 실패·키 없음은 상태를 바꾸지 않고 조용히 끝낸다(fail-safe).
"""
import html
import json
import os
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from backtest_engine import fetch_live_quote
from dart_disclosure_scanner import (collect_disclosures, display_report_name,
                                     fetch_dart_rows)
from telegram_bot import send_message

KST = ZoneInfo("Asia/Seoul")
STATE_PATH = os.path.join("data", "dart_intraday_state.json")
STATE_VERSION = 1
MARKET_OPEN = time(9, 0)
MAX_ALERTS_PER_RUN = 10
RETENTION_DAYS = 3

KIND_LABELS = {
    "CONTRACT": "수주·공급계약",
    "EARNINGS": "실적·손익구조",
    "CAPEX": "시설투자",
}


def empty_state():
    return {"version": STATE_VERSION, "baseline_date": None, "seen": {}}


def load_state(path=STATE_PATH):
    """상태 파일을 읽는다. 없음·손상은 빈 상태로 시작한다(자동 초기화는 여기서만)."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError, TypeError):
        return empty_state()
    if (not isinstance(state, dict) or state.get("version") != STATE_VERSION
            or not isinstance(state.get("seen"), dict)):
        return empty_state()
    return state


def save_state(state, path=STATE_PATH):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    temporary = f"{path}.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def prune_seen(state, today):
    cutoff = (today - timedelta(days=RETENTION_DAYS)).isoformat()
    state["seen"] = {day: receipts for day, receipts in (state.get("seen") or {}).items()
                     if isinstance(day, str) and day >= cutoff}


def _price_line(quote):
    if not isinstance(quote, dict):
        return None
    price = quote.get("price")
    if isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0:
        return "현재가 확인불가(장전·휴장 등 실시간 체결가 없음)"
    line = f"현재가 {price:,.0f}원"
    rate = quote.get("change_rate")
    if isinstance(rate, (int, float)) and not isinstance(rate, bool):
        line += f" (당일 {rate:+.2f}%)"
    return line


def format_alert(article, quote=None):
    """DART 공시 1건 → 텔레그램 HTML 알림."""
    kind = str(article.get("disclosure_kind") or "").upper()
    label = KIND_LABELS.get(kind, "주요 공시")
    name = html.escape(str(article.get("corp_name") or "이름 미확인"))
    code = html.escape(str(article.get("stock_code") or "코드 미확인"))
    report = html.escape(display_report_name(article.get("report_name")))
    lines = ["⚡ ORION 장중 DART 공시", f"🏷 {label}", "",
             f"📄 {name} ({code})", report, ""]
    price_line = _price_line(quote)
    if price_line:
        lines.append(price_line)
    link = str(article.get("link") or "").strip()
    if link:
        lines.append(f'<a href="{html.escape(link, quote=True)}">DART 공시 원문 보기</a>')
    lines.append("※ 자동 감지 1차 알림 · 점수·추천 아님(정식 검증은 다음 정규 스캔)")
    return "\n".join(lines)


def check(now=None, *, fetch=None, collect=None, send=None, quote_fetcher=None,
          state_path=STATE_PATH):
    """오늘 새로 접수된 엄선 DART 공시를 확인해 새 건만 알린다."""
    fetch = fetch or fetch_dart_rows
    collect = collect or collect_disclosures
    send = send or send_message
    quote_fetcher = quote_fetcher or fetch_live_quote
    now = now or datetime.now(KST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=KST)
    now = now.astimezone(KST)
    today = now.date()
    day_key = today.isoformat()
    state = load_state(state_path)
    prune_seen(state, today)
    seen_today = state["seen"].setdefault(day_key, [])
    seen_set = set(str(receipt) for receipt in seen_today)
    report = {"date": day_key, "status": "ok", "selected": 0, "baseline": False,
              "baseline_count": 0, "alerts": 0, "failed": 0}

    diagnostics = {}
    rows = fetch(bgn_de=today.strftime("%Y%m%d"), end_de=today.strftime("%Y%m%d"),
                 today=today, status=diagnostics)
    if not diagnostics.get("ok"):
        report["status"] = "unavailable"
        print("DART INTRADAY SKIP: 조회 실패 또는 API 키 없음", diagnostics)
        return report

    articles = collect(rows=rows, today=today)
    articles = [article for article in (articles or [])
                if isinstance(article, dict) and str(article.get("rcept_no") or "").strip()]
    report["selected"] = len(articles)
    new_articles = [article for article in articles
                    if str(article.get("rcept_no")) not in seen_set]

    first_run_today = state.get("baseline_date") != day_key
    if first_run_today:
        state["baseline_date"] = day_key
    if first_run_today and now.time() < MARKET_OPEN:
        # 장 시작 전 하루 첫 실행: 그때까지의 공시는 기준선으로만 기록한다.
        for article in new_articles:
            seen_today.append(str(article.get("rcept_no")))
        save_state(state, state_path)
        report["baseline"] = True
        report["baseline_count"] = len(new_articles)
        print("DART INTRADAY BASELINE:", json.dumps(report, ensure_ascii=False))
        return report

    changed = first_run_today
    alerts = 0
    for article in new_articles:
        if alerts >= MAX_ALERTS_PER_RUN:
            report["capped"] = True
            break
        receipt = str(article.get("rcept_no"))
        quote = None
        try:
            quote = quote_fetcher(str(article.get("stock_code") or ""))
        except Exception as exc:
            print("DART INTRADAY QUOTE ERROR:", type(exc).__name__)
        try:
            send(format_alert(article, quote))
        except Exception as exc:
            report["failed"] += 1
            print("DART INTRADAY SEND FAILED:", receipt, type(exc).__name__)
            continue
        seen_today.append(receipt)
        seen_set.add(receipt)
        alerts += 1
        changed = True
        # 전송 성공 즉시 기록해 다음 실행에서 같은 공시를 다시 보내지 않는다.
        save_state(state, state_path)
    state["seen"][day_key] = seen_today
    if changed:
        save_state(state, state_path)
    report["alerts"] = alerts
    print("DART INTRADAY RESULT:", json.dumps(report, ensure_ascii=False))
    return report


if __name__ == "__main__":
    check()
