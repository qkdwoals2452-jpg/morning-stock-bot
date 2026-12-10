"""1차 알림 국내 영향 게이트와 전송 원장 고착 복구 회귀 테스트."""
import json
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock

from breaking_news import (domestic_evidence, qualified, process, recover_stalled,
                           scan, STALL_MINUTES)

NOW = datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc)
KST = timezone(timedelta(hours=9))


def english_article(title, summary='', market='US', source='PRNewswire'):
    return {'title': title, 'summary': summary, 'market': market, 'source': source,
            'link': 'https://example.com/us/1',
            'published_at': (NOW - timedelta(minutes=2)).isoformat()}


def korean_article(**changes):
    return dict({'title': '삼성전기, 8793억원 MLCC 공급계약 체결', 'summary': '',
                 'market': 'KR', 'source': '한국경제_경제',
                 'link': 'https://example.com/kr/1',
                 'published_at': (NOW - timedelta(minutes=2)).isoformat()}, **changes)


def event(event_type='M&A', title='Aprio Acquires Firley to Expand Capabilities',
          articles=None, score=80):
    return {'event_type': event_type, 'event_title': title, 'event_score': score,
            'event_key': title.lower().replace(' ', '_'), 'evidence_strength': 'STRONG',
            'articles': articles if articles is not None else [english_article(
                'Aprio Acquires Firley, Moran, Freer & Eassa, Expanding Industry Capabilities')]}


def record(notice_phase='sent', analysis_phase='ready', seen_minutes=60,
           notice_minutes=31, event_type='CONTRACT', title=None, **extra):
    article = korean_article()
    if title:
        article['title'] = title
    item = {'id': 'abc123', 'seen_at': (NOW - timedelta(minutes=seen_minutes)).isoformat(),
            'event': event(event_type=event_type,
                           title=title or '삼성전기, 8793억원 MLCC 공급계약 체결',
                           articles=[article]),
            'notice': {'phase': notice_phase, 'phase_at': (NOW - timedelta(minutes=notice_minutes)).isoformat()},
            'analysis': {'phase': analysis_phase, 'attempts': 0}}
    item.update(extra)
    return item


def empty_state():
    return {'version': 1, 'records': [], 'activation': {'phase': 'sent', 'phase_at': NOW.isoformat()}}


class DomesticRelevanceGateTests(unittest.TestCase):
    def test_english_only_us_merger_is_not_alerted(self):
        self.assertEqual(domestic_evidence(event()), '')
        self.assertFalse(qualified(event()))
        state = empty_state()
        self.assertEqual(scan(state, event()['articles'], NOW), (0, 0))
        self.assertEqual(state['records'], [])

    def test_korean_market_article_is_alerted(self):
        self.assertEqual(domestic_evidence(event(event_type='CONTRACT', articles=[korean_article()])),
                         'KR_MARKET')
        state = empty_state()
        self.assertEqual(scan(state, [korean_article()], NOW), (1, 0))

    def test_korean_language_english_market_article_is_alerted(self):
        article = english_article('삼성전기, MLCC 공급계약 체결', market='US')
        self.assertEqual(domestic_evidence(event(event_type='CONTRACT', title=article['title'],
                                                articles=[article])), 'KOREAN_TEXT')
        article = english_article('Samsung Electro-Mechanics signs supply contract',
                                  summary='삼성전기가 계약을 체결했다.', market='US')
        self.assertEqual(domestic_evidence(event(event_type='CONTRACT', title=article['title'],
                                                articles=[article])), 'KOREAN_TEXT')

    def test_english_article_naming_a_korean_listed_company_is_alerted(self):
        article = english_article(
            'Micron Signs $5 Billion HBM Supply Agreement',
            summary='Micron signed a $5 billion supply agreement with Hanmi Semiconductor.')
        item = event(event_type='CONTRACT', title=article['title'], articles=[article])
        self.assertEqual(domestic_evidence(item), 'KOREAN_COMPANY_MENTION')
        self.assertTrue(qualified(item))

    def test_fed_policy_decisions_keep_domestic_relevance(self):
        cases = [('FOMC', 'Fed cuts interest rates by 25 basis points'),
                 ('POLICY', 'U.S. imposes 25% tariffs on imported semiconductors')]
        for event_type, title in cases:
            with self.subTest(event_type=event_type):
                item = event(event_type=event_type, title=title,
                             articles=[english_article(title)])
                self.assertEqual(domestic_evidence(item), 'MACRO_EVENT')
                self.assertTrue(qualified(item))

    def test_official_macro_source_is_domestic_relevant(self):
        item = event(event_type='EARNINGS', title='Consumer prices rose 0.2% in November',
                     articles=[english_article('Consumer prices rose 0.2% in November',
                                               source='BLS_CPI')])
        self.assertEqual(domestic_evidence(item), 'OFFICIAL_MACRO')


class DeliveryLedgerRecoveryTests(unittest.TestCase):
    def test_stale_sending_is_marked_uncertain_without_resending(self):
        state = empty_state()
        state['records'] = [record(notice_phase='sending')]
        counts = recover_stalled(state, NOW)
        self.assertEqual(counts['stalled'], 1)
        slot = state['records'][0]['notice']
        self.assertEqual(slot['phase'], 'uncertain')
        self.assertEqual(slot['recovery'], 'reservation_expired')
        # 같은 주기의 복구 대상 목록에 다시 잡히지 않는다.
        self.assertEqual(recover_stalled(state, NOW), {'stalled': 0, 'retried': 0, 'failed': 0})

    def test_recent_sending_is_left_alone(self):
        state = empty_state()
        state['records'] = [record(notice_phase='sending', notice_minutes=STALL_MINUTES - 11)]
        self.assertEqual(recover_stalled(state, NOW), {'stalled': 0, 'retried': 0, 'failed': 0})
        self.assertEqual(state['records'][0]['notice']['phase'], 'sending')

    def test_recent_uncertain_is_retried_once_then_closed(self):
        state = empty_state()
        state['records'] = [record(notice_phase='uncertain', notice_minutes=31, seen_minutes=90)]
        counts = recover_stalled(state, NOW)
        self.assertEqual(counts['retried'], 1)
        self.assertEqual(state['records'][0]['notice']['phase'], 'ready')
        self.assertEqual(state['records'][0]['notice']['recovery_count'], 1)
        # 다시 고착되면 재전송하지 않고 종결한다.
        state['records'][0]['notice']['phase'] = 'uncertain'
        state['records'][0]['notice']['phase_at'] = (NOW - timedelta(minutes=31)).isoformat()
        self.assertEqual(recover_stalled(state, NOW)['failed'], 1)
        self.assertEqual(state['records'][0]['notice']['phase'], 'failed')
        self.assertEqual(state['records'][0]['notice']['recovery'], 'retry_exhausted')

    def test_old_record_is_closed_instead_of_alerting_stale_news(self):
        state = empty_state()
        state['records'] = [record(notice_phase='uncertain', notice_minutes=31,
                                   seen_minutes=60 * 30)]
        counts = recover_stalled(state, NOW)
        self.assertEqual(counts['failed'], 1)
        self.assertEqual(state['records'][0]['notice']['phase'], 'failed')
        self.assertEqual(state['records'][0]['notice']['recovery'], 'stale_after_24h')

    def test_legacy_slots_without_timestamps_are_recovered_not_ignored(self):
        state = empty_state()
        item = record(notice_phase='sending')
        del item['notice']['phase_at']  # 패치 이전 상태 파일
        state['records'] = [item]
        self.assertEqual(recover_stalled(state, NOW)['stalled'], 1)

    def test_process_reports_and_retries_recovered_notice(self):
        state = empty_state()
        state['records'] = [record(notice_phase='uncertain', notice_minutes=31, seen_minutes=90)]
        send = Mock()
        analyze = Mock(return_value=([], {'analysis_status': {'analyzed_count': 0,
                                                              'selected_count': 0, 'excluded': []}}))
        report = process(state, Mock(), [], NOW, send, analyze)
        self.assertEqual(report['recovery']['retried'], 1)
        self.assertEqual(report['recovered'], 1)
        self.assertEqual(report['notices'], 1)
        self.assertIn('삼성전기', send.call_args.args[0])

    def test_process_closes_stuck_ledger_entries(self):
        state = empty_state()
        state['records'] = [record(notice_phase='sending', notice_minutes=45),
                            record(notice_phase='uncertain', notice_minutes=45, seen_minutes=60 * 30)]
        report = process(state, Mock(), [], NOW, Mock(), Mock())
        self.assertEqual(report['recovery'], {'stalled': 1, 'retried': 0, 'failed': 1})
        self.assertEqual(report['uncertain'], 1)  # sending→uncertain만 남고 failed는 제외
        self.assertEqual([r['notice']['phase'] for r in state['records']], ['uncertain', 'failed'])

    def test_saved_state_is_json_serialisable_after_recovery(self):
        state = empty_state()
        state['records'] = [record(notice_phase='uncertain', notice_minutes=31, seen_minutes=90)]
        process(state, Mock(), [], NOW, Mock(), Mock())
        restored = json.loads(json.dumps(state))
        self.assertIn(restored['records'][0]['notice']['phase'], {'sent', 'uncertain', 'failed'})


if __name__ == '__main__':
    unittest.main()
