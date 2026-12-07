"""The real CLI process and HTTP service must produce the same offline trajectory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from nego_v2.runtime_paths import RuntimePaths
from nego_v2.scenario import preset
from tools.recompute_export import verify
from v2_app import create_server


ROOT = Path(__file__).resolve().parent.parent


class CLIContracts(unittest.TestCase):
    def setUp(self):
        self.workspace = RuntimePaths.create().workspace
        self.temp = tempfile.TemporaryDirectory(prefix='v2-cli 中文 空格-', dir=self.workspace / '.agent_tmp')
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def cli(self, *args):
        return subprocess.run([sys.executable, '-B', str(ROOT / 'v2_cli.py'),
                               '--workspace', str(self.workspace), '--runtime-root', str(self.folder / 'cli-runtime'),
                               *map(str, args)], cwd=ROOT, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'},
                              capture_output=True, encoding='utf-8', errors='replace', timeout=40)

    def http_run(self, config):
        server = create_server(RuntimePaths.create(self.workspace, self.folder / ('http-' + uuid4().hex)))
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        client = build_opener(ProxyHandler({}))
        base = f'http://127.0.0.1:{server.server_port}/api/v2'

        def request(path, body=None):
            headers = {'Authorization': 'Bearer ' + server.app.token, 'Content-Type': 'application/json'}
            with client.open(Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers=headers), timeout=10) as response:
                return json.loads(response.read())

        try:
            snap = request('/sessions', {'scenario': config})
            sid = snap['id']
            request(f'/sessions/{sid}/commands', {'command_id': 'cli-equivalence', 'type': 'start', 'expected_version': 0})
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                snap = request(f'/sessions/{sid}')
                if snap['status'] not in ('created', 'running', 'pause_requested'):
                    break
                time.sleep(0.02)
            self.assertEqual(snap['status'], 'completed', snap.get('reason'))
            return request(f'/sessions/{sid}/export?format=json')
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()

    @staticmethod
    def canonical_trajectory(data):
        formal = []
        ignored = {'action_id', 'timestamp', 'event_id', 'session_id', 'cycle_attempt_id', 'command_id'}

        def clean(value):
            if isinstance(value, dict):
                return {k: clean(v) for k, v in value.items() if k not in ignored}
            if isinstance(value, list):
                return [clean(v) for v in value]
            return value

        for event in data['events']:
            if event['type'] in ('action', 'offer', 'counter', 'accepted', 'trade', 'rejected', 'blocked', 'expired', 'passed', 'cycle_end'):
                formal.append((event['cycle'], event['type'], event['actor_id'], clean(event['payload'])))
        return formal

    def test_rule_and_mock_cli_match_http_config_trajectory_and_recomputed_export(self):
        for mode in ('rule', 'mock'):
            with self.subTest(mode=mode):
                config = preset('cut_85', 5)
                config['run'].update(cycle_limit=10, interval_ms=0)
                for agent in config['agents']:
                    agent['policy'] = {'kind': mode}
                source = self.folder / f'{mode} 场景.json'
                output = self.folder / f'{mode} 精确导出.json'
                source.write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8')
                completed = self.cli('--scenario-file', source, '--cycles', '10', '--export', output)
                self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
                report = json.loads(completed.stdout.strip())
                self.assertEqual((report['status'], report['cycle']), ('completed', 10))
                cli_data = json.loads(output.read_text(encoding='utf-8'))
                http_data = self.http_run(config)
                self.assertEqual(cli_data['session']['config']['config_hash'], http_data['session']['config']['config_hash'])
                self.assertEqual(cli_data['session']['metrics'], http_data['session']['metrics'])
                self.assertEqual(self.canonical_trajectory(cli_data), self.canonical_trajectory(http_data))
                self.assertTrue(verify(cli_data)['verified'])
                self.assertTrue(verify(http_data)['verified'])
                independent = subprocess.run([sys.executable, '-B', str(ROOT / 'tools/recompute_export.py'), str(output)],
                                             cwd=ROOT, env=os.environ.copy(), capture_output=True,
                                             encoding='utf-8', errors='replace', timeout=15)
                self.assertEqual(independent.returncode, 0, independent.stderr)
                self.assertEqual(json.loads(independent.stdout)['cycles'], 10)

    def test_cli_csv_preserves_decimal_parameters_and_outputs_csv(self):
        csv_file = self.folder / '企业 参数.csv'
        csv_file.write_text('id,name,d,m,a,b,h,B,initial_quota\nA,甲,20,14,12.50,5.00,5.00,100.00,10\nB,乙,20,6,6.00,2.00,0.00,60.00,10\n', encoding='utf-8')
        output = self.folder / '参数 导出.csv'
        completed = self.cli('--preset', 'synthetic', '--agents', '2', '--csv-file', csv_file,
                             '--cycles', '7', '--mode', 'rule', '--export', output)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)['cycle'], 7)
        content = output.read_text(encoding='utf-8-sig')
        self.assertIn('baseline_utility', content)
        self.assertIn('money_unit', content)
        self.assertGreater(len(content.splitlines()), 14)

    def test_external_output_db_and_runtime_paths_rejected_without_creating_targets(self):
        outside = self.workspace.parent / ('nego-disallowed-' + uuid4().hex)
        self.assertFalse(outside.exists())
        cases = [('--export', outside / 'export.json'), ('--db', outside / 'ledger.db'),
                 ('--runtime-root', outside / 'runtime')]
        for option, target in cases:
            with self.subTest(option=option):
                completed = self.cli('--agents', '2', '--cycles', '1', option, target)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn('write_outside_workspace', completed.stderr)
                self.assertFalse(outside.exists(), 'A rejected path must not create directories or files')


if __name__ == '__main__':
    unittest.main()
