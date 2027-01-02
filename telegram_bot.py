import html
import requests
import time

from config import (
    TELEGRAM_TOKEN,
    TELEGRAM_CHAT_ID,
    DRAWDOWN_WATCH_LIMIT,
    CHASE_WATCH_LIMIT,
    CHASE_FILTER_CHANGE_RATE,

)


def send_message(message):

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}"
        f"/sendMessage"
    )

    data = {

        "chat_id": TELEGRAM_CHAT_ID,

        "text": message,

        "parse_mode": "HTML",

        "disable_web_page_preview": True
    }

    try:

        response = requests.post(
            url,
            data=data,
            timeout=10
        )
        receipt = response.json()
        if response.status_code != 200 or receipt.get('ok') is not True:
            raise RuntimeError('텔레그램 API 전송 거부')
        message_id = receipt.get('result', {}).get('message_id')
        if type(message_id) is not int or message_id <= 0:
            raise RuntimeError('텔레그램 전송 영수증 누락')
        print('TELEGRAM SENT:', message_id, flush=True)
        return message_id

    except Exception:
        # 예외 문자열에는 토큰이 포함된 요청 URL이 들어갈 수 있다.
        raise RuntimeError('텔레그램 전송 실패: API 응답 또는 네트워크 확인 필요') from None


def _format_won(value):
    """가격·거래대금 숫자를 한국어 단위로 보여 준다."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value >= 1_0000_0000_0000:
        return f"{value / 1_0000_0000_0000:.1f}조원"
    if value >= 1_0000_0000:
        return f"{value / 1_0000_0000:,.0f}억원"
    return f"{value:,.0f}원"


def format_drawdown_watch(items):
    """52주 낙폭 관찰 목록 → 텔레그램 문단. 관찰 대상이 없으면 빈 문자열."""
    items = items or []
    if not items:
        return ''
    msg = "📉 52주 -60% 이하 관찰 목록 (추천 탈락 · 반등 탈력 참고)\n"
    shown = items[:DRAWDOWN_WATCH_LIMIT]
    if len(items) > len(shown):
        msg += f"관찰 {len(items)}종목 중 {len(shown)}개 표시\n"
    else:
        msg += f"관찰 {len(items)}종목\n"
    low_trading_value = False
    for item in shown:
        name = html.escape(str(item.get('name') or item.get('code') or '이름 미확인'))
        code = html.escape(str(item.get('code') or '') or '코드 미확인')
        parts = []
        gap = item.get('high_52w_gap')
        if isinstance(gap, (int, float)) and not isinstance(gap, bool):
            parts.append(f"고점 대비 {gap:.1f}%")
        else:
            parts.append('낙폭 확인불가')
        current = _format_won(item.get('current'))
        if current:
            parts.append(f"현재가 {current}")
        trading_value = _format_won(item.get('trading_value'))
        if trading_value:
            parts.append(f"거래대금 {trading_value}")
        else:
            parts.append('거래대금 확인불가')
        if item.get('low_trading_value'):
            low_trading_value = True
            parts.append('30억 미만')
        msg += f"• {name} ({code}) " + ' · '.join(parts) + '\n'
        themes = [str(theme) for theme in (item.get('themes') or []) if theme]
        if themes:
            msg += '   테마: ' + html.escape(', '.join(themes[:3])) + '\n'
    if low_trading_value:
        msg += '30억 미만 거래대금은 유동성 부족 참고\n'
    return msg


def format_chase_watch(items):
    """발송 시점 이미 급등한 종목 → 텔레그램 문단. 대상이 없으면 빈 문자열."""
    items = items or []
    if not items:
        return ''
    msg = (f"🚀 이미 급등 · 관찰 (발송 시점 +{CHASE_FILTER_CHANGE_RATE:g}% 이상 · 정식 추천 제외)\n")
    shown = items[:CHASE_WATCH_LIMIT]
    if len(items) > len(shown):
        msg += f"관찰 {len(items)}종목 중 {len(shown)}개 표시\n"
    else:
        msg += f"관찰 {len(items)}종목\n"
    for item in shown:
        name = html.escape(str(item.get('name') or item.get('code') or '이름 미확인'))
        code = html.escape(str(item.get('code') or '') or '코드 미확인')
        parts = []
        rate = item.get('change_rate')
        if isinstance(rate, (int, float)) and not isinstance(rate, bool):
            if item.get('change_rate_basis') == 'live_intraday':
                parts.append(f"발송 시점 당일 {rate:+.1f}%")
            else:
                parts.append(f"직전 정규장 {rate:+.1f}% (장전·실시간 시세 없음)")
        else:
            parts.append('등락률 확인불가')
        price = item.get('price')
        if isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
            parts.append(f"현재가 {price:,.0f}원")
        msg += f"• {name} ({code}) " + ' · '.join(parts) + '\n'
        themes = [str(theme) for theme in (item.get('themes') or []) if theme]
        if themes:
            msg += '   테마: ' + html.escape(', '.join(themes[:3])) + '\n'
    return msg


def split_message(
    message,
    max_length=3500
):

    result = []

    while len(message) > max_length:

        pos = message.rfind(
            "\n",
            0,
            max_length
        )

        # 줄바꿈이 조각 맨 앞(0)에 있으면 잘라도 진행하지 못해 무한 반복이 된다.
        # 그런 경우는 줄바꿈 대신 max_length에서 자른다.
        if pos <= 0:
            pos = max_length

        result.append(
            message[:pos]
        )

        message = message[pos:]

        # 조각 경계에 남은 줄바꿈은 빈 줄이 따로 보내지지 않도록 넘긴다.
        if message.startswith("\n"):
            message = message[1:]

    result.append(message)

    return result


def send_telegram(
    results,
    project_status
):

    msg = ""

    msg += "🚀 Project ORION\n\n"

    msg += (
        "🇺🇸 미국뉴스 기반\n"
        "🇰🇷 한국증시 AI 탐지\n\n"
    )

    analysis = project_status.get('analysis_status')
    degraded = project_status.get('degraded')
    if degraded == 'krx_unavailable':
        detail = project_status.get('degraded_detail') or {}
        source = detail.get('source')
        if source == 'cache':
            msg += ('⚠️ KRX 종목 목록 확인불가 · 마지막 성공 목록으로 계속 실행\n'
                    f"캐시 기준: {html.escape(str(detail.get('cached_at') or '기록 없음'))}\n"
                    f"시도 {detail.get('attempts', 0)}회 / 사유: {html.escape(str(detail.get('error') or '미상'))}\n")
        else:
            msg += ('⚠️ 이번 실행은 종목 검증을 건너뜀 (KRX 종목 목록·캐시 없음)\n'
                    '뉴스 수집·사건 판정은 계속했으나 국내 종목 검증은 하지 않았습니다.\n'
                    f"시도 {detail.get('attempts', 0)}회 / 사유: {html.escape(str(detail.get('error') or '미상'))}\n")
        msg += '\n'
    if analysis is not None:
        msg += '🔎 이번 실행 분석 결과\n'
        msg += (f"수집 뉴스 {analysis['news_count']}건 / "
                f"핵심 사건 {analysis['strong_event_count']}건\n")
        msg += (f"분석 종목 {analysis['analyzed_count']}개 / "
                f"최종 검증 후보 {analysis['selected_count']}개\n")
        if not analysis['selected_count']:
            if not analysis['analyzed_count']:
                msg += '이번 실행에서는 국내 직접 분석 후보가 연결되지 않았습니다.\n'
            else:
                msg += '이번 실행에서는 최종 검증 기준을 통과한 종목이 없습니다.\n'
        excluded = []
        seen = set()
        for item in analysis.get('excluded', []):
            key = (item['code'], item['reason'])
            if key not in seen:
                seen.add(key)
                excluded.append(item)
        if excluded:
            msg += '\n제외·보류 사유\n'
            for item in excluded[:5]:
                msg += html.escape(f"• {item['name']} ({item['code']}): {item['reason']}") + '\n'
            if len(excluded) > 5:
                msg += f'외 {len(excluded) - 5}개 사유는 운영 로그에 기록했습니다.\n'
        msg += '\n'

    drawdown_watch = format_drawdown_watch(
        (analysis or {}).get('drawdown_watch') or project_status.get('drawdown_watch'))
    if drawdown_watch:
        msg += drawdown_watch + '\n'

    chase_watch = format_chase_watch(
        (analysis or {}).get('chase_watch') or project_status.get('chase_watch'))
    if chase_watch:
        msg += chase_watch + '\n'

    # 섹터 쏠림 레이더는 발화한 날에만('어제의 쏠림' 카드) 붙는다.
    sector_radar = project_status.get('sector_radar') or {}
    for card in sector_radar.get('cards') or []:
        if card:
            msg += card + '\n\n'

    watch = project_status.get('supply_chain_watch', {})
    if watch.get('status') == 'evidence_unavailable':
        msg += "🔎 공급망 자료 확인불가 · 관계 판정 보류\n"
    if watch.get('paths'):
        msg += "🔎 공급망 관찰 — 추천·신규 수주 확정 아님\n"
        msg += f"관찰 경로 {len(watch['paths'])}개 중 최대 5개 표시\n"
        for item in watch['paths'][:5]:
            msg += html.escape(' → '.join(item['path'])) + '\n'
            msg += "기존 관계 원자료 확인 / 이번 사건 매출·이익 귀속 미확정\n"
            if item['knowledge_timing'] == 'retrospective_review':
                msg += "현재 원자료를 검토한 연결이며 당시 탐지 실적이 아닙니다.\n"
            msg += '<a href="' + html.escape(item['event_link'], quote=True) + '">미국 사건 원문</a>\n'
            for edge in item['evidence']:
                msg += '<a href="' + html.escape(edge['source_url'], quote=True) + '">관계 근거</a> (' + html.escape(edge['published_on']) + ')\n'
            orders = item.get('order_review', {})
            if orders.get('documented_orders'):
                msg += "개별 주문 문서 확인 / 이 미국 사건과의 인과·매출 인식은 미확정\n"
                for order in orders['documented_orders'][:2]:
                    msg += html.escape(f"계약금액 {order['amount']:,} {order['currency']} / 주문일 {order['ordered_on']}") + '\n'
                    if order['knowledge_timing'] == 'retrospective_review':
                        msg += "사후 확인 문서이며 당시 탐지 실적이 아닙니다.\n"
                    msg += '<a href="' + html.escape(order['source_url'], quote=True) + '">개별 주문 근거</a>\n'
            elif orders:
                msg += "대조 가능한 개별 주문 원자료 미확인 — 주문 없음 판정 아님\n"
        msg += '\n'

    for theme_data in results:

        theme = theme_data["theme"]
        ranked = theme_data["ranked"]

        msg += (
            f"🔥 {theme['name']}\n"
        )

        msg += (
            f"📊 사건점수 "
            f"{theme['score']}\n"
        )

        msg += (
            f"🧠 "
            f"{theme['reason']}\n\n"
        )
        
        msg += (
            f"🔎 검증 후보 TOP{min(len(ranked), 5)}\n"
        )

        for i, stock in enumerate(
            ranked[:5],
            1
        ):

            msg += (
                f"{i}. "
                f"{stock['grade']} "
                f"{stock['name']} "
                f"({stock['code']})\n"
            )

            msg += (
                f"   정렬점수(수익확률 아님) "
                f"{stock['final_score']}\n"
            )

            quote = stock.get('signal_quote') if isinstance(stock, dict) else None
            if isinstance(quote, dict) and isinstance(quote.get('price'), (int, float)) \
                    and not isinstance(quote.get('price'), bool):
                line = f"   발송 시점가 {quote['price']:,.0f}원"
                rate = quote.get('change_rate')
                if isinstance(rate, (int, float)) and not isinstance(rate, bool):
                    line += f" (당일 {rate:+.2f}%)"
                msg += line + '\n'
            elif isinstance(quote, dict) and quote.get('reason') in (
                    'pre_market_before_open', 'no_today_trade'):
                msg += "   장전·휴장 발송 · 실시간 체결가 없음(당일 시가 기준 평가)\n"

            if stock["reason"]:

                msg += (
                    "   ✔ "
                    + ", ".join(
                        stock["reason"]
                    )
                    + "\n"
                )

        msg += "\n"

        msg += (
            "📰 핵심 뉴스\n"
        )

        seen_titles = set()
        unique_articles = []

        for article in theme["articles"]:
            title = article.get("title", "").strip()
            link = article.get("link", "").strip()

            key = link or title

            if not key:
                continue

            if key in seen_titles:
                continue

            seen_titles.add(key)
            unique_articles.append(article)
        for article in unique_articles[:3]:

            if (
                article["market"]
                == "US"
            ):
                flag = "🇺🇸"
            else:
                flag = "🇰🇷"

            title = html.escape(

                article.get("title", "")

            )

            link = article.get(

                "link",

                ""

            )

            if link:

                msg += (

                    f'{flag} '

                    f'<a href="{link}">{title}</a>\n'

                )

            else:

                 msg += (

                     f"{flag} "

                     f"{title}\n"

                 )

        msg += (
            "\n━━━━━━━━━━━━━━\n\n"
        )

    msg += (
        "📊 프로젝트 현황\n\n"
    )

    msg += (
        f"기록 확인일수 : "
        f"{project_status['saved_days']}일\n"
    )

    msg += (
        f"누적 추천테마 : "
        f"{project_status['saved_themes']}개\n"
    )
    msg += "날짜·테마 중복 제외 / 남아 있는 기록 기준\n"

    msg += (
        "\n🤖 "
        "미국의 돈의 흐름을 읽고\n"
    )

    msg += (
        "한국의 다음 대장주를 찾습니다."
    )

    messages = split_message(
        msg
    )

    for part in messages:

        send_message(
            part
        )

        time.sleep(0.5)
