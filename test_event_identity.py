import copy
import unittest

from event_engine import calc_event_score, merge_same_events
from event_identity_engine import canonical_link, event_facts, same_event
from news_engine import remove_duplicates


def article(title, source='한국경제_경제', link='https://www.hankyung.com/article/1',
            date='2026-10-12T09:00:00+09:00', summary='계약 내용을 공시했다.'):
    return dict(title=title, source=source, link=link, published_at=date,
                summary=summary, market='KR')


TITLE = '기가비스, 삼성전자와 111억원 검사장비 공급계약 체결'


class EventIdentityTests(unittest.TestCase):
    def test_recorded_wsj_cross_feed_article_is_one_record_and_event(self):
        title = 'Anthropic’s Quarterly Revenue Jumped 45% to Nearly $17 Billion'
        url = 'https://www.wsj.com/tech/ai/anthropics-quarterly-revenue-jumped-45-to-nearly-17-billion-1c7e28b8'
        summary = 'The artificial-intelligence giant met with public-market investors Wednesday ahead of its planned IPO next month.'
        a = article(title, 'WSJ_Tech', url + '?mod=rss_Technology',
                    '2026-10-15T00:17:00+00:00', summary)
        b = article(title, 'WSJ_Markets', url + '?mod=rss_markets_main',
                    '2026-10-15T00:17:00+00:00', summary)
        a['market'] = b['market'] = 'US'
        original = copy.deepcopy([a, b])
        self.assertEqual(len(remove_duplicates([a, b])), 1)
        events = self.events(a, b)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['source_count'], 1)
        self.assertEqual(events[0]['source_bonus'], 0)
        self.assertEqual(events[0]['event_score'], 70)
        self.assertEqual([a, b], original)

    def test_wsj_tracking_cleanup_preserves_article_identity_and_other_queries(self):
        a = 'https://www.wsj.com/tech/article-a?mod=rss_Technology&id=111'
        b = 'https://www.wsj.com/tech/article-a?mod=rss_markets_main&id=222'
        c = 'https://www.wsj.com/tech/article-b?mod=rss_Technology&id=111'
        self.assertNotEqual(canonical_link(a), canonical_link(b))
        self.assertNotEqual(canonical_link(a), canonical_link(c))
        self.assertIn('id=111', canonical_link(a))
        for url in ['https://example.com/a?mod=rss_Technology',
                    'https://www.wsj.com.evil.example/a?mod=rss_Technology',
                    'https://www.wsj.com/a?mod=article123']:
            with self.subTest(url=url):
                self.assertEqual(canonical_link(url), url)

    def test_wsj_matching_title_is_not_enough_to_merge_different_articles(self):
        title = 'Anthropic’s Quarterly Revenue Jumped 45% to Nearly $17 Billion'
        a = article(title, 'WSJ_Tech', 'https://www.wsj.com/tech/article-a?mod=rss_Technology')
        b = article(title, 'WSJ_Markets', 'https://www.wsj.com/tech/article-b?mod=rss_markets_main')
        self.assertEqual(len(remove_duplicates([a, b])), 2)
        self.assertEqual(len(self.events(a, b)), 2)

    def events(self, *articles):
        return merge_same_events(copy.deepcopy(list(articles)))

    def test_different_counterparty_amount_and_product_are_separate(self):
        a = article(TITLE)
        b = article('기가비스, LG전자와 220억원 냉각장비 공급계약 체결',
                    '매일경제_기업', 'https://www.mk.co.kr/news/business/2')
        events = self.events(a, b)
        self.assertEqual(len(events), 2)
        self.assertEqual(len({e['event_key'] for e in events}), 2)
        for event in events:
            self.assertEqual(event['event_subject_key'], '기가비스_CONTRACT')
            self.assertEqual(event['source_bonus'], 0)
            self.assertEqual(event['event_score'], calc_event_score(event['articles'][0])[0])

    def test_each_known_conflicting_fact_blocks_merge(self):
        for title in [TITLE.replace('삼성전자', 'LG전자'), TITLE.replace('111억원', '112억원'),
                      TITLE.replace('검사장비', '냉각장비')]:
            with self.subTest(title=title):
                self.assertEqual(len(self.events(article(TITLE), article(title))), 2)

    def test_contract_dates_are_not_publication_dates(self):
        a = article('기가비스, 10월 11일 삼성전자와 111억원 검사장비 공급계약 체결')
        b = article('기가비스, 10월 12일 삼성전자와 111억원 검사장비 공급계약 체결')
        self.assertEqual(len(self.events(a, b)), 2)
        self.assertEqual(event_facts(article(TITLE))['event_dates'], [])

    def test_contract_years_and_locations_conflict(self):
        for suffix_a, suffix_b in [('3년간', '5년간'), ('평택공장', '울산공장')]:
            a = article(TITLE + ' ' + suffix_a)
            b = article(TITLE + ' ' + suffix_b)
            with self.subTest(suffix_a=suffix_a):
                self.assertFalse(same_event(a, b))

    def test_korean_amount_units_and_decimal_are_not_mixed(self):
        a = article(TITLE.replace('111억원', '1.11조원'))
        b = article(TITLE.replace('111억원', '11100억원'))
        self.assertEqual(event_facts(a)['amounts'], event_facts(b)['amounts'])
        self.assertTrue(same_event(a, b))
        self.assertFalse(same_event(article(TITLE.replace('111억원', '111.5억원')), article(TITLE.replace('111억원', '1115억원'))))

    def test_compound_korean_amount_is_one_amount(self):
        a = article(TITLE.replace('111억원', '1조 2000억원'))
        b = article(TITLE.replace('111억원', '1.2조원'))
        self.assertEqual(event_facts(a)['amounts'], ['KRW:1200000000000'])
        self.assertTrue(same_event(a, b))

    def test_currency_and_unknown_currency_are_kept_explicit(self):
        self.assertFalse(same_event(article(TITLE), article(TITLE.replace('111억원', '111억달러'))))
        self.assertEqual(event_facts(article(TITLE.replace('111억원', '111억')))['amounts'], ['UNKNOWN:11100000000'])
        self.assertEqual(event_facts(article('Company signs $2 billion deal with Nvidia'))['amounts'], ['USD:2000000000'])

    def test_compact_currency_scales_keep_their_magnitude(self):
        for amount, expected in [('$3.2B', 'USD:3200000000'),
                                 ('$3.2M', 'USD:3200000'),
                                 ('USD 3.2bn', 'USD:3200000000'),
                                 ('$3.2mn', 'USD:3200000'),
                                 ('$1.5T', 'USD:1500000000000'),
                                 ('€3.2m', 'EUR:3200000'),
                                 ('KRW 3.2b', 'KRW:3200000000')]:
            with self.subTest(amount=amount):
                self.assertEqual(event_facts(article(f'Company signs {amount} deal with Acme'))['amounts'], [expected])

    def test_compact_million_and_billion_do_not_merge_or_corroborate(self):
        a = article('기가비스, Acme와 $3.2B 검사장비 공급계약 체결', summary='첫 번째 합성 계약')
        b = article('기가비스, Acme와 검사장비 $3.2M 공급계약 확정',
                    '매일경제_기업', 'https://www.mk.co.kr/news/business/synthetic', summary='두 번째 합성 계약')
        original = copy.deepcopy([a, b])
        self.assertFalse(same_event(a, b))
        events = self.events(a, b)
        self.assertEqual(len(events), 2)
        self.assertTrue(all(event['source_bonus'] == 0 for event in events))
        self.assertEqual([a, b], original)

    def test_compact_and_spelled_scales_agree_without_consuming_word_prefix(self):
        for compact, spelled in [('$3.2B', '$3.2 billion'), ('$3.2M', '$3.2 million'),
                                 ('$1.5T', '$1.5 trillion')]:
            with self.subTest(compact=compact):
                self.assertEqual(event_facts(article(f'Company signs {compact} deal with Acme'))['amounts'],
                                 event_facts(article(f'Company signs {spelled} deal with Acme'))['amounts'])
        self.assertEqual(event_facts(article('Company signs $3.2 bond deal with Acme'))['amounts'], ['USD:3.2'])

    def test_anonymous_counterparty_does_not_establish_same_contract(self):
        a = article(TITLE.replace('삼성전자', '중국 업체'))
        b = article(TITLE.replace('삼성전자', '중국 업체'), '매일경제_기업', 'https://www.mk.co.kr/news/business/2')
        self.assertFalse(same_event(a, b))
        self.assertEqual(len(self.events(a, b)), 2)

    def test_missing_amount_does_not_bridge_two_contracts(self):
        a = article(TITLE)
        bridge = article(TITLE.replace('111억원 ', ''), '매일경제_기업', 'https://www.mk.co.kr/news/business/2')
        b = article(TITLE.replace('111억원', '220억원'), '이데일리_기업', 'https://www.edaily.co.kr/news/3')
        self.assertEqual(len(self.events(a, bridge, b)), 3)

    def test_all_group_members_must_match(self):
        a = article(TITLE)
        b = article(TITLE.replace('삼성전자', '삼성전자와 LG전자'), '매일경제_기업', 'https://www.mk.co.kr/news/business/2')
        c = article(TITLE.replace('삼성전자', 'LG전자'), '이데일리_기업', 'https://www.edaily.co.kr/news/3')
        events = self.events(a, b, c)
        self.assertEqual(len(events), 3)
        self.assertFalse(any(a['title'] in [x['title'] for x in e['articles']] and c['title'] in [x['title'] for x in e['articles']] for e in events))

    def test_generic_joined_nouns_are_not_named_counterparties(self):
        for title in ['기가비스, 검사와 공급에 111억원 투자 확정',
                      '기가비스, A사와 111억원 검사장비 공급계약 체결']:
            with self.subTest(title=title):
                self.assertEqual(event_facts(article(title))['counterparties'], [])

    def test_old_same_title_is_not_current_contract(self):
        self.assertFalse(same_event(article(TITLE), article(TITLE, date='2025-10-12T09:00:00+09:00')))

    def test_undated_articles_need_article_identifier(self):
        a, b = article(TITLE, date=''), article(TITLE, link='https://www.hankyung.com/article/2', date='')
        self.assertFalse(same_event(a, b))

    def test_same_contract_can_merge_and_get_verified_publisher_bonus(self):
        a = article(TITLE, summary='검사장비 계약금액 111억원을 공시했다.')
        b = article('기가비스, 삼성전자와 검사장비 111억원 공급계약 확정',
                    '매일경제_기업', 'https://www.mk.co.kr/news/business/2', summary='삼성전자 검사장비 납품 계약을 체결했다.')
        events = self.events(a, b)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['source_count'], 2)
        self.assertEqual(events[0]['source_bonus'], 10)
        self.assertEqual(events[0]['event_score'], min(100, max(calc_event_score(a)[0], calc_event_score(b)[0]) + 10))

    def test_two_feeds_from_same_publisher_are_one_source(self):
        a = article(TITLE)
        b = article(TITLE, '한국경제_증권', 'https://www.hankyung.com/article/2', summary='다른 요약 문장')
        event = self.events(a, b)[0]
        self.assertEqual(event['source_count'], 1)
        self.assertEqual(event['source_bonus'], 0)

    def test_copied_summary_and_missing_body_do_not_add_bonus(self):
        for summary in ['동일한 보도자료 본문', '']:
            a = article(TITLE, summary=summary)
            b = article(TITLE, '매일경제_기업', 'https://www.mk.co.kr/news/business/2', summary=summary)
            self.assertEqual(self.events(a, b)[0]['source_bonus'], 0)

    def test_unknown_source_labels_do_not_add_bonus(self):
        a = article(TITLE, 'feed_a', 'https://a.example/1', summary='요약 A')
        b = article(TITLE, 'feed_b', 'https://b.example/2', summary='요약 B')
        self.assertEqual(self.events(a, b)[0]['source_bonus'], 0)

    def test_news_stage_retains_distinct_contracts_before_event_engine(self):
        a = article(TITLE)
        b = article(TITLE.replace('111억원', '220억원'), link='https://www.hankyung.com/article/2')
        self.assertEqual(len(remove_duplicates([a, b])), 2)

    def test_only_actual_duplicate_records_are_removed(self):
        a = article(TITLE)
        b = article(TITLE, link=a['link'] + '?utm_source=rss#section')
        c = article(TITLE, link='https://www.hankyung.com/article/2')
        self.assertEqual(len(remove_duplicates([a, b, c])), 2)

    def test_article_id_query_is_not_removed(self):
        a = 'https://n.news.naver.com/article?oid=001&aid=111&utm_source=x'
        b = 'https://n.news.naver.com/article?oid=001&aid=222&utm_source=y'
        self.assertNotEqual(canonical_link(a), canonical_link(b))

    def test_identity_is_stable_when_input_order_changes(self):
        a = article(TITLE)
        b = article(TITLE, '매일경제_기업', 'https://www.mk.co.kr/news/business/2', summary='다른 본문')
        self.assertEqual(self.events(a, b)[0]['event_key'], self.events(b, a)[0]['event_key'])


if __name__ == '__main__':
    unittest.main()
