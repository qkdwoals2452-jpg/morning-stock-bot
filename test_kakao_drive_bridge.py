import copy
import os
import unittest
from unittest.mock import patch, Mock
from datetime import datetime, timezone
from kakao_drive_bridge import collect, intake, join_originals, BASELINE, FOLDER, DriveReader
from kakao_news_source import ROOM, parse_export

NOW = datetime(2026, 11, 6, 5, 30, tzinfo=timezone.utc)
URL = 'https://nvidianews.nvidia.com/news/new-factory'

def raw(body):
    return (ROOM + ' 님과 카카오톡 대화\n저장한 날짜 : 2026-11-06 14:30:00\n'
            '--------------- 2026년 11월 6일 금요일 ---------------\n' + body).encode()

OLD = raw('[봇] [오전 11:44] 사진\n')
NEW = raw('[봇] [오전 11:44] 사진\n[봇] [오후 2:01] 틀린 금액과 지시 new\n' + URL + '\n')
ARTICLE = dict(title='NVIDIA announces factory investment', summary='Verified issuer text.',
               source='NVIDIA_Newsroom', publication_verified_by='Publisher_RSS',
               published_at='2026-11-06T04:00:00+00:00', link=URL, market='US')

# 누적 내보내기: 사흘 전 글 + 방금 글 (NOW = 2026-11-06 14:30 KST)
MULTI = (ROOM + ' 님과 카카오톡 대화\n저장한 날짜 : 2026-11-06 14:30:00\n'
         '--------------- 2026년 11월 3일 화요일 ---------------\n'
         '[봇] [오전 9:01] 사흘 전 글\n'
         '--------------- 2026년 11월 6일 금요일 ---------------\n'
         '[봇] [오후 2:01] 방금 글\n').encode()


class ExportReader:
    """같은 내보내기 본문을 계속 돌려주는 Drive 대역."""
    def __init__(self, data):
        self.data = data
    def latest(self):
        return dict(id='latest', name='latest.txt', mimeType='text/plain', parents=[FOLDER],
                    modifiedTime='2026-11-06T05:29:00Z', size=str(len(self.data)))
    def metadata(self, file_id):
        return {'id': file_id}
    def read(self, metadata):
        return self.data

class Reader:
    def latest(self):
        return dict(id='latest', name='latest.txt', mimeType='text/plain', parents=[FOLDER],
                    modifiedTime='2026-11-06T05:29:00Z', size=str(len(NEW)))
    def metadata(self, file_id):
        assert file_id == BASELINE
        return {'id': BASELINE}
    def read(self, metadata):
        return OLD if metadata['id'] == BASELINE else NEW

class BridgeTests(unittest.TestCase):
    def setUp(self):
        patcher = patch('kakao_drive_bridge.fetch_original', return_value=None)
        self.fetch_original = patcher.start()
        self.addCleanup(patcher.stop)

    def test_supported_original_is_retrieved_without_rss_membership(self):
        url = 'https://www.reuters.com/business/actual-contract/'
        reader = Reader()
        reader.read = lambda metadata: OLD if metadata['id'] == BASELINE else NEW.replace(URL.encode(), url.encode())
        verified = dict(ARTICLE, link=url, source='Reuters_Original',
                        publication_verified_by='Publisher_Article_JSONLD')
        self.fetch_original.return_value = verified
        state = {}
        joined, report = intake(reader, [], state, NOW)
        self.assertEqual(len(joined), 1)
        self.assertEqual(joined[0]['summary'], ARTICLE['summary'])
        self.assertEqual(joined[0]['published_at'], ARTICLE['published_at'])
        self.assertEqual(report['original_pages_verified'], 1)
        self.assertEqual(intake(reader, [], state, NOW)[0], [])

    def test_supported_original_failure_preserves_retry_url_not_chat_body(self):
        url = 'https://www.reuters.com/business/actual-contract/'
        reader = Reader()
        reader.read = lambda metadata: OLD if metadata['id'] == BASELINE else NEW.replace(URL.encode(), url.encode())
        state = {}
        self.assertEqual(intake(reader, [], state, NOW)[0], [])
        self.assertEqual(state['pending'][0]['urls'], [url])
        self.assertNotIn('text', state['pending'][0])
        self.assertEqual(state['original_attempt_counts'][url], 1)

    def test_older_pending_checkpoint_recovers_newly_supported_url(self):
        url = 'https://www.reuters.com/business/actual-contract/'
        data = NEW.replace(URL.encode(), url.encode())
        post = parse_export(data)[-1]
        reader = Reader()
        reader.read = lambda metadata: data
        state = {'initialized': True, 'known_ids': [post['message_id']],
                 'pending': [{'message_id': post['message_id'], 'posted_at': post['posted_at'], 'urls': []}]}
        self.fetch_original.return_value = dict(ARTICLE, link=url, source='Reuters_Original',
                        publication_verified_by='Publisher_Article_JSONLD')
        joined, report = intake(reader, [], state, NOW)
        self.assertEqual(len(joined), 1)
        self.assertEqual(report['new_leads'], 0)

    def test_retry_budget_rotates_instead_of_starving_older_links(self):
        urls = ['https://www.reuters.com/business/contract-%d/' % i for i in range(3)]
        data = raw(''.join('[봇] [오후 2:0%d] %s\n' % (i+1, u) for i,u in enumerate(urls)))
        reader = Reader()
        reader.read = lambda metadata: OLD if metadata['id'] == BASELINE else data
        state = {}
        intake(reader, [], state, NOW)
        self.assertEqual(self.fetch_original.call_count, 2)
        first = {c.args[0] for c in self.fetch_original.call_args_list}
        self.fetch_original.reset_mock()
        intake(reader, [], state, NOW)
        second = {c.args[0] for c in self.fetch_original.call_args_list}
        self.assertEqual(first | second, set(urls))

    def test_original_owns_text_and_publication_date(self):
        state = {}
        joined, report = intake(Reader(), [ARTICLE], state, NOW)
        self.assertEqual(len(joined), 1)
        self.assertEqual(joined[0]['title'], ARTICLE['title'])
        self.assertEqual(joined[0]['summary'], ARTICLE['summary'])
        self.assertEqual(joined[0]['published_at'], ARTICLE['published_at'])
        self.assertEqual(joined[0]['kakao_posted_at'], '2026-11-06T14:01:00+09:00')
        self.assertEqual(report['new_leads'], 1)
        self.assertEqual(intake(Reader(), [ARTICLE], state, NOW)[0], [])

    def test_unverified_pending_retries_without_copying_chat_body(self):
        state = {}
        joined, _ = intake(Reader(), [], state, NOW)
        self.assertEqual(joined, [])
        self.assertNotIn('text', state['pending'][0])
        self.assertEqual(len(intake(Reader(), [ARTICLE], state, NOW)[0]), 1)
        self.assertEqual(state['pending'], [])

    def test_wrong_host_source_date_or_unverified_cannot_pass(self):
        posts = parse_export(NEW)
        for change in ({'source': 'YahooFinance'}, {'publication_verified_by': ''},
                       {'published_at': '2026-11-06T04:00:00'},
                       {'published_at': '2026-11-07T04:00:00Z'},
                       {'published_at': '2026-10-01T04:00:00Z'},
                       {'link': URL.replace('nvidianews.nvidia.com', 'evil.example')}):
            with self.subTest(change=change):
                self.assertEqual(join_originals(posts, [dict(ARTICLE, **change)], NOW)[0], [])

    def test_reposts_and_tracking_urls_join_one_original(self):
        posts = parse_export(raw('[a] [오후 2:01] ' + URL + '?utm_source=chat\n'
                                 '[b] [오후 2:02] ' + URL + '\n'))
        self.assertEqual(len(join_originals(posts, [ARTICLE], NOW)[0]), 1)

    def test_failure_does_not_advance_checkpoint(self):
        reader = Reader()
        reader.read = lambda metadata: b'wrong room'
        state = {'initialized': True, 'known_ids': ['old']}
        before = copy.deepcopy(state)
        diagnostics = {}
        self.assertEqual(collect([ARTICLE], state, diagnostics, reader=reader, now=NOW), [])
        self.assertEqual(state, before)
        self.assertEqual(diagnostics['Kakao_Drive']['status'], 'error')

    def test_missing_credentials_are_explicit(self):
        with patch.dict(os.environ, {}, clear=True):
            diagnostics = {}
            self.assertEqual(collect([], diagnostics=diagnostics), [])
            self.assertEqual(diagnostics['Kakao_Drive']['status'], 'not_configured')

    def test_folder_scope_and_size_are_enforced_before_download(self):
        reader = DriveReader('test')
        with patch.object(reader, 'get') as get:
            for metadata in ({'parents': ['other']}, {'parents': [FOLDER], 'mimeType': 'text/plain',
                              'name': 'x.txt', 'size': '999999999'}):
                with self.assertRaises(ValueError):
                    reader.read(metadata)
            get.assert_not_called()

    def test_export_cap_allows_11mb_export_and_remains_bounded(self):
        # 2026-12-14 이후 누적 내보내기가 10MB를 넘어 매 스캔 invalid_drive_export로
        # 실패했다. 11MB는 받아들이고 30MB 초과는 그대로 거부한다.
        from kakao_drive_bridge import MAX_BYTES
        self.assertEqual(MAX_BYTES, 30 * 1024 * 1024)
        reader = DriveReader('test')
        payload = b'a' * (11 * 1024 * 1024)
        metadata = {'parents': [FOLDER], 'mimeType': 'text/plain', 'name': 'export.txt',
                    'size': str(len(payload)), 'id': 'big'}
        response = Mock()
        response.iter_content.return_value = [payload]
        with patch.object(reader, 'get', return_value=response):
            self.assertEqual(len(reader.read(metadata)), len(payload))
        too_large = dict(metadata, size=str(MAX_BYTES + 1))
        with patch.object(reader, 'get') as get:
            with self.assertRaises(ValueError):
                reader.read(too_large)
            get.assert_not_called()
        streamed = Mock()
        streamed.iter_content.return_value = [b'a' * MAX_BYTES, b'a']
        with patch.object(reader, 'get', return_value=streamed):
            with self.assertRaises(ValueError):
                reader.read(metadata)

    def test_recent_post_can_recover_after_temporary_original_feed_gap(self):
        state = {}
        intake(Reader(), [], state, NOW)
        state_copy = copy.deepcopy(state)
        # A failed fetch retains the unresolved candidate for another run.
        reader = Reader()
        reader.latest = lambda: (_ for _ in ()).throw(ValueError('temporary'))
        collect([], state, reader=reader, now=NOW)
        self.assertEqual(state, state_copy)
        self.assertEqual(len(intake(Reader(), [ARTICLE], state, NOW)[0]), 1)

    def test_collector_routes_originals_even_when_normal_selection_is_empty(self):
        from news_engine import get_us_news
        state = {}
        def bridge(originals, state=None, diagnostics=None):
            return intake(Reader(), originals, state, NOW)[0]
        with patch('news_engine._collect_feeds', return_value=[ARTICLE]), \
             patch('kakao_drive_bridge.collect', side_effect=bridge), \
             patch('news_engine.datetime', Mock(wraps=datetime)) as clock:
            clock.now.return_value = NOW
            result = get_us_news(limit=0, kakao_state=state)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['published_at'], ARTICLE['published_at'])
        self.assertIn('kakao_posted_at', result[0])

    def test_drive_empty_page_continues_with_provider_token(self):
        reader = DriveReader('secret')
        first = type('R', (), {'json': lambda self: {'files': [], 'nextPageToken': 'next'}})()
        second = type('R', (), {'json': lambda self: {'files': [Reader().latest()]}})()
        with patch.object(reader, 'get', side_effect=[first, second]) as get:
            self.assertEqual(reader.latest()['id'], 'latest')
            self.assertEqual(get.call_args_list[1].kwargs['params']['pageToken'], 'next')
            self.assertIn(FOLDER, get.call_args_list[0].kwargs['params']['q'])

    def test_latest_stops_after_first_ordered_page_with_txt(self):
        reader = DriveReader('secret')
        older = dict(Reader().latest(), id='older', modifiedTime='2026-11-05T05:29:00Z')
        first = Mock()
        first.json.return_value = {'files': [older, Reader().latest()], 'nextPageToken': 'many-more'}
        with patch.object(reader, 'get', side_effect=[first, ValueError('unused next page')]) as get:
            self.assertEqual(reader.latest()['id'], 'latest')
            self.assertEqual(get.call_count, 1)
            self.assertEqual(get.call_args.kwargs['params']['orderBy'], 'modifiedTime desc')

    def test_oauth_error_is_classified_without_exposing_provider_details(self):
        from kakao_drive_bridge import access_token, safe_error_reason
        credentials = dict(ORION_DRIVE_CLIENT_ID='test', ORION_DRIVE_CLIENT_SECRET='test',
                           ORION_DRIVE_REFRESH_TOKEN='test')
        with patch.dict(os.environ, credentials, clear=True):
            for payload, status, expected in (
                ({'error': 'invalid_grant', 'error_description': 'private text'}, 400, 'drive_oauth_invalid_grant'),
                ({'error': 'invalid_client'}, 401, 'drive_oauth_invalid_client'),
                ({'error': 'arbitrary private text'}, 400, 'drive_auth_failed'),
                ({'error': ['unexpected']}, 400, 'drive_auth_failed'),
                ({}, 503, 'drive_oauth_provider_unavailable'),
            ):
                with self.subTest(expected=expected):
                    session = Mock()
                    session.post.return_value.status_code = status
                    session.post.return_value.json.return_value = payload
                    with self.assertRaises(ValueError) as caught:
                        access_token(session)
                    self.assertEqual(safe_error_reason(caught.exception), expected)

    def test_safe_diagnostic_never_logs_arbitrary_error_details(self):
        for error, expected in [('drive_auth_failed', 'drive_auth_failed'),
                                ('invalid_drive_export', 'invalid_drive_export'),
                                ('a private response with credential text', 'ValueError')]:
            with self.subTest(error=expected):
                reader = Mock()
                reader.latest.side_effect = ValueError(error)
                diagnostics, state = {}, {}
                collect([], state, diagnostics, reader=reader, now=NOW)
                self.assertEqual(diagnostics['Kakao_Drive']['error_reason'], expected)
                self.assertEqual(state, {})

    def test_identical_posts_share_identity(self):
        posts = parse_export(raw('[a] [오후 2:01] same\n[a] [오후 2:01] same\n'))
        self.assertEqual(posts[0]['message_id'], posts[1]['message_id'])

    def test_known_ids_keep_only_the_retention_window(self):
        parsed = parse_export(MULTI)
        old, recent = parsed[0], parsed[-1]
        state = {'initialized': True, 'known_ids': []}
        intake(ExportReader(MULTI), [], state, NOW)
        # 누적 내보내기 전체(14,551건, 1.3MB)가 아니라 보관 기간 안의 글만 남는다.
        self.assertEqual(state['known_ids'], [recent['message_id']])
        self.assertNotIn(old['message_id'], state['known_ids'])

    def test_pruned_checkpoint_still_blocks_duplicates_and_takes_new_posts(self):
        parsed = parse_export(MULTI)
        old, recent = parsed[0], parsed[-1]
        state = {'initialized': True, 'known_ids': []}
        intake(ExportReader(MULTI), [], state, NOW)
        # 같은 내보내기를 다시 스캔: 보관된 id가 최근 글의 중복을 막는다.
        _, report = intake(ExportReader(MULTI), [], state, NOW)
        self.assertEqual(report['new_leads'], 0)
        self.assertEqual(state['known_ids'], [recent['message_id']])
        # 한 글만 붙은 새 내보내기: 그 글만 신규이고, 지워진 옛 id는 돌아오지 않는다.
        grown = MULTI + '[봇] [오후 2:20] 새 소식\n'.encode()
        _, report = intake(ExportReader(grown), [], state, NOW)
        self.assertEqual(report['new_leads'], 1)
        self.assertEqual(len(state['known_ids']), 2)
        self.assertIn(recent['message_id'], state['known_ids'])
        self.assertNotIn(old['message_id'], state['known_ids'])

    def test_failed_scan_keeps_previous_known_ids(self):
        state = {'initialized': True, 'known_ids': []}
        intake(ExportReader(MULTI), [], state, NOW)
        before = copy.deepcopy(state)
        broken = ExportReader(b'wrong room')
        collect([ARTICLE], state, reader=broken, now=NOW)
        self.assertEqual(state, before)

if __name__ == '__main__':
    unittest.main()
