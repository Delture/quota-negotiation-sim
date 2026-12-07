"""Saved three-condition plans remain honest through the actual HTTP endpoint."""
from copy import deepcopy
import json
import threading
import unittest
from uuid import uuid4

from nego_v2.runtime_paths import RuntimePaths
from nego_v2.scenario import normalize, preset
from v2_app import create_server
import test_v2_http
from test_v2_intake_model import fake_gateway, response


class PlannedComparisonHTTP(unittest.TestCase):
    stop_server = test_v2_http.HTTPContracts.stop_server
    request = test_v2_http.HTTPContracts.request
    ok = test_v2_http.HTTPContracts.ok
    agent_token = test_v2_http.HTTPContracts.agent_token

    def setUp(self):
        RuntimePaths.create(runtime='data/g1.1-tests/comparison-http').activate()
        test_v2_http.HTTPContracts.setUp(self)

    def plan(self, connection=None):
        return self.ok('/api/v2/comparisons/prepare', {'config': preset(count=2),
                       'connection_id': connection, 'observation_cycles': 1, 'order_offset': 0})

    def create(self, config):
        return self.ok('/api/v2/sessions', {'scenario': config})

    def report(self, plan, sessions):
        return self.ok('/api/v2/comparisons/report', {'comparison_id': plan['comparison_id'],
                       'assignments': [{'condition_id': c['condition_id'], 'session_id': sessions.get(c['kind'])}
                                       for c in plan['conditions']]})

    def test_missing_conditions_keep_three_denominator_and_saved_plan_survives_restart(self):
        plan = self.plan()
        empty = self.report(plan, {})
        self.assertEqual((empty['expected_runs'], empty['recorded_runs'], empty['missing_runs']), (3, 0, 3))
        saved = self.create(plan['conditions'][0]['scenario'])
        self.server.app.store.command(saved['id'], {'command_id': uuid4().hex, 'type': 'start'})
        self.server.app.service.run_cycle(saved['id'])
        result = self.report(plan, {'rule_concession': saved['id']})
        self.assertEqual((result['expected_runs'], result['complete_observation_runs'], result['missing_runs']), (3, 1, 2))
        self.assertFalse(result['valid_three_strategy_comparison'])
        test_v2_http.HTTPContracts.stop_server(self)
        self.server = create_server(self.paths, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.token = self.server.app.token
        restored = self.report(plan, {'rule_concession': saved['id']})
        self.assertEqual(restored['condition_checks'], result['condition_checks'])
        self.assertEqual(restored['controls'], plan['controls'])

    def test_arbitrary_history_and_wrong_strategy_are_flagged_not_validated(self):
        plan = self.plan()
        for change, expected_reason in (
            (lambda c: c['agents'][0].update(B='999.00'), 'instance_or_run_controls_mismatch'),
            (lambda c: c['run'].update(order_offset=1), 'instance_or_run_controls_mismatch'),
            (lambda c: c['run'].update(cycle_limit=2), 'instance_or_run_controls_mismatch'),
            (lambda c: c['agents'][0]['policy'].update(beta='2'), 'strategy_or_connection_version_mismatch')):
            with self.subTest(reason=expected_reason):
                config = deepcopy(plan['conditions'][0]['scenario'])
                change(config)
                saved = self.create(normalize(config))
                result = self.report(plan, {'rule_concession': saved['id']})
                self.assertEqual(result['mismatched_runs'], 1)
                self.assertEqual(result['complete_observation_runs'], 0)
                self.assertIn(expected_reason, result['condition_checks'][0]['reasons'])
                self.assertFalse(result['valid_three_strategy_comparison'])
        rule = self.create(plan['conditions'][0]['scenario'])
        result = self.report(plan, {'hybrid': rule['id']})
        self.assertIn('strategy_or_connection_version_mismatch', result['condition_checks'][1]['reasons'])

    def test_three_actual_http_conditions_match_but_new_connection_version_does_not(self):
        def choose_pass(body):
            payload = json.loads(body['messages'][-1]['content'])
            if 'candidate_set' in payload:
                choice = next(c for c in payload['candidate_set']['candidates'] if c['action']['action'] == 'pass')
                answer = {'candidate_id': choice['candidate_id'], 'reason': 'HTTP fixture'}
            else:
                answer = {'action': 'pass', 'reason': 'HTTP fixture'}
            return 200, response(answer), 0
        with fake_gateway([choose_pass]) as (settings, requests, _):
            connection = self.ok('/api/v2/connections', settings)['connection_id']
            plan = self.plan(connection)
            self.assertEqual(requests, [])
            sessions = {}
            for condition in plan['conditions']:
                saved = self.create(condition['scenario'])
                sessions[condition['kind']] = saved['id']
                self.server.app.store.command(saved['id'], {'command_id': uuid4().hex, 'type': 'start'})
                self.server.app.service.run_cycle(saved['id'])
            result = self.report(plan, sessions)
            self.assertTrue(result['valid_three_strategy_comparison'])
            self.assertEqual((result['complete_observation_runs'], result['matched_runs'], result['missing_runs']), (3, 3, 0))
            self.assertEqual(len(requests), 4)
            edited = self.ok(f'/api/v2/connections/{connection}/save', {'settings': {'model': 'new-fixture'}})
            config = deepcopy(plan['conditions'][1]['scenario'])
            for agent in config['agents']:
                agent['policy']['connection_version'] = edited['connection_version']
            sessions['hybrid'] = self.create(config)['id']
            result = self.report(plan, sessions)
            self.assertFalse(result['valid_three_strategy_comparison'])
            self.assertIn('strategy_or_connection_version_mismatch', result['condition_checks'][1]['reasons'])
            original = self.create(plan['conditions'][1]['scenario'])
            self.ok(f"/api/v2/sessions/{original['id']}/connections", {'agent_id': 'A', 'connection_id': connection})
            result = self.report(plan, {**sessions, 'hybrid': original['id']})
            self.assertIn('connection_changed_during_run', result['condition_checks'][1]['reasons'])

    def test_invalid_mapping_and_agent_identity_cannot_bypass_saved_plan(self):
        plan = self.plan()
        saved = self.create(plan['conditions'][0]['scenario'])
        endpoint = '/api/v2/comparisons/report'
        cases = [
            {'session_ids': [saved['id']]},
            {'comparison_id': 'invented-plan', 'assignments': []},
            {'comparison_id': plan['comparison_id'], 'assignments': [{'condition_id': 'invented-condition', 'session_id': saved['id']}]},
            {'comparison_id': plan['comparison_id'], 'assignments': [
                {'condition_id': c['condition_id'], 'session_id': saved['id']} for c in plan['conditions'][:2]]},
        ]
        for body in cases:
            with self.subTest(body=body):
                self.assertEqual(self.request(endpoint, body)[0], 400)
        token = self.agent_token(saved['id'], 'A')
        self.assertEqual(self.request(endpoint, {'comparison_id': plan['comparison_id'], 'assignments': []}, token=token)[0], 403)


if __name__ == '__main__':
    unittest.main()
