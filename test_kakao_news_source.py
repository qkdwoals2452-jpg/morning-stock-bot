import unittest
from datetime import datetime, timedelta, timezone
from kakao_news_source import (KNOWN_ID_RETENTION, KST, ROOM, parse_export, prune_known_ids,
                               select_new_posts)

# 2026-11-06 14:30 KST
NOW = datetime(2026, 11, 6, 5, 30, tzinfo=timezone.utc)


def export(body, room=ROOM):
    return (room + ' 님과 카카오톡 대화\n저장한 날짜 : 2026-11-06 14:00:00\n' + body).encode('utf-8-sig')


class KakaoSourceTests(unittest.TestCase):
    def test_bad_url_does_not_drop_other_posts_or_valid_originals(self):
        posts = parse_export(export('--------------- 2026년 11월 6일 금요일 ---------------\n'
            '[봇] [오전 9:01] https://[broken https://example.com:bad/x\n'
            'https://user:secret@example.com/private\n'
            '[원문](https://example.com/news)\n'
            '[봇] [오전 9:02] 다음 계약 https://example.com/next\n'))
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0]['urls'], ['https://example.com/news'])
        self.assertEqual(posts[1]['urls'], ['https://example.com/next'])
        self.assertIn('https://[broken', posts[0]['text'])
        self.assertEqual(posts[0]['posted_at'], '2026-11-06T09:01:00+09:00')

    def test_multiline_links_and_time_are_preserved(self):
        posts = parse_export(export('--------------- 2026년 11월 6일 금요일 ---------------\n'
            '[캐롤라인] [오후 12:01] 증설 계약\n둘째 줄\n[원문](https://example.com/news)\n'
            '[캐롤라인] [오후 12:02] 사진\n'))
        self.assertEqual(posts[0]['posted_at'], '2026-11-06T12:01:00+09:00')
        self.assertEqual(posts[0]['urls'], ['https://example.com/news'])
        self.assertIn('둘째 줄', posts[0]['text'])
        self.assertFalse(posts[0]['publication_verified'])
        self.assertTrue(posts[1]['media_only'])

    def test_reexport_is_idempotent_and_new_append_survives(self):
        body = '--------------- 2026년 11월 6일 금요일 ---------------\n[봇] [오전 12:01] 계약\n'
        first = parse_export(export(body))
        second = parse_export(export(body + '[봇] [오전 12:02] 증설\n'))
        result = select_new_posts(second, {p['message_id'] for p in first}, now=datetime(2026,11,6,1,tzinfo=KST))
        self.assertEqual([p['text'] for p in result], ['증설'])
        self.assertEqual(first[0]['posted_at'], '2026-11-06T00:01:00+09:00')

    def test_wrong_room_and_malformed_time_fail_closed(self):
        with self.assertRaisesRegex(ValueError, 'wrong_room'):
            parse_export(export('', room='경제공부방'))
        with self.assertRaisesRegex(ValueError, 'invalid_message_time'):
            parse_export(export('[봇] [오전 9:01] 날짜 없음'))

    def test_old_future_media_and_system_are_not_new_leads(self):
        posts = parse_export(export('--------------- 2026년 11월 2일 월요일 ---------------\n'
            '[봇] [오전 9:01] 과거 계약\n'
            '--------------- 2026년 11월 6일 금요일 ---------------\n'
            '[봇] [오전 9:01] 사진\n방 장님이 들어왔습니다.\n'
            '[봇] [오후 11:01] 미래\n'))
        self.assertEqual(select_new_posts(posts, set(), now=datetime(2026,11,6,14,tzinfo=KST)), [])
        self.assertNotIn('방 장', posts[1]['text'])

    def test_korean_encodings(self):
        text = export('--------------- 2026년 11월 6일 금요일 ---------------\n[봇] [오전 9:01] 수주').decode('utf-8-sig')
        for encoding in ('utf-16', 'cp949'):
            self.assertEqual(parse_export(text.encode(encoding))[0]['text'], '수주')


class KnownIdRetentionTests(unittest.TestCase):
    """누적 내보내기 전체를 저장하던 known_ids를 보관 기간만큼만 남긴다."""

    def test_ids_older_than_retention_are_pruned_and_window_ids_kept(self):
        posts = parse_export(export(
            '--------------- 2026년 11월 3일 화요일 ---------------\n'
            '[봇] [오전 9:01] 사흘 전 글\n'
            '--------------- 2026년 11월 6일 금요일 ---------------\n'
            '[봇] [오후 2:01] 방금 글\n'))
        kept = prune_known_ids(posts, now=NOW)
        self.assertEqual(kept, [posts[-1]['message_id']])
        self.assertEqual(len(kept), len(set(kept)))

    def test_retention_boundary_keeps_exactly_the_window(self):
        # NOW - 48시간(=11-04 14:30 KST)은 남고, 1분 더 오래된 글은 지운다.
        posts = parse_export(export(
            '--------------- 2026년 11월 4일 수요일 ---------------\n'
            '[봇] [오후 2:29] 48시간 1분 전\n'
            '[봇] [오후 2:30] 정확히 48시간 전\n'))
        kept = prune_known_ids(posts, now=NOW)
        self.assertEqual(kept, [posts[1]['message_id']])

    def test_future_dated_post_is_never_pruned(self):
        posts = parse_export(export(
            '--------------- 2026년 11월 6일 금요일 ---------------\n'
            '[봇] [오후 11:01] 시계 오차로 미래\n'))
        self.assertEqual(prune_known_ids(posts, now=NOW), [posts[0]['message_id']])

    def test_retention_inside_selection_window_is_refused(self):
        posts = parse_export(export(
            '--------------- 2026년 11월 6일 금요일 ---------------\n'
            '[봇] [오후 2:01] 방금 글\n'))
        # 36시간 되돌아보기 안으로 보관 기간이 들어오면 이미 처리한 글이 다시
        # 신규로 잡혀 중복 알림이 날 수 있으므로 설정 자체를 거부한다.
        with self.assertRaisesRegex(ValueError, 'retention_inside_selection_window'):
            prune_known_ids(posts, now=NOW, retention=timedelta(hours=36))
        self.assertGreater(KNOWN_ID_RETENTION, timedelta(hours=36))

    def test_timezone_is_required(self):
        posts = parse_export(export(
            '--------------- 2026년 11월 6일 금요일 ---------------\n'
            '[봇] [오후 2:01] 방금 글\n'))
        with self.assertRaisesRegex(ValueError, 'timezone_required'):
            prune_known_ids(posts, now=datetime(2026, 11, 6, 14, 30))

    def test_pruning_does_not_reopen_recent_leads(self):
        posts = parse_export(export(
            '--------------- 2026년 11월 3일 화요일 ---------------\n'
            '[봇] [오전 9:01] 사흘 전 글\n'
            '--------------- 2026년 11월 6일 금요일 ---------------\n'
            '[봇] [오후 2:01] 방금 글\n'))
        known = prune_known_ids(posts, now=NOW)
        # 보관 기간 안의 id는 그대로 중복을 막고, 지워진 옛 id는 36시간 창 밖이라
        # 다시 신규 후보가 되지 않는다.
        self.assertEqual(select_new_posts(posts, known, now=NOW), [])
        self.assertEqual([p['text'] for p in select_new_posts(posts, [], now=NOW)], ['방금 글'])


if __name__ == '__main__':
    unittest.main()
