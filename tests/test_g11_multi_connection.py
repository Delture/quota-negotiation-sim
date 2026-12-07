"""Independent HTTP routing and recovery across two firms and a third intake connection."""
from copy import deepcopy
import json
import threading
import unittest
from uuid import uuid4

from nego_v2.runtime_paths import RuntimePaths
from nego_v2.scenario import preset
from v2_app import create_server
import test_v2_http
from test_v2_intake_model import fake_gateway, response


class MultiConnectionContracts(unittest.TestCase):
    stop_server = test_v2_http.HTTPContracts.stop_server
    request = test_v2_http.HTTPContracts.request
    ok = test_v2_http.HTTPContracts.ok
    snapshot = test_v2_http.HTTPContracts.snapshot
    command = test_v2_http.HTTPContracts.command
    wait_for = test_v2_http.HTTPContracts.wait_for

    def setUp(self):
        RuntimePaths.create(runtime='data/g1.1-tests/multi-connection').activate()
        test_v2_http.HTTPContracts.setUp(self)

    def restart(self):
        self.stop_server()
        self.server = create_server(self.paths, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={'poll_interval': .01}, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.token = self.server.app.token

    def counts(self, *requests):
        return tuple(len(rows) for rows in requests)

    def events(self, sid):
        return self.ok(f'/api/v2/sessions/{sid}/events?limit=500')['events']

    def bindings(self, sid):
        # Read the authoritative store, without mutating or faking any UI action.
        with self.server.app.store.lock:
            return [tuple(row) for row in self.server.app.store.conn.execute(
                'SELECT agent_id,connection_id,version FROM g11_bindings WHERE session_id=? ORDER BY agent_id', (sid,))]

    def test_two_agent_routes_and_independent_intake_survive_versioned_recovery(self):
        intake_reply = {'summary': '独立访谈连接确认使用同一交付时段的合成配额示例',
                        'requirements': [], 'questions': ['请核对供给总量。']}
        with fake_gateway([(200, response({'action': 'pass', 'reason': '企业A独立网关'}), 0)]) as (a_settings, a_requests, _), \
             fake_gateway([(200, response({'action': 'pass', 'reason': '企业B独立网关'}), 0)]) as (b_settings, b_requests, _), \
             fake_gateway([(200, response(intake_reply), 0)]) as (i_settings, i_requests, _):
            connections = [self.ok('/api/v2/connections', {**settings, 'name': name, 'model': name+'-v1'})
                           for settings, name in ((a_settings, 'A-router'), (b_settings, 'B-router'), (i_settings, 'intake-router'))]
            a, b, intake_connection = connections
            config = preset('synthetic', 2)
            config['protocol_version'] = 'continuous_v2.1'
            config['run'].update(cycle_limit=3, interval_ms=0, retries=0, timeout_s=1, concurrency=2)
            for agent, connection in zip(config['agents'], (a, b)):
                agent['policy'] = {'kind': 'model', 'connection_id': connection['connection_id'], 'connection_version': 1}
            created = self.ok('/api/v2/sessions', {'scenario': config})
            sid = created['id']
            draft = self.ok('/api/v2/intakes', {'candidate': preset('synthetic', 2)})
            iid = draft['intake_id']
            self.assertEqual(self.counts(a_requests, b_requests, i_requests), (0, 0, 0))
            self.command(sid, 'step')
            paused = self.wait_for(sid, lambda row: row['status']=='paused' and row['state']['cycle']==1)
            intake_result = self.ok(f'/api/v2/intakes/{iid}/extract',
                {'text': '使用已选单时段合成场景；预算是模型账单上限。', 'connection_id': intake_connection['connection_id']})
            self.assertEqual(self.counts(a_requests, b_requests, i_requests), (1, 1, 1))
            for rows, aid, model in ((a_requests, 'A', 'A-router-v1'), (b_requests, 'B', 'B-router-v1')):
                self.assertEqual(rows[0]['body']['model'], model)
                context = json.loads(rows[0]['body']['messages'][-1]['content'])
                self.assertEqual(context['view']['private']['id'], aid)
            self.assertEqual(i_requests[0]['body']['model'], 'intake-router-v1')
            self.assertNotIn('view', json.loads(i_requests[0]['body']['messages'][-1]['content']))
            initial_events = deepcopy(self.events(sid))
            initial_calls = deepcopy(self.ok(f'/api/v2/sessions/{sid}/calls')['attempts'])
            frozen = deepcopy(paused['config'])
            original_bindings = self.bindings(sid)
            intake_binding = deepcopy(intake_result['connection_binding'])
            self.assertEqual({(row['agent_id'], row['connection_id'], row['connection_version']) for row in initial_calls},
                             {('A', a['connection_id'], 1), ('B', b['connection_id'], 1)})
            self.assertEqual(self.ok(f'/api/v2/intakes/{iid}/calls')['attempts'][0]['owner_kind'], 'intake')

            # A later saved model/pricing version must not silently rewrite a
            # paused session or the selected intake's frozen v1 binding.
            for connection in connections:
                cid = connection['connection_id']
                updated = self.ok(f'/api/v2/connections/{cid}/save', {'settings': {'model': connection['model'].replace('-v1', '-v2')}})
                self.assertEqual(updated['connection_version'], 2)
            self.assertEqual(self.counts(a_requests, b_requests, i_requests), (1, 1, 1))
            self.restart()
            self.assertEqual(self.bindings(sid), original_bindings)
            self.assertEqual(self.events(sid), initial_events)
            self.assertEqual(self.ok(f'/api/v2/sessions/{sid}/calls')['attempts'], initial_calls)
            self.assertEqual(self.snapshot(sid)['config'], frozen)
            self.assertEqual(self.ok(f'/api/v2/intakes/{iid}')['connection_binding'], intake_binding)
            for connection in connections:
                cid = connection['connection_id']
                self.assertEqual(self.ok(f'/api/v2/connections/{cid}?version=1')['status'], 'credentials_required')
                self.assertEqual(self.ok(f'/api/v2/connections/{cid}?version=2')['status'], 'credentials_required')
            def resume_rejected():
                snap = self.snapshot(sid)
                status, _, _ = self.request(f'/api/v2/sessions/{sid}/commands',
                    {'type': 'resume', 'command_id': uuid4().hex, 'expected_version': snap['committed_state_version']})
                self.assertEqual(status, 409)
            resume_rejected()
            self.ok(f"/api/v2/connections/{a['connection_id']}/credentials", {'connection_version': 1, 'settings': {}})
            resume_rejected()  # B is still missing; A alone cannot start either agent.
            self.assertEqual(self.counts(a_requests, b_requests, i_requests), (1, 1, 1))
            self.ok(f"/api/v2/connections/{b['connection_id']}/credentials", {'connection_version': 1, 'settings': {}})
            self.ok(f"/api/v2/connections/{intake_connection['connection_id']}/credentials", {'connection_version': 1, 'settings': {}})
            self.assertEqual(self.counts(a_requests, b_requests, i_requests), (1, 1, 1))
            self.assertEqual(self.bindings(sid), original_bindings)
            self.assertEqual(self.events(sid), initial_events)
            self.assertEqual(self.snapshot(sid)['config'], frozen)
            self.assertEqual(self.ok(f'/api/v2/sessions/{sid}/calls')['attempts'], initial_calls)

            self.command(sid, 'step')
            self.wait_for(sid, lambda row: row['status']=='paused' and row['state']['cycle']==2)
            self.assertEqual(self.counts(a_requests, b_requests, i_requests), (2, 2, 1))
            self.assertTrue(all(row['body']['model']=='A-router-v1' for row in a_requests))
            self.assertTrue(all(row['body']['model']=='B-router-v1' for row in b_requests))
            continued_intake = self.ok(f'/api/v2/intakes/{iid}/extract',
                {'text': '保持原需求版本对应的连接，补充核对供给。', 'connection_id': intake_connection['connection_id']})
            self.assertEqual(i_requests[-1]['body']['model'], 'intake-router-v1')
            self.assertEqual(continued_intake['connection_binding'], intake_binding)
            self.assertEqual(self.counts(a_requests, b_requests, i_requests), (2, 2, 2))

            # Explicitly choose latest v2 for A only. Binding records the change
            # while remaining idle; B and intake continue to use their own v1.
            self.ok(f"/api/v2/connections/{a['connection_id']}/credentials", {'connection_version': 2, 'settings': {}})
            before_bind = self.snapshot(sid)
            changed = self.ok(f'/api/v2/sessions/{sid}/connections', {'agent_id': 'A', 'connection_id': a['connection_id']})
            self.assertTrue(changed['mixed_configuration'])
            self.assertFalse(changed['auto_started'])
            self.assertEqual(changed['previous']['version'], 1)
            self.assertEqual(changed['connection_version'], 2)
            self.assertEqual(self.counts(a_requests, b_requests, i_requests), (2, 2, 2))
            self.assertEqual(self.snapshot(sid)['state'], before_bind['state'])
            self.assertEqual(self.snapshot(sid)['config'], frozen)
            self.assertEqual(self.bindings(sid), [('A', a['connection_id'], 2), ('B', b['connection_id'], 1)])
            self.assertEqual(self.events(sid)[:len(initial_events)], initial_events)
            self.command(sid, 'resume')
            self.wait_for(sid, lambda row: row['status']=='completed' and row['state']['cycle']==3)
            self.assertEqual(self.counts(a_requests, b_requests, i_requests), (3, 3, 2))
            self.assertEqual(a_requests[-1]['body']['model'], 'A-router-v2')
            self.assertEqual(b_requests[-1]['body']['model'], 'B-router-v1')
            for connection, owner_kind, owner_id, attempts in ((a,'negotiation','A',3),(b,'negotiation','B',3),(intake_connection,'intake',iid,2)):
                ledger=self.ok(f"/api/v2/connections/{connection['connection_id']}/calls")['attempts']
                self.assertEqual(len(ledger),attempts)
                self.assertEqual({(row['owner_kind'],row['owner_id']) for row in ledger},{(owner_kind,owner_id)})


if __name__ == '__main__':
    unittest.main()
