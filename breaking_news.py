"""Live RSS event alerts. Durable outbox reservations precede Telegram requests.

The dedicated state branch is serialized by the workflow. A crash during an API
request leaves an uncertain delivery for operator review, never an automatic resend.
"""
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from event_engine import build_events
from event_identity_engine import canonical_link, same_event
from news_engine import get_us_news, get_korea_news
from telegram_bot import send_message
from breaking_event_gate import headline_action
from company_identity_engine import COMPANY_ALIASES, EN_COMPANY_ALIASES, has_company_mention

UTC = timezone.utc
KST = ZoneInfo('Asia/Seoul')
ALERT_TYPES = {'CAPEX', 'CONTRACT', 'M&A', 'EARNINGS', 'PRODUCTION', 'POLICY', 'FOMC'}
# INCIDENT(해킹·유출·보안 규제, 점수 60 상한) · GEOPOLITICAL(군사 공습·타격) ·
# DEFENSE_ORDER(국방 R&D·전술통신·자율전투 협약·수주)는 단독 즉시 발송 대상이 아니라
# 섹터 레이더 촉매로만 쓰는 관측용 유형이다. 5분 속보로 보내지 않는다.
RADAR_OBSERVED_TYPES = {'INCIDENT', 'GEOPOLITICAL', 'DEFENSE_ORDER'}
TYPES = ALERT_TYPES | RADAR_OBSERVED_TYPES
BOOTSTRAP_MINUTES = 30
RETENTION_DAYS = 7
# 전송 원장 고착 복구: 30분이 지나도 결과가 없는 예약은 미확정으로 확정하고,
# 오래된 미확정 알림은 한 번만 재전송 시도한 뒤 종결한다.
STALL_MINUTES = 30
RECOVERY_MAX_ATTEMPTS = 1
STALE_AFTER = timedelta(hours=24)
HANGUL = re.compile(r'[가-힣]')

# 국내 영향 판단용 작은 별칭표(영문 기사에 등장하는 한국 상장사).
_KR_TERMS = None

# 국내 상장사 직접 연결(candidate_codes)이나 의도된 촉매가 없어
# '분석 종목 0개' 후속 알림만 낳는 1차 속보를 막는 사전 점검.
# 거시(FOMC·POLICY)와 레이더 관측 유형(INCIDENT·GEOPOLITICAL·DEFENSE_ORDER)은 예외다.
_LINK_EXCEPTION_TYPES = frozenset(
    {'FOMC', 'POLICY', 'INCIDENT', 'GEOPOLITICAL', 'DEFENSE_ORDER'})
_LINK_STOCKS = None


def link_stocks():
    """직접 연결 점검용 KRX 종목 목록(저장 스냅샷). 네트워크 조회는 하지 않는다."""
    global _LINK_STOCKS
    if _LINK_STOCKS is not None:
        return _LINK_STOCKS
    stocks = []
    try:
        from stock_engine import load_cached_stocks
        stocks = load_cached_stocks() or []
    except Exception:
        stocks = []
    if not stocks:
        try:
            from stock_engine import cache_path
            payload = json.loads(cache_path().read_text())
            raw = payload.get('stocks') if isinstance(payload, dict) else None
            if isinstance(raw, list):
                stocks = raw
        except (OSError, ValueError, TypeError, AttributeError):
            stocks = []
    entries = []
    for stock in stocks:
        if not isinstance(stock, dict):
            continue
        name = str(stock.get('name') or '').strip()
        code = str(stock.get('code') or '').strip()
        if not name or not code:
            continue
        terms = {name.casefold()}
        terms.update(str(alias).casefold() for alias in COMPANY_ALIASES.get(name, ()))
        terms.update(str(alias).casefold() for alias in EN_COMPANY_ALIASES.get(name, ()))
        entries.append(({'name': name, 'code': code,
                         'sector': str(stock.get('sector') or '')},
                        tuple(term for term in terms if term)))
    _LINK_STOCKS = entries
    return entries


def _quick_stock_candidates(articles):
    """문자열 사전 필터로 후보 종목만 추린다(정확한 판정은 find_direct_mentions)."""
    text = ' '.join(
        f"{article.get('title', '')} {article.get('summary', '')}"
        for article in articles).casefold()
    return [stock for stock, terms in link_stocks()
            if any(term in text for term in terms)]


def domestic_listed_codes(event):
    """사건 기사에 직접 등장하는 국내 상장사 후보 종목코드.

    main.run 분석 경로의 candidate_codes와 같은 기준이다.
    1) 기사 당사자 관계가 확인된 6자리 종목코드(DIRECT_EVENT 경로)
    2) 명시 분석 테마 기사에 직접 언급된 상장사(테마 경로)
    """
    articles = [article for article in (event.get('articles') or [])
                if isinstance(article, dict)]
    if not articles:
        return []
    candidates = _quick_stock_candidates(articles)
    if not candidates:
        return []
    from stock_engine import find_direct_mentions
    from impact_engine import assess_company_event_relation
    from theme_engine import THEME_ARTICLE_KEYWORDS, article_matches_theme

    mentions = find_direct_mentions({'articles': articles}, candidates, articles)
    codes = set()
    for stock in candidates:
        if stock['name'] not in mentions:
            continue
        if re.fullmatch(r'[0-9]{6}', stock['code']) and any(
                assess_company_event_relation(stock, [article]).get('pass')
                for article in articles):
            codes.add(stock['code'])
    for article in articles:
        if not any(article_matches_theme(name, article)
                   for name in THEME_ARTICLE_KEYWORDS):
            continue
        found = find_direct_mentions({'articles': [article]}, candidates, [article])
        codes.update(stock['code'] for stock in candidates if stock['name'] in found)
    return sorted(codes)


def radar_catalyst(event, now=None):
    """사건 기사가 섹터 레이더(5개 테마) 촉매 뉴스에 해당하는지 확인한다."""
    articles = [article for article in (event.get('articles') or [])
                if isinstance(article, dict)]
    if not articles:
        return False
    try:
        from sector_radar_engine import THEME_UNIVERSES, match_catalyst_news
    except Exception:
        return False
    now = now or datetime.now(UTC)
    return any(match_catalyst_news(articles, theme, now)
               for theme in THEME_UNIVERSES.values())


def alert_anchor(event, now=None):
    """1차·2차 알림 자격의 최소 연결 근거.

    국내 상장사 직접 매칭(candidate_codes)이나 의도된 예외(거시 FOMC·POLICY,
    지정학·국방 레이더 유형, 섹터 레이더 촉매)가 없으면 ''을 돌려준다.
    """
    if event.get('event_type') in _LINK_EXCEPTION_TYPES:
        return 'EXCEPTION_TYPE'
    if radar_catalyst(event, now):
        return 'RADAR_CATALYST'
    if domestic_listed_codes(event):
        return 'DOMESTIC_LISTED'
    return ''


def korean_company_terms():
    """영문 기사에서도 확인할 수 있는 한국 상장사 이름·별칭(소량)."""
    global _KR_TERMS
    if _KR_TERMS is None:
        terms = set()
        for official, aliases in COMPANY_ALIASES.items():
            terms.add(official)
            terms.update(aliases)
        try:
            from supply_chain_engine import load_supply_chain_evidence
            book = load_supply_chain_evidence() or {}
            for entity in (book.get('entities') or {}).values():
                if isinstance(entity, dict) and entity.get('country') == 'KR':
                    terms.update(alias for alias in (entity.get('aliases') or [])
                                 if isinstance(alias, str))
        except Exception:
            pass
        _KR_TERMS = sorted((term for term in terms if term and len(term) >= 2
                            and (HANGUL.search(term) or len(term) >= 4)),
                           key=len, reverse=True)
    return _KR_TERMS


def _term_in_text(term, text):
    """한국어 이름은 경계 검사, 영문 별칭은 단어 경계·대소문자 무시."""
    if HANGUL.search(term):
        return has_company_mention(term, text)
    return bool(re.search(r'(?<![A-Za-z0-9])' + re.escape(term) + r'(?![A-Za-z0-9])',
                          text, re.I))


def domestic_evidence(event):
    """1차 알림 자격: 한국 종목 연결 또는 유의미한 국내 영향 근거.

    제목이 영어뿐이고 한국 상장사 이름도 없는 사건(예: 미국 소형주 M&A)은
    알림하지 않는다. 국내 영향은 ①국내 시장 기사 ②한국어 본문
    ③한국 상장사 이름·별칭 등장 ④금리·관세 같은 공식 거시 사건으로만 인정한다.
    """
    if event.get('event_type') in {'FOMC', 'POLICY'}:
        return 'MACRO_EVENT'
    for article in event.get('articles', []):
        source = str(article.get('source') or '')
        if source.startswith('FED_') or source.startswith('BLS_'):
            return 'OFFICIAL_MACRO'
        if article.get('market') == 'KR':
            return 'KR_MARKET'
        text = f"{article.get('title', '')} {article.get('summary', '')}"
        if HANGUL.search(text):
            return 'KOREAN_TEXT'
        for term in korean_company_terms():
            if _term_in_text(term, text):
                return 'KOREAN_COMPANY_MENTION'
    return ''


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        # Unknown zones must not turn an old Korean article into a breaking story.
        return stamp.astimezone(UTC) if stamp.tzinfo else None
    except (ValueError, TypeError):
        return None


def article_time(article):
    return timestamp(article.get('published_at'))


def qualified(event):
    event_type = event.get('event_type')
    # 레이더 관측 전용 유형(INCIDENT·GEOPOLITICAL·DEFENSE_ORDER)은 점수와 무관하게
    # 단독 속보로 발송하지 않는다.
    if event_type in RADAR_OBSERVED_TYPES:
        return False
    return (event.get('event_score', 0) >= 70 and event_type in ALERT_TYPES
            and headline_action(event)
            and bool(domestic_evidence(event))
            and event.get('evidence_strength') in {'STRONG', 'MEDIUM'}
            and (event_type != 'EARNINGS'
                 or event.get('evidence_strength') == 'STRONG'))


def equivalent(left, right):
    if left.get('event_type') != right.get('event_type'):
        return False
    if left.get('event_key') and left['event_key'] == right.get('event_key'):
        return True
    # Require pairwise agreement so a vague article cannot bridge different deals.
    a, b = left.get('articles', []), right.get('articles', [])
    return bool(a and b and all(same_event(x, y) for x in a for y in b))


def escaped(value, limit=500):
    return html.escape(html.unescape(str(value or ''))[:limit])


def notice(event, now):
    article = max(event['articles'], key=article_time)
    published = article_time(article)
    label = '새 뉴스 감지' if now - published <= timedelta(minutes=30) else '지연 발견 뉴스'
    chat_stamp = timestamp(article.get('kakao_posted_at'))
    chat_line = f'카톡 게시: {chat_stamp.astimezone(KST):%m/%d %H:%M} KST\n' if chat_stamp else ''
    return (f'🚨 ORION {label} · 1차\n\n'
            f"{escaped(event['event_title'])}\n\n"
            f"유형: {escaped(event['event_type'])} / 사건 점수 {event['event_score']}\n"
            f"기사 근거: {escaped(event['evidence_strength'])}\n"
            f"발행: {published.astimezone(KST):%m/%d %H:%M} KST\n"
            f"감지: {now.astimezone(KST):%m/%d %H:%M} KST\n"
            f"{chat_line}"
            f"출처: {escaped(article.get('source'))}\n"
            f'<a href="{html.escape(canonical_link(article["link"]), quote=True)}">원문 보기</a>\n\n'
            '기사 기반 알림입니다. 국내 종목 연결과 재무·가격 조건을 추가 검증합니다.')


def connection_diagnosis(event, watch):
    """Explain the evidence gap without inventing a listed beneficiary."""
    if event.get('event_type') == 'M&A':
        return '인수 사건: 피인수기업·거래 상대방의 국내 상장사 연결 근거가 확보되지 않았습니다.'
    labels = {
        'no_spending_evidence': '기사에서 설비투자·생산·공급 지출 근거를 확인하지 못했습니다.',
        'no_reviewed_spending_actor': '기사의 지출 주체와 연결할 공식 공급망 검토본이 확보되지 않았습니다.',
        'no_verified_listed_supplier_path': '검토한 지출 주체에서 국내 상장 공급사까지 유효한 근거 경로를 찾지 못했습니다.',
        'event_input_unverified': '기사 발행 시점·원문 또는 실제 사건 근거 확인이 필요합니다.',
    }
    for item in watch.get('event_assessments', []):
        if item.get('event_key') == event.get('event_key') and item.get('event_key'):
            reason = labels.get(item.get('stage'))
            if reason:
                return reason
    return ''


def unique_excluded(items):
    """같은 종목·사유가 여러 분석 경로에서 반복 수집돼도 한 번만 남긴다."""
    result, seen = [], set()
    for item in items:
        key = (item.get('code'), item.get('reason'))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def followup(event, results, status, failed=False):
    message = f'🔎 ORION 후속 검증 · 2차\n\n{escaped(event["event_title"])}\n\n'
    if failed:
        return message + '외부 데이터 조회·분석이 3회 실패했습니다. 종목 검증 보류로 기록했으며 운영 확인이 필요합니다.'
    analysis = status['analysis_status']
    message += (f"분석 종목 {analysis['analyzed_count']}개 / "
                f"검증 통과 {analysis['selected_count']}개\n")
    connections = analysis.get('connections', [])
    for item in connections[:2]:
        role = '기사상 사건 주체' if item['role'] == 'EVENT_ACTOR' else '기사상 거래 상대방'
        message += escaped(f"연결 근거: {item['name']} ({item['code']}) · {role}", 180) + '\n'
        for proof in item.get('evidence', [])[:1]:
            amounts = proof.get('amount_text', [])
            if amounts:
                message += '기사 기재 금액: ' + escaped(', '.join(amounts[:2]), 80) + '\n'
            url = canonical_link(proof.get('link'))
            if url:
                message += '<a href="' + html.escape(url, quote=True) + '">사건 당사자 근거 원문</a>\n'
    if connections:
        message += '기사상 거래 연결이며 계약별 매출 인식·이익 효과는 별도 검증이 필요합니다.\n'
    seen = set()
    for block in results:
        for stock in block.get('ranked', []):
            if stock['code'] not in seen and len(seen) < 5:
                seen.add(stock['code'])
                message += escaped(f"• {stock['name']} ({stock['code']}): {stock['final_score']}점") + '\n'
    if not analysis['selected_count']:
        message += ('국내 직접 분석 후보가 연결되지 않았습니다.\n' if not analysis['analyzed_count']
                    else '최종 검증 조건을 통과한 종목이 없습니다.\n')
    for item in unique_excluded(analysis.get('excluded', []))[:5]:
        message += escaped(f"• {item['name']} ({item['code']}): {item['reason']}", 220) + '\n'
        proof = item.get('evidence', {})
        if proof and proof.get('current') is not None:
            values = [f"종가 {proof['current']:,.0f}원"]
            for key, label in (('ma120', '120일선'), ('high_52w', '52주 고점')):
                if proof.get(key) is not None:
                    values.append(f"{label} {proof[key]:,.2f}원" if key == 'ma120' else f"{label} {proof[key]:,.0f}원")
            if proof.get('high_52w_gap') is not None:
                values.append(f"고점 대비 {proof['high_52w_gap']:.2f}%")
            message += escaped(f"{proof.get('price_date', '')} 정규장 일봉 · " + ' / '.join(values), 240) + '\n'

    watch = status.get('supply_chain_watch', {})
    paths = watch.get('paths', [])
    if not analysis['analyzed_count'] and not paths and watch.get('status') != 'evidence_unavailable':
        diagnosis = connection_diagnosis(event, watch)
        if diagnosis:
            message += '\n연결 진단: ' + escaped(diagnosis, 250) + '\n'
            message += '근거 미확보는 실제 거래 관계가 없다는 뜻은 아닙니다.\n'
    if status.get('supply_chain_watch', {}).get('status') == 'evidence_unavailable':
        message += '\n공급망 자료 확인불가 · 관계 판정 보류\n'
    for path in paths[:3]:
        message += '\n공급망 관찰: ' + escaped(' → '.join(path['path']), 200) + '\n'
        message += '기존 거래 관계만 확인. 이번 사건의 신규 수주·매출·이익 귀속은 미확정입니다.\n'
        for edge in path.get('evidence', [])[:2]:
            url = canonical_link(edge.get('source_url'))
            if url:
                message += '<a href="' + html.escape(url, quote=True) + '">관계 근거 원자료</a>\n'
    message += '\n가격 조건은 최근 정규장 일봉 기준이며 실시간 체결가 검증은 아닙니다.'
    if len(message) > 3500:
        # Rebuild complete HTML fragments; never slice an anchor or escaped entity.
        message = ('🔎 ORION 후속 검증 · 2차\n\n' + escaped(event['event_title'])
                   + f"\n\n분석 종목 {analysis['analyzed_count']}개 / 검증 통과 {analysis['selected_count']}개\n")
        for block in results[:2]:
            for stock in block.get('ranked', [])[:2]:
                message += escaped(f"• {stock['name']} ({stock['code']}): {stock['final_score']}점", 160) + '\n'
        for item in unique_excluded(analysis.get('excluded', []))[:3]:
            message += escaped(f"• {item['name']} ({item['code']}): {item['reason']}", 160) + '\n'
        message += '\n상세 거래 근거는 1차 알림의 원문을 확인하세요. 매출·이익 귀속은 별도 검증이 필요합니다.\n가격 조건은 최근 정규장 일봉 기준입니다.'
    return message


class GitState:
    """Persist to a separate branch; failed pushes prohibit external sends."""
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / 'data/breaking_state.json'

    def load(self):
        if not self.path.exists():
            return {'version': 1, 'records': [], 'activation': {'phase': 'ready'}}
        state = json.loads(self.path.read_text())
        if state.get('version') != 1 or not isinstance(state.get('records'), list):
            raise RuntimeError('속보 상태 파일 검증 실패: 자동 초기화 금지')
        return state

    def save(self, state):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n')
        temporary.replace(self.path)
        def git(*args):
            result = subprocess.run(['git', '-C', str(self.directory), *args],
                                    capture_output=True, check=False)
            if result.returncode:
                raise RuntimeError('속보 상태 Git 저장 실패: 전송 중단')
        git('add', '--', 'data/breaking_state.json')
        changed = subprocess.run(['git', '-C', str(self.directory), 'diff', '--cached', '--quiet'])
        if changed.returncode == 1:
            git('-c', 'user.name=github-actions[bot]', '-c',
                'user.email=41898282+github-actions[bot]@users.noreply.github.com',
                'commit', '-m', 'chore: checkpoint live news alerts [skip ci]')
        elif changed.returncode:
            raise RuntimeError('속보 상태 변경 검사 실패')
        # Also push an existing local commit after a previous transient push failure.
        git('push', 'origin', 'HEAD:refs/heads/orion-alert-state')


def deliver(slot, message, state, save, send, now=None):
    now = now or datetime.now(UTC)
    if slot.get('phase') != 'ready':
        return False
    slot['phase'] = 'sending'
    slot['phase_at'] = now.isoformat()
    slot['delivery_key'] = hashlib.sha256(message.encode()).hexdigest()[:20]
    slot.pop('recovery', None)
    try:
        save(state)  # Durable reservation before issuing any Telegram request.
    except Exception:
        # No external request was issued, even if the reservation push succeeded.
        slot['phase'] = 'ready'
        slot['phase_at'] = now.isoformat()
        raise
    print('BREAKING DELIVERY RESERVED:', slot['delivery_key'], flush=True)
    try:
        receipt = send(message)
    except Exception:
        slot['phase'] = 'uncertain'
        slot['phase_at'] = datetime.now(UTC).isoformat()
        save(state)
        print('BREAKING DELIVERY UNCERTAIN: 자동 재전송 없이 별도 확인 필요')
        return False
    slot['phase'] = 'sent'
    slot['phase_at'] = datetime.now(UTC).isoformat()
    if type(receipt) is int and receipt > 0:
        slot['message_id'] = receipt
        print('BREAKING DELIVERY ACK:', slot['delivery_key'], receipt, flush=True)
    # A transient checkpoint error must never reissue the Telegram request.
    for attempt in range(3):
        try:
            save(state)
            return True
        except Exception:
            if attempt == 2:
                raise
            time.sleep(1)


def recover_stalled(state, now, minutes=STALL_MINUTES):
    """전송 원장 고착 정리.

    - `sending`이 30분 넘게 지속: 요청 결과를 모르므로 자동 재전송 없이 `uncertain`.
    - `uncertain`이 30분 넘게 지속: 24시간 안의 알림은 **한 번만** 재전송(`ready`),
      그보다 오래됐거나 이미 한 번 재시도한 건은 `failed`로 종결한다.
    - 시각 기록이 없는 예전 상태 파일은 고착으로 보고 같은 규칙을 적용한다.
    """
    counts = {'stalled': 0, 'retried': 0, 'failed': 0}
    slots = [('activation', state.setdefault('activation', {'phase': 'ready'}), None)]
    for record in state.get('records', []):
        slots.append(('notice', record.get('notice', {}), record))
        slots.append(('analysis', record.get('analysis', {}), record))
    for _, slot, record in slots:
        phase = slot.get('phase')
        if phase not in {'sending', 'uncertain'}:
            continue
        since = timestamp(slot.get('phase_at'))
        if since is None and record is not None:
            since = timestamp(record.get('seen_at'))
        age = now - since if since else STALE_AFTER * 2
        if age < timedelta(minutes=minutes):
            continue
        record_age = (now - timestamp(record.get('seen_at'))
                      if record and timestamp(record.get('seen_at')) else timedelta(0))
        if phase == 'sending':
            slot['phase'] = 'uncertain'
            slot['phase_at'] = now.isoformat()
            slot['recovery'] = 'reservation_expired'
            counts['stalled'] += 1
        elif (record_age > STALE_AFTER
              or slot.get('recovery_count', 0) >= RECOVERY_MAX_ATTEMPTS):
            slot['phase'] = 'failed'
            slot['phase_at'] = now.isoformat()
            slot['recovery'] = ('stale_after_24h' if record_age > STALE_AFTER
                                else 'retry_exhausted')
            counts['failed'] += 1
        else:
            slot['phase'] = 'ready'
            slot['phase_at'] = now.isoformat()
            slot['recovery_count'] = slot.get('recovery_count', 0) + 1
            slot['recovery'] = 'retry_once'
            counts['retried'] += 1
    if any(counts.values()):
        print('BREAKING LEDGER RECOVERY:', json.dumps(counts, ensure_ascii=False))
    return counts


def scan(state, news, now):
    """Queue newly discovered qualifying events; never replay bootstrap history."""
    initialized = bool(state.get('initialized_at'))
    cutoff = now - timedelta(days=RETENTION_DAYS)
    terminal = {'sent', 'baseline', 'suppressed', 'failed'}
    # Keep unresolved records even past retention for explicit operator review.
    # 종결(failed)된 기록은 보관 기간이 지나면 정리한다.
    state['records'] = [r for r in state['records'] if timestamp(r['seen_at']) >= cutoff
                        or r['notice']['phase'] not in terminal
                        or (r['notice']['phase'] == 'sent'
                            and r['analysis']['phase'] not in terminal)]
    dated = [a for a in news if article_time(a) and canonical_link(a.get('link'))
             and timedelta(0) <= now - article_time(a) <= timedelta(hours=36)]
    added = baseline = 0
    for event in build_events(dated):
        if event.get('event_type') in RADAR_OBSERVED_TYPES:
            # 레이더 관측 전용 유형은 단독 속보로 보내지 않고 섹터 레이더 촉매로만 관측한다.
            print('BREAKING RADAR-ONLY OBSERVE:', event.get('event_type'),
                  event.get('event_score'), event.get('event_title', '')[:200])
            continue
        if not headline_action(event):
            print('BREAKING HEADLINE REJECT:', event.get('event_type'), event.get('event_title', '')[:200])
        if not qualified(event):
            if headline_action(event) and not domestic_evidence(event):
                print('BREAKING DOMESTIC REJECT:', event.get('event_type'),
                      event.get('event_title', '')[:200])
            continue
        if any(equivalent(event, r['event']) for r in state['records']):
            continue
        anchor = alert_anchor(event, now)
        if not anchor:
            # 국내 상장사 직접 연결·의도된 촉매가 없으면 1차·2차 알림을 보내지 않는다.
            print('BREAKING NO-LINK SKIP:', event.get('event_type'),
                  event.get('event_score'), event.get('event_title', '')[:200])
            continue
        latest = max(article_time(a) for a in event['articles'])
        old = not initialized and now - latest > timedelta(minutes=BOOTSTRAP_MINUTES)
        record = {'id': hashlib.sha256(event['event_key'].encode()).hexdigest()[:16],
                  'seen_at': now.isoformat(), 'event': event,
                  'notice': {'phase': 'baseline' if old else 'ready', 'phase_at': now.isoformat()},
                  'analysis': {'phase': 'ready', 'attempts': 0, 'phase_at': now.isoformat()}}
        state['records'].append(record)
        baseline += int(old)
        added += int(not old)
    state.setdefault('initialized_at', now.isoformat())
    return added, baseline


def analyze(event):
    from main import run
    return run(news_override=event['articles'], notify=False, track_history=False)


def incomplete_reference_data(status):
    excluded = status.get('analysis_status', {}).get('excluded', [])
    return (any(item.get('stage') == 'business_data' for item in excluded)
            or status.get('supply_chain_watch', {}).get('status') == 'evidence_unavailable')


def process(state, save, news, now=None, send=send_message, analyze_event=analyze):
    now = now or datetime.now(UTC)
    recovery = recover_stalled(state, now)
    for record in state['records']:
        if record['notice']['phase'] != 'ready':
            continue
        qualified_event = qualified(record['event'])
        if qualified_event and alert_anchor(record['event'], now):
            continue
        record['notice']['phase'] = 'suppressed'
        record['notice']['phase_at'] = now.isoformat()
        record['analysis']['phase'] = 'suppressed'
        record['analysis']['phase_at'] = now.isoformat()
        if qualified_event:
            print('BREAKING NO-LINK SUPPRESS:', record.get('id'),
                  record['event'].get('event_title', '')[:200])
    added, baseline = scan(state, news, now)
    save(state)
    deliver(state['activation'],
            '🛰 ORION 속보 감시를 시작했습니다.\n\n'
            '미국·한국 RSS를 5분 간격으로 확인하도록 예약했습니다. '
            '신규 핵심 사건은 1차 뉴스 알림 → 2차 종목 검증 결과로 전송합니다.\n'
            '최초 실행에서는 30분보다 오래된 기사를 기준 기록으로만 남깁니다.\n'
            'RSS 반영과 GitHub 예약 실행 지연으로 실제 알림은 늦어질 수 있습니다.',
            state, save, send)
    notices = analyses = 0
    # All first notices precede expensive DART/chart work.
    for record in state['records']:
        if notices < 5 and record['notice']['phase'] == 'ready':
            notices += int(deliver(record['notice'], notice(record['event'], now), state, save, send))
    for record in state['records']:
        slot = record['analysis']
        if analyses >= 2 or record['notice']['phase'] != 'sent' or slot['phase'] != 'ready':
            continue
        if not alert_anchor(record['event'], now):
            # 이미 1차가 나간 기존 대기 건도 '분석 종목 0개' 2차 알림을 보내지 않는다.
            slot['phase'] = 'suppressed'
            slot['phase_at'] = now.isoformat()
            print('BREAKING NO-LINK FOLLOWUP SKIP:', record.get('id'),
                  record['event'].get('event_title', '')[:200])
            continue
        analyses += 1
        if 'message' not in slot:
            try:
                results, status = analyze_event(record['event'])
                if incomplete_reference_data(status):
                    slot['attempts'] += 1
                    print('BREAKING REFERENCE RETRY:', record['id'], slot['attempts'])
                    if slot['attempts'] < 3:
                        save(state)
                        continue
                slot['message'] = followup(record['event'], results, status)
            except Exception as exc:
                slot['attempts'] += 1
                print('BREAKING ANALYSIS RETRY:', record['id'], slot['attempts'], type(exc).__name__)
                if slot['attempts'] >= 3:
                    slot['message'] = followup(record['event'], [], {}, failed=True)
                save(state)
                if 'message' not in slot:
                    continue
        deliver(slot, slot['message'], state, save, send)
    uncertain = sum(slot['phase'] in {'sending', 'uncertain'} for slot in
                    [state['activation']] + [r[p] for r in state['records'] for p in ('notice', 'analysis')])
    posted = sum(int(recovery[key]) for key in ('stalled', 'retried', 'failed'))
    pending = sum(r['notice']['phase'] == 'ready' or
                  (r['notice']['phase'] == 'sent' and r['analysis']['phase'] == 'ready')
                  for r in state['records'])
    report = dict(collected=len(news), new=added, baseline=baseline,
                  notices=notices, analyses=analyses, pending=pending, uncertain=uncertain,
                  recovered=posted, recovery=recovery)
    print('BREAKING LIVE RESULT:', json.dumps(report, ensure_ascii=False))
    if uncertain:
        print('BREAKING DELIVERY WARNING:', uncertain, '미확정 전송 격리; 뉴스 조회 계속')
    return report


def run():
    started = datetime.now(UTC)
    directory = os.environ.get('ORION_ALERT_STATE_DIR')
    if not directory:
        raise RuntimeError('영속 상태 경로 없이 실전 알림을 실행할 수 없습니다')
    store = GitState(directory)
    state = store.load()
    diagnostics = {}
    news = get_us_news(diagnostics=diagnostics, limit=None,
                       kakao_state=state.setdefault('kakao_source', {})) + get_korea_news(diagnostics=diagnostics, limit=None)
    if not news:
        raise RuntimeError('수집 뉴스 0건: 감시 정상으로 기록하지 않습니다')
    report = process(state, store.save, news)
    previous = timestamp(state.get('last_poll', {}).get('started_at'))
    state['last_poll'] = {'started_at': started.isoformat(),
                          'previous_started_at': previous.isoformat() if previous else None,
                          'start_gap_seconds': round((started - previous).total_seconds(), 2) if previous else None,
                          'completed_at': datetime.now(UTC).isoformat(), **report}
    store.save(state)
    return report


if __name__ == '__main__':
    run()
