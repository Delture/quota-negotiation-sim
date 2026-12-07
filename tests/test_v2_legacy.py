"""The new historical entrance reads legacy records without mutating the source."""
import hashlib
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from legacy import db
from nego_v2 import legacy_v2
from legacy.market import MarketEnv
from nego_v2.runtime_paths import RuntimePaths
from v2_app import create_server


class LegacyAdapterTests(unittest.TestCase):
    def setUp(self):
        self.paths = RuntimePaths.create()
        self.temp = tempfile.TemporaryDirectory(prefix='legacy-ro-', dir=self.paths.workspace / '.agent_tmp')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / '原始 v1 数据.db'
        self.run_id = db.create_run(self.source, {'method': 'rule', 'scenario': 'normal_100', 'tokens': 123})
        env = MarketEnv('normal_100')
        first = env.step({'E': {'action': 'offer', 'to_id': 'A', 'direction': 'sell', 'qty': 1, 'comp': 0.5,
                                'reason': '</script><script>bad()</script> 原文'}}, list('ABCDE'))
        offer = next(e['offer_id'] for e in first['actions'] if e['agent_id'] == 'E')
        second = env.step({'A': {'action': 'accept', 'offer_id': offer}}, list('ABCDE'))
        db.save_round(self.source, self.run_id, first)
        db.save_round(self.source, self.run_id, second)
        db.save_period_snapshot(self.source, self.run_id, env.snapshot(), {'input_tokens': 123})

    def signature(self):
        return {p.name: (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                for p in self.root.iterdir() if p.is_file()}

    def test_list_and_detail_preserve_original_float_and_unknown_cost(self):
        before = self.signature()
        listing = legacy_v2.inspect(self.source, self.paths)
        self.assertEqual((listing['access'], listing['total']), ('sqlite_mode_ro_query_only', 1))
        self.assertEqual(listing['runs'][0]['trade_count'], 1)
        self.assertEqual(listing['runs'][0]['metadata']['tokens'], 123)
        detail = legacy_v2.inspect(self.source, self.paths, self.run_id)
        self.assertEqual(detail['trades'][0]['comp'], 0.5)
        self.assertIsInstance(detail['trades'][0]['comp'], float)
        self.assertEqual(detail['compatibility']['agent_cost_status'], 'unknown')
        self.assertEqual(self.signature(), before)

    def test_html_reuses_old_template_preserves_all_saved_values_and_escapes(self):
        before = self.signature()
        html = legacy_v2.html(self.source, [self.run_id], self.paths).decode('utf-8')
        match = re.search(r'window\.__REPLAY_DATA__\s*=\s*(.+?);\s*</script>', html, re.S)
        self.assertIsNotNone(match)
        self.assertNotIn('</script', match.group(1).lower())
        data = json.loads(match.group(1))
        self.assertEqual(data['runs'][0]['trades'][0]['comp'], 0.5)
        self.assertEqual(data['runs'][0]['welfare_bounds'], {'1': None})
        self.assertEqual(data['runs'][0]['period_snapshots'][0]['metrics']['input_tokens'], 123)
        self.assertIn('逐 agent 调用费用为未知', html)
        self.assertNotRegex(html, r'<(?:script|link)\b[^>]*\b(?:src|href)\s*=')
        self.assertEqual(self.signature(), before)

    def test_unknown_run_missing_file_wrong_schema_and_external_path_do_not_write(self):
        before = self.signature()
        with self.assertRaises(KeyError):
            legacy_v2.html(self.source, [self.run_id + 100], self.paths)
        with self.assertRaises(FileNotFoundError):
            legacy_v2.inspect(self.root / '不存在.db', self.paths)
        with self.assertRaises(ValueError):
            legacy_v2.inspect(self.paths.workspace.parent / 'outside.db', self.paths)
        with self.assertRaises(ValueError):
            legacy_v2.html(self.source, [], self.paths)
        self.assertEqual(self.signature(), before)
        invalid = self.root / '不是旧库.db'
        with closing(sqlite3.connect(invalid)) as conn:
            conn.execute('CREATE TABLE other(value TEXT)')
            conn.commit()
        signature = self.signature()
        with self.assertRaises(ValueError):
            legacy_v2.inspect(invalid, self.paths)
        self.assertEqual(self.signature(), signature)

    def test_committed_wal_rows_are_read_without_changing_database(self):
        with closing(sqlite3.connect(self.source)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('INSERT INTO runs(metadata) VALUES(?)', (json.dumps({'method': 'mock', 'original_cost': 0.125}),))
            writer.commit()
            before = self.source.read_bytes()
            wal = Path(str(self.source) + '-wal').read_bytes()
            listing = legacy_v2.inspect(self.source, self.paths)
            self.assertEqual(listing['total'], 2)
            self.assertEqual(listing['runs'][0]['metadata']['original_cost'], 0.125)
            self.assertEqual(self.source.read_bytes(), before)
            self.assertEqual(Path(str(self.source) + '-wal').read_bytes(), wal)

    def test_normal_http_legacy_list_and_export_are_authorized_and_readonly(self):
        before = self.source.read_bytes()
        server = create_server(RuntimePaths.create(self.paths.workspace, self.root / 'v2-runtime'))
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        client = build_opener(ProxyHandler({}))
        base = f'http://127.0.0.1:{server.server_port}'

        def post(path, body, token=None):
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['Authorization'] = 'Bearer ' + token
            try:
                response = client.open(Request(base + path, data=json.dumps(body).encode(), headers=headers), timeout=5)
            except HTTPError as exc:
                response = exc
            with response:
                return response.status, response.read(), response.headers

        try:
            payload = {'path': str(self.source)}
            self.assertEqual(post('/api/v2/legacy/list', payload)[0], 403)
            status, data, _ = post('/api/v2/legacy/list', payload, server.app.token)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(data)['runs'][0]['run_id'], self.run_id)
            status, data, headers = post('/api/v2/legacy/export', {**payload, 'run_ids': [self.run_id]}, server.app.token)
            self.assertEqual(status, 200)
            self.assertEqual(headers.get_content_type(), 'text/html')
            self.assertIn('attachment', headers['Content-Disposition'])
            self.assertIn(b'window.__REPLAY_DATA__', data)
            self.assertEqual(self.source.read_bytes(), before)
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()


if __name__ == '__main__':
    unittest.main()
