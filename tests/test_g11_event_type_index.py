"""An index-only schema3 upgrade preserves history and avoids scanning other event types."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from nego_v2.runtime_paths import RuntimePaths
from nego_v2.scenario import normalize, preset
from nego_v2.storage_v2 import Store


REBIND_QUERY = "SELECT data FROM v2_events WHERE session_id=? AND type='connection_rebound' AND seq<=? ORDER BY seq"
INITIAL_QUERY = "SELECT min(seq) FROM v2_events WHERE session_id=? AND type='initial'"


class EventTypeIndex(unittest.TestCase):
    def setUp(self):
        self.paths = RuntimePaths.create(runtime='data/g1.1-tests/event-type-index').activate()
        self.folder = tempfile.TemporaryDirectory(dir=self.paths.directory(self.paths.runtime), prefix='fixture-')
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def store(self, name):
        value = Store(self.root / name, self.paths)
        self.addCleanup(value.close)
        return value

    def measured_query(self, conn, query, parameters):
        count = [0]
        def progress():
            count[0] += 1
            return 0
        conn.set_progress_handler(progress, 1)
        try:
            result = [tuple(row) for row in conn.execute(query, parameters)]
        finally:
            conn.set_progress_handler(None, 0)
        return result, count[0]

    def test_query_plan_seeks_type_and_sequence_without_scanning_unrelated_events(self):
        store = self.store('query-plan.db')
        sid = store.create(normalize(preset(count=2)))['id']
        # Build only a new fixture: never remove indexes from historical data.
        with store.transaction():
            for index in range(1200):
                store.note(sid, 'progress', {'fixture_index': index})
            store.note(sid, 'connection_rebound', {'connection_id': 'fixture', 'connection_version': 2}, 'A', ['A'])
        end = store.get(sid)['last_seq']
        parameters = (sid, end)
        indexed, indexed_steps = self.measured_query(store.conn, REBIND_QUERY, parameters)
        plan = ' '.join(row['detail'] for row in store.conn.execute('EXPLAIN QUERY PLAN ' + REBIND_QUERY, parameters))
        initial_plan = ' '.join(row['detail'] for row in store.conn.execute('EXPLAIN QUERY PLAN ' + INITIAL_QUERY, (sid,)))
        self.assertIn('v2_event_type', plan)
        self.assertIn('type=?', plan)
        self.assertIn('seq<?', plan)
        self.assertNotIn('TEMP B-TREE', plan)
        self.assertIn('v2_event_type', initial_plan)
        # The uncached alternate SQL text forces SQLite to replan after DROP.
        store.conn.execute('DROP INDEX v2_event_type')
        unindexed, unindexed_steps = self.measured_query(store.conn, REBIND_QUERY + ' ', parameters)
        self.assertEqual(indexed, unindexed)
        self.assertGreater(unindexed_steps, 1000)
        self.assertLess(indexed_steps * 10, unindexed_steps)
        print(f'event_type_index_query_plan={plan}; vm_steps_indexed={indexed_steps}; vm_steps_unindexed={unindexed_steps}')

    def test_existing_schema3_copy_adds_index_idempotently_without_changing_history(self):
        source = self.store('schema3-unindexed-original.db')
        config = preset(count=2)
        for agent in config['agents']:
            agent['policy'] = {'kind': 'model', 'connection_id': 'original', 'connection_version': 1, 'model': 'model-v1'}
        sid = source.create(normalize(config))['id']
        first = source.note(sid, 'connection_rebound', {'connection_id': 'original', 'connection_version': 2,
                           'model': 'model-v2', 'config_hash': 'hash-v2', 'mixed_configuration': True}, 'A', ['A'])
        middle = source.note(sid, 'progress', {'stage': 'no ledger change'})
        last = source.note(sid, 'connection_rebound', {'connection_id': 'replacement', 'connection_version': 1,
                          'model': 'model-other', 'config_hash': 'hash-other', 'mixed_configuration': True}, 'B', ['B'])
        source.conn.execute('DROP INDEX v2_event_type')
        self.assertEqual(source.conn.execute('PRAGMA user_version').fetchone()[0], 3)
        expected = {seq: source.get(sid, seq) for seq in (1, first['seq'], middle['seq'], last['seq'])}
        expected[None] = source.get(sid)
        self.assertEqual(expected[1]['model_bindings']['A']['connection_version'], 1)
        self.assertFalse(expected[1]['mixed_configuration'])
        self.assertEqual(expected[first['seq']]['model_bindings']['A']['connection_version'], 2)
        self.assertEqual(expected[middle['seq']]['model_bindings']['B']['connection_id'], 'original')
        self.assertEqual(expected[last['seq']]['model_bindings']['B']['connection_id'], 'replacement')
        def all_rows(conn):
            tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {name: [tuple(row) for row in conn.execute('SELECT * FROM "' + name + '" ORDER BY rowid')] for name in tables}
        before = all_rows(source.conn)
        source.backup(self.root / 'upgrade-copy.db')
        source.close()
        original_hash = hashlib.sha256(source.path.read_bytes()).hexdigest()
        for _ in range(2):
            upgraded = Store(self.root / 'upgrade-copy.db', self.paths)
            try:
                self.assertEqual(upgraded.conn.execute('PRAGMA user_version').fetchone()[0], 3)
                self.assertEqual(upgraded.conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual([row['name'] for row in upgraded.conn.execute('PRAGMA index_info(v2_event_type)')],
                                 ['session_id', 'type', 'seq'])
                self.assertEqual(all_rows(upgraded.conn), before)
                for seq, snapshot in expected.items():
                    self.assertEqual(upgraded.get(sid, seq), snapshot)
            finally:
                upgraded.close()
        self.assertEqual(hashlib.sha256(source.path.read_bytes()).hexdigest(), original_hash)
        with closing(sqlite3.connect(source.path.as_uri() + '?mode=ro', uri=True)) as original:
            self.assertIsNone(original.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='v2_event_type'").fetchone())


if __name__ == '__main__':
    unittest.main()
