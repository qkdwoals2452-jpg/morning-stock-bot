"""Read-only replay of the actual persisted wire-copy records; never sends or saves state.

The original replay read the pair from the live orion-alert-state rolling window. That window
keeps only 7 days, so the 2026-10-29 Coveo/Anglera pair was pruned and the replay could no
longer find it. The two records are therefore taken verbatim from the alert-state commit that
stored them (orion-alert-state@887ed042770b98f2ae77dfa08c88759dbe4e8b27:data/breaking_state.json),
kept in fixtures/wire_duplicate_coveo_887ed0427.json together with that snapshot's state fields
and clock. No synthetic article replaces the actual records.
"""
from copy import deepcopy
from datetime import datetime
import json
import sys
from breaking_news import scan, equivalent, domestic_evidence, qualified
from event_engine import build_events
from event_identity_engine import duplicate_article

TITLE = 'Coveo Acquires Anglera to Make Product Data a Competitive Advantage in AI-Powered eCommerce'
PROVENANCE_COMMIT = '887ed042770b98f2ae77dfa08c88759dbe4e8b27'
ACTUAL_LINKS = sorted((
    'https://www.prnewswire.com/news-releases/coveo-acquires-anglera-to-make-product-data-a-competitive-advantage-in-ai-powered-ecommerce-302924144.html',
    'https://www.prnewswire.com/news-releases/coveo-acquires-anglera-to-make-product-data-a-competitive-advantage-in-ai-powered-ecommerce-895803317.html',
))

snapshot = json.load(open(sys.argv[1], encoding='utf-8'))
provenance = snapshot['provenance']
assert provenance['commit'] == PROVENANCE_COMMIT, 'Unexpected snapshot provenance'
records = [r for r in snapshot['records'] if r['event']['event_title'] == TITLE]
assert len(records) == 2, 'Actual duplicate pair unavailable; no synthetic replacement'
a, b = [r['event']['articles'][0] for r in records]
assert sorted((a['link'], b['link'])) == ACTUAL_LINKS, 'Records are not the actual stored pair'
assert a['link'] != b['link'] and duplicate_article(a, b)
events = build_events(deepcopy([a, b]))
assert len(events) == 1 and events[0]['source_bonus'] == 0
assert equivalent(records[0]['event'], records[1]['event'])
# The snapshot's own clock keeps both the stored record (7-day retention) and the second copy
# (36-hour freshness window) inside scan's window; the current wall clock would prune both.
now = datetime.fromisoformat(provenance['commit_at'])
assert now.tzinfo is not None
# Current first-alert routing rejects this foreign M&A: no KR market article, no Hangul text,
# no Korean listed company. A fresh state therefore queues nothing at the snapshot clock.
assert domestic_evidence(events[0]) == '' and not qualified(events[0]), \
    'Domestic routing changed: review the fresh-queue expectation of this replay'
existing = deepcopy(snapshot)
existing['records'] = [deepcopy(records[0])]
assert scan(existing, [deepcopy(b)], now) == (0, 0)
assert existing['records'] == [records[0]], 'Existing delivery evidence was changed'
new = {'version': 1, 'records': [], 'initialized_at': snapshot['initialized_at'],
       'activation': {'phase': 'sent'}}
assert scan(new, deepcopy([a, b]), now) == (0, 0)
assert new['records'] == []
print('ACTUAL WIRE REPLAY:', json.dumps({'stored_duplicates': len(records), 'merged_events': len(events),
      'source_bonus': events[0]['source_bonus'], 'duplicate_suppressed_by_equivalence': True,
      'fresh_queue_blocked_by_domestic_routing': True, 'already_sent_copy_requeued': False,
      'fresh_records': len(new['records']), 'replay_clock': provenance['commit_at'],
      'snapshot_commit': PROVENANCE_COMMIT, 'live_state_modified': False, 'telegram_sent': False}), flush=True)
