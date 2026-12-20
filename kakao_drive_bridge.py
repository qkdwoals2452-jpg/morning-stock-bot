"""Private Drive intake; chat text never enters the investment engine.

Exact URL joins to publisher RSS or structured public original articles are
eligible. The original owns title, body and publication date; failures stay pending.
"""
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
import requests
from event_identity_engine import canonical_link
from kakao_news_source import (parse_export, prune_known_ids, select_new_posts,
                               SELECTION_HOURS)
from kakao_original_source import ORIGINAL_HOSTS, MAX_FETCHES, supported_url, fetch_original

FOLDER = '188Lv-7_iifjiYyiUyiJXNPrHFmSzbpd3'
BASELINE = '1eMOugPMULBShjb2Ya9d8KlLS1dRThgmt'
API = 'https://www.googleapis.com/drive/v3/files'
PRIMARY = {'NVIDIA_Newsroom': 'nvidianews.nvidia.com',
           'PRNewswire_Tech': 'www.prnewswire.com'}
# 누적 내보내기 본문은 계속 커진다. 2026-12-14부터 10MB를 넘겨 매 스캔이
# invalid_drive_export로 실패했으므로 상한을 30MB로 올린다. 본문은 스트리밍으로
# 읽으며 이 값은 여전히 상한으로 남는다(내보내기 가공 없음).
MAX_BYTES = 30 * 1024 * 1024
UTC = timezone.utc


def timestamp(value):
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return dt.astimezone(UTC) if dt.tzinfo else None
    except (ValueError, TypeError):
        return None


class DriveReader:
    def __init__(self, token, session=None):
        self.session = session or requests.Session()
        self.headers = {'Authorization': 'Bearer ' + token}

    def get(self, url, **kwargs):
        r = self.session.get(url, headers=self.headers, timeout=(5, 20),
                             allow_redirects=False, **kwargs)
        if r.status_code != 200:
            raise ValueError('drive_read_failed')
        return r

    def metadata(self, file_id):
        return self.get(API + '/' + file_id,
                        params={'fields': 'id,name,mimeType,parents,size,modifiedTime'}).json()

    def read(self, metadata):
        if (FOLDER not in metadata.get('parents', [])
                or metadata.get('mimeType') != 'text/plain'
                or not metadata.get('name', '').endswith('.txt')
                or not 0 < int(metadata.get('size', 0)) <= MAX_BYTES):
            raise ValueError('invalid_drive_export')
        response = self.get(API + '/' + metadata['id'], params={'alt': 'media'}, stream=True)
        try:
            chunks, total = [], 0
            for chunk in response.iter_content(65536):
                total += len(chunk)
                if total > MAX_BYTES:
                    raise ValueError('export_too_large')
                chunks.append(chunk)
            return b''.join(chunks)
        finally:
            response.close()

    def latest(self):
        # Drive orders the folder by modifiedTime descending. Stop at the first
        # page containing a TXT; walking the entire cumulative archive can hit
        # the pagination cap even though a current export is already available.
        token = None
        for _ in range(100):
            params = {'q': "'%s' in parents and trashed = false and mimeType = 'text/plain'" % FOLDER,
                      'fields': 'nextPageToken,files(id,name,mimeType,parents,size,modifiedTime)',
                      'orderBy': 'modifiedTime desc', 'pageSize': 100}
            if token:
                params['pageToken'] = token
            data = self.get(API, params=params).json()
            files = [f for f in data.get('files', []) if f.get('name', '').endswith('.txt')]
            if files:
                return max(files, key=lambda f: f['modifiedTime'])
            token = data.get('nextPageToken')
            if not token:
                break
        else:
            raise ValueError('folder_listing_incomplete')
        raise ValueError('no_txt_export')


def access_token(session=None):
    values = [os.environ.get(k, '') for k in
              ('ORION_DRIVE_CLIENT_ID', 'ORION_DRIVE_CLIENT_SECRET', 'ORION_DRIVE_REFRESH_TOKEN')]
    if not all(values):
        return None
    session = session or requests
    response = session.post('https://oauth2.googleapis.com/token',
                            data=dict(zip(('client_id', 'client_secret', 'refresh_token'), values),
                                      grant_type='refresh_token'), timeout=(5, 20),
                            allow_redirects=False)
    if response.status_code != 200:
        # Classify only fixed OAuth error codes, never log the response,
        # error_description, client information or token values.
        try:
            payload = response.json()
            code = payload.get('error') if isinstance(payload, dict) else None
        except ValueError:
            code = None
        allowed = ('invalid_grant', 'invalid_client', 'unauthorized_client',
                   'invalid_scope', 'temporarily_unavailable', 'invalid_request',
                   'unsupported_grant_type', 'access_denied')
        if isinstance(code, str) and code in allowed:
            raise ValueError('drive_oauth_' + code)
        if response.status_code == 429 or 500 <= response.status_code < 600:
            raise ValueError('drive_oauth_provider_unavailable')
        raise ValueError('drive_auth_failed')
    return response.json()['access_token']


def join_originals(posts, originals, now):
    index = {}
    for article in originals:
        key = canonical_link(article.get('link', ''))
        stamp = timestamp(article.get('published_at'))
        host = urlsplit(key).hostname
        rss_verified = (article.get('publication_verified_by') == 'Publisher_RSS'
                        and host == PRIMARY.get(article.get('source')))
        page_verified = (article.get('publication_verified_by') == 'Publisher_Article_JSONLD'
                         and supported_url(key) and ORIGINAL_HOSTS.get(host) == article.get('source'))
        if (not (rss_verified or page_verified)
                or urlsplit(key).scheme != 'https'
                or not stamp or not now - timedelta(hours=36) <= stamp <= now):
            continue
        index.setdefault(key, []).append(article)
    joined, pending, seen = [], [], set()
    for post in posts:
        matched = False
        for url in post.get('urls', []):
            key = canonical_link(url)
            candidates = index.get(key, [])
            if not candidates or len({timestamp(a['published_at']) for a in candidates}) != 1:
                continue
            matched = True
            if key not in seen:
                seen.add(key)
                joined.append(dict(candidates[0], kakao_posted_at=post['posted_at'],
                                   kakao_message_id=post['message_id']))
        if not matched:
            pending.append(post)
    return joined, pending


def intake(reader, originals, state, now):
    metadata = reader.latest()
    posts = parse_export(reader.read(metadata))
    # Bootstrap against the acknowledged baseline, never historical chat replay.
    known = set(state.get('known_ids', []))
    if not state.get('initialized'):
        baseline = posts if metadata['id'] == BASELINE else parse_export(reader.read(reader.metadata(BASELINE)))
        known.update(p['message_id'] for p in baseline)
    recent = select_new_posts(posts, known, now=now,
                              hours=1 if not state.get('initialized') else SELECTION_HOURS)
    # Retry unresolved original links on every scan; no private chat text is stored.
    pending_index = {p['message_id']: p for p in state.get('pending', [])
                     if timestamp(p.get('posted_at')) and now - timedelta(hours=36) <= timestamp(p['posted_at']) <= now}
    for p in recent:
        pending_index[p['message_id']] = {
            'message_id': p['message_id'], 'posted_at': p['posted_at'],
            # Persist only supported public original URLs, never chat text,
            # sender identities, arbitrary attachments or private link tokens.
            'urls': list(dict.fromkeys(canonical_link(url) for url in p['urls']
                         if urlsplit(url).scheme == 'https'
                         and (urlsplit(url).hostname in PRIMARY.values() or supported_url(url))))}

    # Older checkpoints discarded unsupported URLs. Re-read URLs only for still
    # pending message IDs, without replaying acknowledged completed messages.
    for p in posts:
        if p['message_id'] in pending_index:
            pending_index[p['message_id']]['urls'] = list(dict.fromkeys(
                pending_index[p['message_id']].get('urls', []) + [canonical_link(u)
                for u in p['urls'] if supported_url(u)]))

    pending_posts = list(pending_index.values())
    joined, pending = join_originals(pending_posts, originals, now)
    # RSS absence is not a reason to discard a supported public original.
    # Try each URL once per scan with a bounded budget; failures remain pending.
    urls = list(dict.fromkeys(u for p in reversed(pending) for u in p.get('urls', [])
                             if supported_url(u)))
    attempts = {u: state.get('original_attempt_counts', {}).get(u, 0) for u in urls}
    urls.sort(key=lambda u: attempts[u])
    fetched = []
    for url in urls[:MAX_FETCHES]:
        attempts[url] += 1
        article = fetch_original(url, now)
        if article:
            fetched.append(article)
    if fetched:
        joined, pending = join_originals(pending_posts, originals + fetched, now)
    modified = timestamp(metadata['modifiedTime'])
    report = {'status': 'ok', 'file_id': metadata['id'], 'modified_at': metadata['modifiedTime'],
              'last_posted_at': max((p['posted_at'] for p in posts), default=None),
              'new_leads': len(recent), 'verified_articles': len(joined),
              'pending_unverified': len(pending),
              'original_urls_attempted': min(len(urls), MAX_FETCHES),
              'original_pages_verified': len(fetched),
              'file_stale': bool(modified and now - modified > timedelta(minutes=30))}
    # Commit the checkpoint only after successful parsing and verification.
    # known_ids는 보관 기간(48시간) 안의 글만 남긴다. 누적 내보내기 전체를 매번
    # 저장해 상태 파일이 1.3MB까지 커졌고, 5분마다 커밋되고 있었다. 되돌아보기
    # 구간(36시간)보다 긴 보관 기간이므로 중복 알림은 생기지 않는다.
    state.update(initialized=True, known_ids=prune_known_ids(posts, now=now),
                 pending=pending, last_scan=report, original_attempt_counts=attempts)
    return joined, report


# Only static, explicitly approved reason codes may reach logs. Never show arbitrary
# exception messages: external responses may contain private URLs or credentials.
SAFE_ERROR_CODES = frozenset({
    'drive_auth_failed', 'drive_read_failed', 'invalid_drive_export',
    'drive_oauth_invalid_grant', 'drive_oauth_invalid_client',
    'drive_oauth_unauthorized_client', 'drive_oauth_invalid_scope',
    'drive_oauth_temporarily_unavailable', 'drive_oauth_invalid_request',
    'drive_oauth_unsupported_grant_type', 'drive_oauth_access_denied',
    'drive_oauth_provider_unavailable',
    'export_too_large', 'folder_listing_incomplete', 'no_txt_export',
    'wrong_room', 'invalid_message_time', 'unsupported_export_encoding',
    'timezone_required', 'retention_inside_selection_window',
})


def safe_error_reason(exc):
    if isinstance(exc, ValueError) and str(exc) in SAFE_ERROR_CODES:
        return str(exc)
    return type(exc).__name__


def collect(originals, state=None, diagnostics=None, *, reader=None, now=None):
    state = state if state is not None else {}
    now = now or datetime.now(UTC)
    try:
        if reader is None:
            token = access_token()
            if not token:
                report = {'status': 'not_configured', 'verified_articles': 0}
                if diagnostics is not None:
                    diagnostics['Kakao_Drive'] = report
                print('카톡 Drive 연결: not_configured (읽기 인증 필요)')
                return []
            reader = DriveReader(token)
        articles, report = intake(reader, originals, state, now)
    except Exception as exc:
        # Never log tokens, private URLs, response bodies or chat text.
        articles, report = [], {'status': 'error', 'error_type': type(exc).__name__,
                                'error_reason': safe_error_reason(exc)}
    if diagnostics is not None:
        diagnostics['Kakao_Drive'] = report
    message = ('카톡 Drive 연결: %s | 신규: %s | 원문 확인: %s | 미검증 보류: %s'
               % tuple(report.get(key, 0) for key in
                       ('status', 'new_leads', 'verified_articles', 'pending_unverified')))
    # 예외 종류만 덧붙인다. 토큰·비공개 URL·대화 본문은 기록하지 않는다.
    if report.get('error_type'):
        message += ' | 사유=' + report.get('error_reason', report['error_type'])
    print(message)
    return articles
