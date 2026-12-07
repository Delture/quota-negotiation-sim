"""Sparse indexed pages preserve cursor, session and authorization boundaries."""
from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlencode

from nego_v2.runtime_paths import RuntimePaths
from nego_v2.scenario import normalize, preset
from nego_v2.storage_v2 import Store
import test_v2_http


class SparseEventPages(unittest.TestCase):
    def setUp(self):
        self.paths = RuntimePaths.create().activate()
        self.folder = tempfile.TemporaryDirectory(dir=self.paths.workspace / '.agent_tmp', prefix='g12-pages-')
        self.addCleanup(self.folder.cleanup)
        self.store = Store(Path(self.folder.name) / 'pages.db', self.paths)
        self.addCleanup(self.store.close)
        self.sid = self.store.create(normalize(preset(count=2)))['id']
        self.expected = []
        with self.store.transaction() as conn:
            for number in range(1300):
                is_trade = number in (5, 300, 500, 800, 1100)
                event = self.store._append(conn, self.sid, {
                    'type': 'trade' if is_trade else 'progress', 'cycle': 0,
                    'state_version': 0, 'generation': 0, 'visibility': 'public',
                    'offer_id': 'same-offer' if is_trade else None,
                    'payload': {'negotiation_id': 'same-chain' if is_trade else 'unrelated',
                                'fixture_number': number}})
                if is_trade:
                    self.expected.append(event)
        self.end = self.store.get(self.sid)['last_seq']

    def test_sparse_forward_pages_are_complete_unique_and_bounded(self):
        cursor = 0
        collected = []
        for page_number in range(3):
            page = self.store.events(self.sid, after=cursor, limit=2, until=self.end,
                                     event_type='trade')
            self.assertEqual(page['events'], self.expected[page_number * 2:page_number * 2 + 2])
            self.assertEqual(page['has_more'], page_number < 2)
            self.assertGreater(page['next_cursor'], cursor)
            collected.extend(page['events'])
            cursor = page['next_cursor']
        self.assertEqual(collected, self.expected)
        self.assertEqual(cursor, self.end)
        self.assertEqual(self.store.events(self.sid, after=cursor, event_type='trade')['events'], [])
        historical = self.store.events(self.sid, until=self.expected[2]['seq'], event_type='trade')
        self.assertEqual(historical['events'], self.expected[:3])
        self.assertFalse(historical['has_more'])
        self.assertEqual(historical['next_cursor'], self.expected[2]['seq'])

    def test_trade_tail_counts_matches_across_sparse_history(self):
        page = self.store.events(self.sid, tail=2, event_type='trade')
        self.assertEqual(page['events'], self.expected[-2:])
        self.assertTrue(page['has_more'])
        self.assertEqual(page['next_cursor'], self.end)
        self.assertEqual(page['scanned_from'], self.expected[-2]['seq'] - 1)
        self.assertEqual(page['scanned_to'], self.end)
        earlier = self.store.events(self.sid, tail=2, until=page['events'][0]['seq'] - 1,
                                    event_type='trade')
        self.assertEqual(earlier['events'], self.expected[1:3])
        earliest = self.store.events(self.sid, tail=2, until=earlier['events'][0]['seq'] - 1,
                                     event_type='trade')
        self.assertEqual(earliest['events'], self.expected[:1])
        self.assertFalse(earliest['has_more'])
        self.assertEqual(earliest['scanned_from'], 0)
        bounded = self.store.events(self.sid, after=self.expected[2]['seq'], tail=5,
                                    until=self.expected[3]['seq'], event_type='trade')
        self.assertEqual(bounded['events'], self.expected[3:4])
        self.assertFalse(bounded['has_more'])
        self.assertEqual(bounded['scanned_from'], self.expected[2]['seq'])

    def test_chain_offer_intersection_and_literal_parameters(self):
        for filters in ({'negotiation_id': 'same-chain'}, {'offer_id': 'same-offer'},
                        {'negotiation_id': 'same-chain', 'offer_id': 'same-offer'},
                        {'event_type': 'trade', 'negotiation_id': 'same-chain', 'offer_id': 'same-offer'}):
            first = self.store.events(self.sid, limit=3, **filters)
            last = self.store.events(self.sid, after=first['next_cursor'], limit=3, **filters)
            self.assertEqual(first['events'] + last['events'], self.expected)
            self.assertTrue(first['has_more'])
            self.assertFalse(last['has_more'])
            self.assertEqual(last['next_cursor'], self.end)
        for filters in ({'negotiation_id': "same-chain' OR 1=1 --"},
                        {'offer_id': "same-offer' OR 1=1 --"},
                        {'event_type': 'trade', 'negotiation_id': 'same-chain', 'offer_id': 'absent'}):
            page = self.store.events(self.sid, **filters)
            self.assertEqual(page['events'], [])
            self.assertFalse(page['has_more'])
            self.assertEqual(page['next_cursor'], self.end)
        other = self.store.create(normalize(preset(count=2)))['id']
        self.assertEqual(self.store.events(other, event_type='trade')['events'], [])

    def test_query_plans_seek_matching_type_chain_and_offer(self):
        for filters, expected_index in (({'event_type': 'trade'}, 'v2_event_type'),
                                        ({'negotiation_id': 'same-chain'}, 'v2_chain'),
                                        ({'offer_id': 'same-offer'}, 'v2_offer_events')):
            queries = []
            self.store.conn.set_trace_callback(queries.append)
            try:
                self.store.events(self.sid, limit=2, **filters)
            finally:
                self.store.conn.set_trace_callback(None)
            query = next(sql for sql in queries if 'INDEXED BY ' + expected_index in sql)
            plan = ' '.join(row['detail'] for row in self.store.conn.execute('EXPLAIN QUERY PLAN ' + query))
            self.assertIn('SEARCH', plan)
            self.assertIn(expected_index, plan)
            self.assertIn('seq>?', plan)
            self.assertNotIn('TEMP B-TREE', plan)

    def test_unfiltered_tail_and_schema_history_remain_compatible(self):
        page = self.store.events(self.sid, tail=2)
        self.assertEqual([event['seq'] for event in page['events']], [self.end - 1, self.end])
        self.assertEqual([event['type'] for event in page['events']], ['progress', 'progress'])
        before = self.store.get(self.sid)
        self.assertEqual(self.store.conn.execute('PRAGMA user_version').fetchone()[0], 3)
        self.store.events(self.sid, event_type='trade')
        self.assertEqual(self.store.get(self.sid), before)

    def test_filter_rejects_unknown_type_and_caps_page_size(self):
        with self.assertRaisesRegex(ValueError, 'unsupported_event_type_filter'):
            self.store.events(self.sid, event_type="trade' OR 1=1 --")
        for number in range(510):
            self.store.note(self.sid, 'trade', {'fixture_number': number})
        page = self.store.events(self.sid, limit=100000, event_type='trade')
        self.assertEqual(len(page['events']), 500)
        self.assertTrue(page['has_more'])
        tail = self.store.events(self.sid, tail=100000, event_type='trade')
        self.assertEqual(len(tail['events']), 500)
        self.assertTrue(tail['has_more'])
        self.assertEqual(len(self.store.events(self.sid, limit=0, event_type='trade')['events']), 1)

    def test_missing_indexes_recreated_on_schema3_and_schema4_backup_copies(self):
        def rows(conn):
            tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {name: [tuple(row) for row in conn.execute('SELECT * FROM "' + name + '" ORDER BY rowid')] for name in tables}
        for version, kind in ((3, 'cut_85'), (4, 'electricity')):
            original_path = Path(self.folder.name) / f'original-v{version}.db'
            original = Store(original_path, self.paths)
            sid = original.create(normalize(preset(kind, 2)))['id']
            for index in ('v2_event_type', 'v2_chain', 'v2_offer_events'):
                original.conn.execute('DROP INDEX ' + index)
            expected_rows = rows(original.conn)
            expected_snapshot = original.get(sid)
            copy_path = Path(self.folder.name) / f'backup-v{version}.db'
            original.backup(copy_path)
            original.close()
            original_hash = hashlib.sha256(original_path.read_bytes()).hexdigest()
            for repeat in range(2):
                restored = Store(copy_path, self.paths)
                try:
                    self.assertEqual(restored.conn.execute('PRAGMA user_version').fetchone()[0], version)
                    self.assertEqual(restored.conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                    self.assertEqual(rows(restored.conn), expected_rows)
                    self.assertEqual(restored.get(sid), expected_snapshot)
                    for name in ('v2_event_type', 'v2_chain', 'v2_offer_events'):
                        self.assertIsNotNone(restored.conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone())
                    self.assertEqual(restored.events(sid, event_type='trade')['events'], [])
                    self.assertEqual(restored.events(sid, negotiation_id='none')['events'], [])
                    self.assertEqual(restored.events(sid, offer_id='none')['events'], [])
                finally:
                    restored.close()
            self.assertEqual(hashlib.sha256(original_path.read_bytes()).hexdigest(), original_hash)


class EventPageHTTP(unittest.TestCase):
    setUp = test_v2_http.HTTPContracts.setUp
    stop_server = test_v2_http.HTTPContracts.stop_server
    request = test_v2_http.HTTPContracts.request
    ok = test_v2_http.HTTPContracts.ok
    snapshot = test_v2_http.HTTPContracts.snapshot
    command = test_v2_http.HTTPContracts.command
    wait_for = test_v2_http.HTTPContracts.wait_for
    agent_token = test_v2_http.HTTPContracts.agent_token
    fixed_trade = test_v2_http.HTTPContracts.fixed_trade

    def test_filtered_http_applies_authorization_and_empty_pages_advance(self):
        sid, snapshot, events, trade = self.fixed_trade()
        store = self.server.app.store
        hidden = store.note(sid, 'trade', deepcopy(trade['payload']), visibility=['D'])
        public = store.note(sid, 'trade', deepcopy(trade['payload']))
        # A hidden event can precede a visible one even with the same type.
        # Use C's token and hide one fixture event from C; actual trades stay
        # participant-visible, as required by the existing event projection.
        token = self.agent_token(sid, 'C')
        route = f'/api/v2/sessions/{sid}/events?event_type=trade&limit=1&after_seq={trade["seq"]}'
        private_page = self.ok(route, token=token)
        self.assertEqual(private_page['events'], [])
        self.assertTrue(private_page['has_more'])
        self.assertEqual(private_page['next_cursor'], hidden['seq'])
        public_page = self.ok(f'/api/v2/sessions/{sid}/events?event_type=trade&limit=1&after_seq={private_page["next_cursor"]}', token=token)
        self.assertEqual([event['seq'] for event in public_page['events']], [public['seq']])
        projected = public_page['events'][0]['payload']
        self.assertEqual(set(projected['before']), {'C'})
        self.assertEqual(set(projected['after']), {'C'})
        self.assertFalse(public_page['has_more'])
        tail = self.ok(f'/api/v2/sessions/{sid}/events?event_type=trade&tail=1&until_seq={hidden["seq"]}', token=token)
        self.assertEqual(tail['events'], [])
        self.assertEqual(tail['scanned_from'], hidden['seq'] - 1)
        self.assertEqual(tail['scanned_to'], hidden['seq'])
        self.assertTrue(tail['has_more'])
        observer = self.ok(f'/api/v2/sessions/{sid}/events?event_type=trade&until_seq={hidden["seq"]}')
        self.assertEqual([event['seq'] for event in observer['events']], [trade['seq'], hidden['seq']])
        self.assertIn('C', observer['events'][-1]['payload']['before'])
        status, _, _ = self.request(f'/api/v2/sessions/{sid}/events/{hidden["seq"]}', token=token)
        self.assertEqual(status, 403)
        other = self.ok('/api/v2/sessions', {'scenario': preset(count=2)})['id']
        status, _, _ = self.request(f'/api/v2/sessions/{other}/events?event_type=trade', token=token)
        self.assertEqual(status, 403)

    def test_filtered_http_matches_existing_projection_and_historical_boundary(self):
        sid, snapshot, events, trade = self.fixed_trade()
        for token in (self.token, self.agent_token(sid, 'C')):
            all_page = self.ok(f'/api/v2/sessions/{sid}/events?limit=500', token=token)
            expected = [event for event in all_page['events'] if event['type'] == 'trade']
            filtered = self.ok(f'/api/v2/sessions/{sid}/events?event_type=trade', token=token)
            self.assertEqual(filtered['events'], expected)
            empty = self.ok(f'/api/v2/sessions/{sid}/events?event_type=trade&until_seq={trade["seq"] - 1}', token=token)
            self.assertEqual(empty['events'], [])
            self.assertFalse(empty['has_more'])
            self.assertEqual(empty['next_cursor'], trade['seq'] - 1)
        query = urlencode({'event_type': "trade' OR 1=1 --"})
        status, result, _ = self.request(f'/api/v2/sessions/{sid}/events?{query}')
        self.assertEqual(status, 400)
        self.assertIn('unsupported_event_type_filter', str(result))


if __name__ == '__main__':
    unittest.main()
