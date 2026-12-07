"""Verify exported physical data with an implementation-independent verifier."""
from copy import deepcopy
import tempfile
from pathlib import Path
import unittest

from nego_v2.scenario import preset
from nego_v2.engine_v2 import advance
from nego_v2.policies import agent_view
from nego_v2.concession import rule_decide
from nego_v2.storage_v2 import Store
from nego_v2.runtime_paths import RuntimePaths, isolated_temp_dir
from nego_v2 import replay_v2
from tools.recompute_energy_export import verify, VerificationError


class RecomputeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(dir=isolated_temp_dir())
        store = Store(Path(cls.temp.name) / 'energy.db', RuntimePaths.create())
        try:
            config = preset('electricity')
            row = store.create(config)
            sid = row['id']
            store.command(sid, dict(type='start', command_id='start'))
            state, memory = store.get(sid)['state'], {}
            for cycle in range(12):
                actions = {}
                for agent in config['agents']:
                    aid = agent['id']
                    actions[aid], memory[aid], _ = rule_decide(agent_view(config, state, aid), memory.get(aid))
                next_state, events = advance(config, state, actions)
                store.commit_cycle(sid, state, next_state, events, 'cycle-' + str(cycle))
                state = next_state
            cls.export = replay_v2.collect(store, sid, {'role': 'observer'})
            cls.csv = replay_v2.render(cls.export, 'csv')[0].decode('utf-8-sig')
            cls.trade_seq = next(e['seq'] for e in cls.export['events'] if e['type'] == 'trade')
            cls.history = replay_v2.collect(store, sid, {'role': 'observer'}, cls.trade_seq)
            cls.agent_export = replay_v2.collect(store, sid, {'role': 'agent', 'agent_id': 'A', 'session_id': sid})
        finally:
            store.close()

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_twelve_cycles_json_csv_and_trade_cursor(self):
        result = verify(self.export, self.csv)
        self.assertTrue(result['verified'])
        self.assertTrue(result['csv_verified'])
        self.assertEqual(result['trades'], 1)
        self.assertEqual(result['completed_cycles'], 12)
        self.assertEqual(result['csv_rows'], len(self.export['series']))
        history = verify(self.history)
        self.assertEqual(history['cursor_seq'], self.trade_seq)
        self.assertEqual(history['trades'], 1)

    def test_physical_input_reconstruction_does_not_trust_internal_aliases(self):
        data = deepcopy(self.export)
        for agent in data['session']['config']['agents']:
            agent['a'] = '99999'
            agent['b'] = '99999'
            agent['h'] = '99999'
        data['session']['config']['money']['base_fee'] = '99999'
        # Aliases are independently checked, never trusted for the oracle.
        with self.assertRaisesRegex(VerificationError, 'config hash'):
            verify(data)
        from nego_v2.scenario import canonical_hash
        data['session']['config']['config_hash'] = canonical_hash(data['session']['config'])
        with self.assertRaisesRegex(VerificationError, 'alias'):
            verify(data)

    def test_tampered_sample_trade_and_csv_are_rejected(self):
        def change_trade(data):
            next(e for e in data['events'] if e['type'] == 'trade')['payload']['quantity_kwh'] = '80.0'
        for mutate in (lambda d: d['series'][0].update(bill='99.00'), change_trade,
                       lambda d: d['snapshots'][0]['metrics']['agents']['A'].update(hard_min_energy='0'),
                       lambda d: d['session']['state']['accounts']['A'].update(comp_paid='999'),
                       lambda d: d['series'].append(deepcopy(d['series'][0])),
                       lambda d: d['events'].pop(2)):
            data = deepcopy(self.export)
            mutate(data)
            with self.assertRaises(VerificationError):
                verify(data)
        with self.assertRaises(VerificationError):
            verify(self.export, self.csv.replace('electricity_metrics_v1', 'quota_metrics_v2.0', 1))

    def test_enterprise_and_legacy_exports_cannot_claim_full_verification(self):
        with self.assertRaises(VerificationError):
            verify(self.agent_export)
        data = deepcopy(self.export)
        data['session']['config']['model_version'] = 'piecewise_v2'
        with self.assertRaises(VerificationError):
            verify(data)


if __name__ == '__main__':
    unittest.main()
