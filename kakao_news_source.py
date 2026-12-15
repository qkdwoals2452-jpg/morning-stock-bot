"""Read-only Kakao TXT intake. Posts are research leads, not verified news.

No scraping, external requests, Telegram sends, or source-file modifications.
The caller owns authenticated transport and persistent checkpoints.
"""
import hashlib
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

ROOM = '[정보방] 미국 주식 뉴스 공장'
KST = timezone(timedelta(hours=9))
DATE = re.compile(r'^-+ (\d{4})년 (\d{1,2})월 (\d{1,2})일 .+ -+$')
MESSAGE = re.compile(r'^\[(.+?)\] \[(오전|오후) (\d{1,2}):(\d{2})\] ?(.*)$')
URL = re.compile(r'https?://[^\s<>]+')
SYSTEM = re.compile(r'^.+님이 (?:들어왔습니다|나갔습니다|퇴장했습니다)\.$')
MEDIA = {'사진', '동영상', '이모티콘', '삭제된 메시지입니다.'}


def extract_public_links(text):
    """A malformed link must not prevent intake of the entire export."""
    links = []
    for value in URL.findall(text):
        value = value.rstrip(').,;]')
        try:
            parsed = urlsplit(value)
            if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                    or parsed.username or parsed.password):
                continue
            parsed.port  # Invalid ports also fail here, before downstream parsing.
        except ValueError:
            continue
        if value not in links:
            links.append(value)
    return links


def decode_export(raw):
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw.decode('utf-16')
    for encoding in ('utf-8-sig', 'cp949'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise ValueError('unsupported_export_encoding')


def parse_export(raw, room=ROOM):
    """Preserve Korean posting time; never use export time as publication time."""
    text = decode_export(raw)
    lines = text.splitlines()
    if not lines or lines[0].strip() != room + ' 님과 카카오톡 대화':
        raise ValueError('wrong_room')
    posts, day, current = [], None, None

    def flush():
        if current:
            current['text'] = '\n'.join(current.pop('lines')).strip()
            posts.append(current.copy())

    for line in lines[1:]:
        date = DATE.fullmatch(line)
        if date:
            flush()
            current = None
            day = tuple(map(int, date.groups()))
            datetime(*day)  # reject invalid dates instead of guessing
            continue
        match = MESSAGE.fullmatch(line)
        if match:
            flush()
            sender, period, hour, minute, body = match.groups()
            hour, minute = int(hour), int(minute)
            if day is None or not 1 <= hour <= 12 or not 0 <= minute <= 59:
                raise ValueError('invalid_message_time')
            stamp = datetime(*day, hour % 12 + (12 if period == '오후' else 0), minute, tzinfo=KST)
            current = {'sender': sender, 'posted_at': stamp.isoformat(), 'lines': [body]}
        elif SYSTEM.fullmatch(line):
            flush()
            current = None
        elif current:
            current['lines'].append(line)
    flush()
    for post in posts:
        value = '\0'.join((room, post['sender'], post['posted_at'], post['text']))
        post['message_id'] = hashlib.sha256(value.encode()).hexdigest()
        post['room'] = room
        post['source_kind'] = 'kakao_research_lead'
        post['publication_verified'] = False
        post['urls'] = extract_public_links(post['text'])
        post['media_only'] = post['text'] in MEDIA
    return posts


# 한 번의 스캔이 되돌아보는 최대 구간. select_new_posts의 기본값과 같아야 한다.
SELECTION_HOURS = 36
# 체크포인트에 남길 message_id 보관 기간. 누적 내보내기가 커져도 이 목록이
# 무한정 늘지 않도록 자른다. 되돌아보기(36시간)보다 **반드시 길어야** 하며,
# 그보다 오래된 글은 어떤 미래 스캔에서도 신규 후보가 될 수 없으므로 지워도
# 중복 알림이 생기지 않는다.
KNOWN_ID_RETENTION = timedelta(hours=48)


def posted_time(post):
    """글의 게시 시각(시간대 포함). 시간대가 없으면 판정하지 않고 실패한다."""
    stamp = datetime.fromisoformat(post['posted_at'])
    if stamp.tzinfo is None:
        raise ValueError('timezone_required')
    return stamp


def prune_known_ids(posts, *, now, retention=KNOWN_ID_RETENTION):
    """중복 방지에 아직 쓰이는 message_id만 남긴다.

    select_new_posts는 `hours`(기본 36시간) 안의 글만 신규 후보로 보므로, 보관
    기간을 넘긴 글의 id는 어떤 미래 스캔에서도 중복을 막지 못한다. 남겨 두면
    누적 내보내기와 함께 상태 파일이 끝없이 커지므로 지운다.
    시각을 읽을 수 없는 글은 판단하지 않고 그대로 보존한다(안전한 쪽).
    """
    if now.tzinfo is None:
        raise ValueError('timezone_required')
    if retention <= timedelta(hours=SELECTION_HOURS):
        # 보관 기간이 되돌아보기 구간 안으로 들어오면 이미 처리한 글이 다시
        # 신규로 잡혀 중복 알림이 날 수 있다. 설정 자체를 거부한다.
        raise ValueError('retention_inside_selection_window')
    cutoff = now - retention
    kept = []
    for post in posts:
        try:
            stamp = posted_time(post)
        except (KeyError, ValueError):
            kept.append(post['message_id'])
            continue
        if stamp >= cutoff:
            kept.append(post['message_id'])
    return list(dict.fromkeys(kept))


def select_new_posts(posts, known_ids, *, now, hours=SELECTION_HOURS):
    """Bound historical backfills and deduplicate cumulative export snapshots.

    known_ids must be checkpointed by the caller AFTER durable intake succeeds.
    This function does not mark anything processed or send any alerts.
    """
    if now.tzinfo is None:
        raise ValueError('timezone_required')
    selected, seen = [], set(known_ids)
    for post in posts:
        stamp = datetime.fromisoformat(post['posted_at'])
        if stamp.tzinfo is None:
            raise ValueError('timezone_required')
        if (post['message_id'] in seen or post['media_only']
                or not now - timedelta(hours=hours) <= stamp <= now):
            continue
        seen.add(post['message_id'])
        selected.append(post)
    return selected
