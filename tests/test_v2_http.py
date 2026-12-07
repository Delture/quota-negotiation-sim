"""Real authenticated loopback HTTP contracts, lifecycle, authorization and exports.

Run with tools/run_tests.py; that entry redirects temp/profile/cache into the workspace.
These tests never open a browser or connect to an existing model service.
"""
from copy import deepcopy
import csv
import io
import json
from pathlib import Path
import re
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from nego_v2.runtime_paths import RuntimePaths
from nego_v2.scenario import preset
from v2_app import create_server
from test_v2_intake_model import fake_gateway, response


DEFAULT_TOKEN = object()


class HTTPContracts(unittest.TestCase):
    def setUp(self):
        workspace = RuntimePaths.create().workspace
        self.folder = tempfile.TemporaryDirectory(prefix='v2-http-', dir=workspace / '.agent_tmp')
        self.addCleanup(self.folder.cleanup)
        self.paths = RuntimePaths.create(workspace, self.folder.name)
        self.server = create_server(self.paths, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={'poll_interval': 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.token = self.server.app.token
        self.client = build_opener(ProxyHandler({}))

    def stop_server(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        self.assertFalse(self.thread.is_alive())

    def request(self, path, body=None, *, token=DEFAULT_TOKEN, headers=None):
        request_headers = dict(headers or {})
        if token is DEFAULT_TOKEN:
            token = self.token
        if token is not None:
            request_headers['Authorization'] = 'Bearer ' + token
        data = None
        if body is not None:
            request_headers['Content-Type'] = 'application/json'
            data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        request = Request(self.base + path, data=data, headers=request_headers)
        try:
            response = self.client.open(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            raw = response.read()
            result = json.loads(raw) if response.headers.get_content_type() == 'application/json' else raw
            return response.status, result, response.headers

    def ok(self, path, body=None, **kwargs):
        status, result, _ = self.request(path, body, **kwargs)
        self.assertEqual(status, 200, (path, result))
        return result

    def snapshot(self, sid):
        return self.ok(f'/api/v2/sessions/{sid}')

    def create(self, count=5, **run):
        config = preset('cut_85', count)
        config['run'].update(interval_ms=8, **run)
        result = self.ok('/api/v2/sessions', {'scenario': config})
        self.assertEqual(result['state']['cycle'], 0)
        self.assertEqual(result['status'], 'created')
        self.assertEqual(len(result['config']['agents']), count)
        return result

    def wait_for(self, sid, predicate, timeout=10):
        until = time.monotonic() + timeout
        last = None
        while time.monotonic() < until:
            last = self.snapshot(sid)
            if predicate(last):
                return last
            if last['status'] == 'failed':
                self.fail(f'HTTP run failed: {last.get("reason")}')
            time.sleep(0.015)
        self.fail(f'HTTP run timed out: {last}')

    def command(self, sid, kind):
        for _ in range(12):
            snap = self.snapshot(sid)
            body = {'command_id': uuid4().hex, 'type': kind,
                    'expected_version': snap['committed_state_version']}
            status, result, _ = self.request(f'/api/v2/sessions/{sid}/commands', body)
            if status == 409 and result.get('code') == 'state_version_mismatch':
                continue
            self.assertEqual(status, 200, result)
            return result
        self.fail('Unable to issue a command at a stable version')

    def fixed_trade(self):
        config = preset('cut_85', 5)
        config['run'].update(interval_ms=1, cycle_limit=3)
        for agent in config['agents']:
            agent['policy'] = {'kind': 'scripted', 'actions': {}}
        by_id = {a['id']: a for a in config['agents']}
        by_id['D']['policy']['actions']['1'] = {
            'action': 'offer', 'to_id': 'C', 'direction': 'sell', 'qty': 2,
            'comp': '8.00', 'reason': 'CD-private-offer-reason'}
        by_id['C']['policy']['actions']['2'] = {'action': 'accept', 'offer_from': 'D'}
        sid = self.ok('/api/v2/sessions', {'scenario': config})['id']
        self.command(sid, 'start')
        snap = self.wait_for(sid, lambda s: s['status'] == 'completed')
        events = self.ok(f'/api/v2/sessions/{sid}/events?limit=500')['events']
        trade = next(e for e in events if e['type'] == 'trade')
        return sid, snap, events, trade

    def agent_token(self, sid, aid):
        return self.ok(f'/api/v2/sessions/{sid}/tokens', {'agent_id': aid})['token']

    def test_authentication_host_origin_cookie_and_static_contract(self):
        for token in (None, 'invalid-token'):
            status, result, _ = self.request('/api/v2/runtime', token=token)
            self.assertEqual((status, result['code']), (403, 'authentication_required'))
        for headers, code in (({'Host': 'evil.example'}, 'invalid_host'),
                              ({'Origin': 'https://evil.example'}, 'cross_origin_forbidden')):
            status, result, _ = self.request('/api/v2/runtime', headers=headers)
            self.assertEqual((status, result['code']), (403, code))
        status, html, headers = self.request('/?token=' + self.token, token=None)
        self.assertEqual(status, 200)
        self.assertIn(b'v2.js', html)
        cookie = headers['Set-Cookie']
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        cookie_header = cookie.split(';', 1)[0]
        runtime = self.ok('/api/v2/runtime', token=None, headers={'Cookie': cookie_header})
        self.assertEqual(runtime['protocol_version'], 'continuous_v2.1')
        status, denied, _ = self.request('/api/v2/scenarios/validate', {'scenario': preset()},
                                         token=None, headers={'Cookie': cookie_header})
        self.assertEqual((status, denied['code']), (403, 'origin_required_for_cookie_write'))
        self.ok('/api/v2/scenarios/validate', {'scenario': preset()}, token=None,
                headers={'Cookie': cookie_header, 'Origin': self.base})
        for name in ('v2.js', 'v2.css'):
            status, content, response_headers = self.request('/static/' + name, token=None,
                                                            headers={'Cookie': cookie_header})
            self.assertEqual(status, 200)
            self.assertGreater(len(content), 1000)
            self.assertEqual(response_headers['X-Content-Type-Options'], 'nosniff')

    def test_token_handshake_does_not_bypass_host_or_origin(self):
        for headers in ({'Host': 'evil.example'}, {'Origin': 'https://evil.example'}):
            status, _, response = self.request('/?token=' + self.token, token=None, headers=headers)
            self.assertEqual(status, 403, 'Token bootstrap must enforce the same local boundary')
            self.assertNotIn('Set-Cookie', response)

    def test_invalid_import_has_field_errors_and_no_partial_session(self):
        baseline = self.ok('/api/v2/sessions')['sessions']
        bad = preset('cut_85', 2)
        bad['agents'][1]['id'] = bad['agents'][0]['id']
        status, result, _ = self.request('/api/v2/scenarios/validate', {'scenario': bad})
        self.assertEqual((status, result['code']), (400, 'validation_failed'))
        self.assertTrue(any(e['path'] == 'agents[1].id' for e in result['errors']))
        self.assertEqual(self.ok('/api/v2/sessions')['sessions'], baseline)
        status, result, _ = self.request('/api/v2/sessions', {'scenario': bad})
        self.assertEqual(status, 400)
        self.assertEqual(self.ok('/api/v2/sessions')['sessions'], baseline)
        csv_text = 'id,name,d,m,a,b,h,B,initial_quota\nA,甲,20,14,12,5,5,100,10\nB,乙,20,6,6,2,0,60,10\n'
        valid = self.ok('/api/v2/scenarios/validate', {'csv': csv_text, 'base': preset('cut_85', 2)})
        self.assertEqual(valid['preview']['agent_count'], 2)
        self.assertEqual(valid['config']['agents'][0]['a'], '12.00')
        self.assertTrue(valid['import_id'])
        self.assertEqual(self.ok('/api/v2/sessions')['sessions'], baseline)

    def test_real_http_2_5_8_continuous_pause_step_resume_and_isolation(self):
        runs = [self.create(count, cycle_limit=None) for count in (2, 5, 8)]
        for run in runs:
            self.command(run['id'], 'start')
        for run in runs:
            sid = run['id']
            self.wait_for(sid, lambda s: s['state']['cycle'] >= 7)
            self.command(sid, 'pause')
            paused = self.wait_for(sid, lambda s: s['status'] == 'paused')
            cycle = paused['state']['cycle']
            self.command(sid, 'step')
            stepped = self.wait_for(sid, lambda s: s['status'] == 'paused' and s['state']['cycle'] > cycle)
            self.assertEqual(stepped['state']['cycle'], cycle + 1)
            self.command(sid, 'resume')
            self.wait_for(sid, lambda s: s['state']['cycle'] > cycle + 1)
        self.command(runs[0]['id'], 'stop')
        self.assertEqual(self.snapshot(runs[0]['id'])['status'], 'cancelled')
        for run in runs[1:]:
            before = self.snapshot(run['id'])['state']['cycle']
            self.wait_for(run['id'], lambda s: s['state']['cycle'] > before)
            self.command(run['id'], 'stop')

    def test_command_idempotency_and_payload_conflict(self):
        sid = self.create(2)['id']
        body = {'command_id': 'same-step', 'type': 'step', 'expected_version': 0}
        first = self.ok(f'/api/v2/sessions/{sid}/commands', body)
        self.wait_for(sid, lambda s: s['status'] == 'paused')
        second = self.ok(f'/api/v2/sessions/{sid}/commands', body)
        first.pop('request_id'); second.pop('request_id')
        self.assertEqual(first, second)
        status, result, _ = self.request(f'/api/v2/sessions/{sid}/commands', {**body, 'type': 'stop'})
        self.assertEqual(status, 409)
        self.assertEqual(self.snapshot(sid)['state']['cycle'], 1)

    def test_stale_ui_pause_refresh_retry_reuses_uncommitted_command_id(self):
        run = self.create(5, cycle_limit=None)
        sid = run['id']
        stale_version = run['committed_state_version']
        self.command(sid, 'start')
        self.wait_for(sid, lambda s: s['state']['cycle'] >= 3)
        body = {'command_id': 'pause-click-before-refresh', 'type': 'pause', 'expected_version': stale_version}
        status, conflict, _ = self.request(f'/api/v2/sessions/{sid}/commands', body)
        self.assertEqual((status, conflict['code']), (409, 'state_version_mismatch'))
        for attempt in range(10):
            current = self.snapshot(sid)
            status, result, _ = self.request(f'/api/v2/sessions/{sid}/commands',
                                             {**body, 'expected_version': current['committed_state_version']})
            if status == 200:
                break
            self.assertEqual((status, result['code']), (409, 'state_version_mismatch'))
        self.assertEqual(status, 200, result)
        paused = self.wait_for(sid, lambda s: s['status'] == 'paused')
        events = self.ok(f'/api/v2/sessions/{sid}/events?tail=500&limit=500')['events']
        accepted = [e for e in events if e.get('command_id') == body['command_id']]
        self.assertEqual(len(accepted), 1, 'Only the successfully accepted retry is an authoritative command')
        cycle = paused['state']['cycle']
        self.command(sid, 'step')
        stepped = self.wait_for(sid, lambda s: s['status'] == 'paused' and s['state']['cycle'] > cycle)
        self.assertEqual(stepped['state']['cycle'], cycle + 1)

    def test_trade_point_history_series_and_preview_are_exact_and_readonly(self):
        sid, snap, events, trade = self.fixed_trade()
        self.assertEqual(trade['payload']['before']['C']['utility'], '115.00')
        self.assertEqual(trade['payload']['after']['C']['utility'], '125.00')
        self.assertEqual(trade['payload']['before']['D']['bill'], '34.00')
        self.assertEqual(trade['payload']['after']['D']['bill'], '22.00')
        historical = self.ok(f'/api/v2/sessions/{sid}?at_seq={trade["seq"]}')
        self.assertEqual(historical['metrics']['agents']['C']['quota'], 19)
        self.assertEqual(historical['metrics']['agents']['D']['utility'], '79.00')
        self.assertEqual(historical['latest_cycle'], 3)
        points = self.ok(f'/api/v2/sessions/{sid}/series?agent_id=C&granularity=event&limit=100')['points']
        exact = next(p for p in points if p['event_seq'] == trade['seq'])
        self.assertEqual((exact['sample_kind'], exact['quota'], exact['bill'], exact['utility']),
                         ('event_after', 19, '46.00', '125.00'))
        cycle_points = self.ok(f'/api/v2/sessions/{sid}/series?agent_id=C&granularity=cycle&limit=100')['points']
        self.assertEqual([p['cycle'] for p in cycle_points], [0, 1, 2, 3])
        self.assertEqual([p['utility'] for p in cycle_points], ['115.00', '115.00', '125.00', '125.00'])
        before = self.snapshot(sid)
        self.ok(f'/api/v2/sessions/{sid}/preview', {'buyer_id': 'A', 'seller_id': 'E', 'qty': 1, 'comp': '0.50'})
        after = self.snapshot(sid)
        before.pop('request_id'); after.pop('request_id')
        self.assertEqual(before, after, 'Preview must not create events or ledger changes')
        chain = self.ok(f'/api/v2/sessions/{sid}/events?negotiation_id={trade["payload"]["negotiation_id"]}&limit=500')['events']
        self.assertTrue({'offer', 'accepted', 'trade'} <= {e['type'] for e in chain})

    def test_agent_token_filters_snapshot_events_series_preview_and_exports(self):
        sid, snap, events, trade = self.fixed_trade()
        a_token = self.agent_token(sid, 'A')
        c_token = self.agent_token(sid, 'C')
        a_snap = self.ok(f'/api/v2/sessions/{sid}', token=a_token)
        self.assertEqual(a_snap['metrics']['agents']['C']['utility'], None)
        self.assertEqual(set(next(a for a in a_snap['config']['agents'] if a['id'] == 'C')), {'id', 'name'})
        self.assertNotIn('sources', a_snap['config'])
        self.assertNotIn('welfare', a_snap['metrics']['summary'])
        self.assertEqual(a_snap['state']['accounts']['C'], {'quota': 19})
        status, result, _ = self.request(f'/api/v2/sessions/{sid}/series?agent_id=C', token=a_token)
        self.assertEqual((status, result['code']), (403, 'series_not_authorized'))
        status, _, _ = self.request(f'/api/v2/sessions/{sid}/events/{trade["seq"]}', token=a_token)
        self.assertEqual(status, 403)
        c_trade = self.ok(f'/api/v2/sessions/{sid}/events/{trade["seq"]}', token=c_token)
        self.assertEqual(set(c_trade['payload']['before']), {'C'})
        self.assertNotIn('compensation_interval', c_trade['payload'])
        preview = self.ok(f'/api/v2/sessions/{sid}/preview',
                          {'buyer_id': 'C', 'seller_id': 'D', 'qty': 1, 'comp': '1.00'}, token=c_token)
        self.assertEqual(set(preview['before']), {'C'})
        self.assertNotIn('compensation_interval', preview)
        status, _, _ = self.request(f'/api/v2/sessions/{sid}/preview',
                                     {'buyer_id': 'C', 'seller_id': 'D', 'qty': 1, 'comp': '1.00'}, token=a_token)
        self.assertEqual(status, 403)
        exported = self.ok(f'/api/v2/sessions/{sid}/export?format=json', token=a_token)
        self.assertEqual({p['agent_id'] for p in exported['series']}, {'A'})
        self.assertNotIn('CD-private-offer-reason', json.dumps(exported))
        self.assertEqual(exported['session']['metrics']['agents']['C']['bill'], None)
        trade_snapshot = next(s for s in exported['snapshots'] if s['event_seq'] == trade['seq'])
        self.assertEqual(trade_snapshot['state']['accounts']['C'], {'quota': 19})
        self.assertEqual(trade_snapshot['metrics']['agents']['C']['utility'], None)
        for endpoint, body in (('/api/v2/presets', None), ('/api/v2/intakes', None),
                               (f'/api/v2/sessions/{sid}/commands', {'command_id': 'unauthorized', 'type': 'resume'})):
            self.assertEqual(self.request(endpoint, body, token=a_token)[0], 403)
        other = self.create(2)['id']
        self.assertEqual(self.request(f'/api/v2/sessions/{other}', token=a_token)[0], 403)

    def test_agent_preview_does_not_reveal_counterparty_first_violation(self):
        config = preset('tight_budget_100', 5)
        by_id = {a['id']: a for a in config['agents']}
        by_id['B']['initial_quota'] = 24
        by_id['E']['initial_quota'] = 16
        sid = self.ok('/api/v2/sessions', {'scenario': config})['id']
        terms = {'buyer_id': 'B', 'seller_id': 'A', 'qty': 1, 'comp': '0.00'}
        full = self.ok(f'/api/v2/sessions/{sid}/preview', terms)
        self.assertEqual(full['code'], 'budget_exceeded')
        self.assertEqual(full['after']['B']['bill'], '50.00')
        self.assertTrue(any(v['code'] == 'utility_decrease' and v['agent_id'] == 'A' for v in full['violations']))
        token = self.agent_token(sid, 'A')
        private = self.ok(f'/api/v2/sessions/{sid}/preview', terms, token=token)
        self.assertEqual(private['code'], 'utility_decrease')
        self.assertTrue(all(v.get('agent_id') == 'A' for v in private['violations']))
        self.assertNotIn('B 预测模型账单超过预算', private['message'])
        self.assertNotIn('预算', private['message'])
        self.assertEqual(set(private['after']), {'A'})

    def test_filtered_event_cursor_advances_through_hidden_events(self):
        sid, snap, events, _ = self.fixed_trade()
        token = self.agent_token(sid, 'A')
        after, visible, empty_pages = 0, [], 0
        for _ in range(snap['last_seq'] + 2):
            page = self.ok(f'/api/v2/sessions/{sid}/events?after_seq={after}&limit=1', token=token)
            self.assertGreater(page['next_cursor'], after)
            if not page['events']:
                empty_pages += 1
            visible.extend(page['events'])
            after = page['next_cursor']
            if not page['has_more']:
                break
        self.assertEqual(after, snap['last_seq'])
        self.assertGreater(empty_pages, 0)
        self.assertEqual(len({e['seq'] for e in visible}), len(visible))
        self.assertFalse(any(e['type'] == 'trade' for e in visible))

    def test_late_negotiation_chain_uses_index_and_pages_after_two_hundred_events(self):
        config = preset('cut_85', 5)
        config['run'].update(interval_ms=0, cycle_limit=14)
        for agent in config['agents']:
            agent['policy'] = {'kind': 'scripted', 'actions': {}}
        by_id = {a['id']: a for a in config['agents']}
        by_id['D']['policy']['actions']['12'] = {'action': 'offer', 'to_id': 'C', 'direction': 'sell', 'qty': 2, 'comp': '8.00'}
        by_id['C']['policy']['actions']['13'] = {'action': 'accept', 'offer_from': 'D'}
        sid = self.ok('/api/v2/sessions', {'scenario': config})['id']
        self.command(sid, 'start')
        snap = self.wait_for(sid, lambda s: s['status'] == 'completed')
        relations = self.ok(f'/api/v2/sessions/{sid}/relations?agent_id=C&limit=50')
        offer = next(e for e in relations['events'] if e['type'] == 'offer')
        self.assertGreater(offer['seq'], 200)
        # Add a long unrelated prefix through actual cycles if protocol event
        # count changes; the chain query still must skip all unrelated rows.
        chain_id = offer['payload']['negotiation_id']
        first = self.ok(f'/api/v2/sessions/{sid}/events?negotiation_id={chain_id}&limit=2')
        self.assertEqual(len(first['events']), 2)
        self.assertEqual(first['events'][0]['seq'], offer['seq'])
        self.assertTrue(first['has_more'])
        second = self.ok(f'/api/v2/sessions/{sid}/events?negotiation_id={chain_id}&limit=2&after_seq={first["next_cursor"]}')
        self.assertTrue(second['events'])
        all_events = first['events'] + second['events']
        self.assertEqual({e['type'] for e in all_events}, {'offer', 'action', 'accepted', 'trade'})
        self.assertFalse(second['has_more'])
        self.assertEqual(len({e['seq'] for e in all_events}), len(all_events))
        hidden = self.ok(f'/api/v2/sessions/{sid}/events?negotiation_id={chain_id}&limit=2', token=self.agent_token(sid, 'A'))
        self.assertEqual(hidden['events'], [])
        self.assertGreaterEqual(hidden['next_cursor'], offer['seq'])

    def test_100_agent_history_is_bounded_and_any_agent_has_three_metrics(self):
        config = preset('synthetic', 100)
        config['run'].update(cycle_limit=8, interval_ms=0, concurrency=8)
        sid = self.ok('/api/v2/sessions', {'scenario': config})['id']
        self.command(sid, 'start')
        snap = self.wait_for(sid, lambda s: s['status'] == 'completed', timeout=30)
        self.assertEqual(len(snap['metrics']['agents']), 100)
        self.assertGreater(snap['last_seq'], 2000)
        for aid in ('F001', 'F050', 'F100'):
            page = self.ok(f'/api/v2/sessions/{sid}/series?agent_id={aid}&tail=5&limit=5')
            self.assertLessEqual(len(page['points']), 5)
            self.assertEqual(page['points'][-1]['cycle'], 8)
            for point in page['points']:
                self.assertTrue(all(key in point for key in ('quota', 'bill', 'utility', 'baseline_id', 'resource_unit', 'money_unit', 'utility_unit')))
        first = self.ok(f'/api/v2/sessions/{sid}/events?limit=7')
        second = self.ok(f'/api/v2/sessions/{sid}/events?after_seq={first["next_cursor"]}&limit=7')
        self.assertEqual(len(first['events']), 7)
        self.assertEqual(len(second['events']), 7)
        self.assertLess(first['events'][-1]['seq'], second['events'][0]['seq'])
        tail = self.ok(f'/api/v2/sessions/{sid}/events?tail=25&limit=25')
        self.assertEqual(len(tail['events']), 25)
        self.assertEqual(tail['events'][-1]['seq'], snap['last_seq'])
        for aid in ('F001', 'F100'):
            relations = self.ok(f'/api/v2/sessions/{sid}/relations?agent_id={aid}&limit=5')
            self.assertLessEqual(len(relations['events']), 5)
            for event in relations['events']:
                payload = event['payload']
                self.assertIn(aid, [payload.get(k) for k in ('from_id', 'to_id', 'buyer_id', 'seller_id')])
            for offer in relations['pending']:
                actual = self.ok(f'/api/v2/sessions/{sid}/events/{offer["event_seq"]}')
                self.assertEqual(actual['offer_id'], offer['offer_id'])

    def test_fake_gateway_connection_actual_run_costs_and_secret_exclusion(self):
        with fake_gateway([(200, response({'action': 'pass', 'reason': '假网关保持账本'}), 0)]) as (gateway_config, requests, _):
            secret = 'http-contract-secret-do-not-export'
            connection = self.ok('/api/v2/connections', {**gateway_config, 'api_key': secret, 'max_calls': 6})
            config = preset('synthetic', 2)
            config['run'].update(cycle_limit=2, interval_ms=0)
            for agent in config['agents']:
                agent['policy'] = {'kind': 'model', 'connection_id': connection['connection_id']}
            sid = self.ok('/api/v2/sessions', {'scenario': config})['id']
            initial = self.snapshot(sid)
            self.command(sid, 'start')
            snap = self.wait_for(sid, lambda s: s['status'] == 'completed')
            calls = self.ok(f'/api/v2/sessions/{sid}/calls?limit=200')
            exported = self.ok(f'/api/v2/sessions/{sid}/export?format=json')
        self.assertEqual(len(requests), 4)
        self.assertEqual(len(calls['attempts']), 4)
        self.assertEqual({a['agent_id'] for a in calls['attempts']}, {'A', 'B'})
        self.assertEqual(calls['summary']['unknown_attempts'], 4)
        self.assertTrue(all(a['amount'] is None for a in calls['attempts']))
        for aid in ('A', 'B'):
            for field in ('quota', 'bill', 'utility', 'comp_paid', 'comp_received'):
                self.assertEqual(initial['metrics']['agents'][aid][field], snap['metrics']['agents'][aid][field])
        self.assertNotIn(secret, json.dumps(exported, ensure_ascii=False))
        token = self.agent_token(sid, 'A')
        private_calls = self.ok(f'/api/v2/sessions/{sid}/calls', token=token)
        self.assertEqual(len(private_calls['attempts']), 2)
        self.assertEqual({a['agent_id'] for a in private_calls['attempts']}, {'A'})

    def test_fake_gateway_intake_extraction_keeps_separate_attempt_owner(self):
        payload = {'summary': '假网关提取后的需求摘要', 'requirements': [],
                   'questions': ['请确认供给总量是否准确？']}
        with fake_gateway([(200, response(payload), 0)]) as (settings, requests, _):
            connection = self.ok('/api/v2/connections', settings)
            draft = self.ok('/api/v2/intakes', {'candidate': preset('synthetic', 2)})
            iid = draft['intake_id']
            result = self.ok(f'/api/v2/intakes/{iid}/extract',
                             {'text': '采用同一交付时段的合成配额示例，预算为模型总账单上限。', 'connection_id': connection['connection_id']})
            calls = self.ok(f'/api/v2/intakes/{iid}/calls')
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(calls['attempts']), 1)
        self.assertEqual((calls['attempts'][0]['owner_kind'], calls['attempts'][0]['intake_id']), ('intake', iid))
        self.assertIsNone(calls['attempts'][0]['agent_id'])
        self.assertIsNone(result['confirmation'])
        self.assertTrue(result['messages'])

    def test_owner_cost_summary_covers_all_attempts_before_pagination_and_authorization(self):
        sid = self.create(2)['id']
        # A's records are deliberately beyond the first 200 global records.
        # The endpoint must filter before paginating, and aggregate the complete
        # selected owner rather than whichever page happens to be visible.
        for index in range(205):
            self.server.app.store.record_call(sid, {
                'call_attempt_id': f'b-{index}', 'owner_kind': 'negotiation', 'owner_id': 'B', 'agent_id': 'B',
                'started_at': '2026-12-04T00:00:00Z', 'ended_at': '2026-12-04T00:00:01Z', 'result': 'success',
                'cost_status': 'confirmed', 'amount': '0.10', 'currency': 'USD', 'cost_source': 'test-ledger'})
        for index in range(207):
            self.server.app.store.record_call(sid, {
                'call_attempt_id': f'a-{index}', 'owner_kind': 'negotiation', 'owner_id': 'A', 'agent_id': 'A',
                'started_at': '2026-12-04T00:00:00Z', 'ended_at': '2026-12-04T00:00:01Z', 'result': 'success',
                'cost_status': 'estimated' if index < 206 else 'unknown',
                'amount': '0.03' if index < 206 else None, 'currency': 'USD', 'cost_source': 'test-price',
                'cost_reason': None if index < 206 else 'missing_usage'})
        first = self.ok(f'/api/v2/sessions/{sid}/calls?owner_id=A&limit=200')
        self.assertEqual(len(first['attempts']), 200)
        self.assertEqual({a['owner_id'] for a in first['attempts']}, {'A'})
        self.assertTrue(first['has_more'])
        self.assertEqual(first['summary']['attempts'], 207)
        self.assertEqual(first['summary']['unknown_attempts'], 1)
        self.assertEqual(first['summary']['currencies']['USD'], {'confirmed': '0', 'estimated': '6.18'})
        second = self.ok(f'/api/v2/sessions/{sid}/calls?owner_id=A&limit=200&after_cursor={first["next_cursor"]}')
        self.assertEqual(len(second['attempts']), 7)
        self.assertFalse(second['has_more'])
        self.assertEqual(first['summary'], second['summary'])
        token = self.agent_token(sid, 'A')
        restricted = self.ok(f'/api/v2/sessions/{sid}/calls?owner_id=B', token=token)
        self.assertEqual(restricted['attempts'], [])
        self.assertEqual(restricted['summary']['attempts'], 0)
        export = self.ok(f'/api/v2/sessions/{sid}/export?format=json')
        self.assertEqual(export['cost_summaries_by_owner']['negotiation:A'], first['summary'])
        private_export = self.ok(f'/api/v2/sessions/{sid}/export?format=json', token=token)
        self.assertNotIn('negotiation:B', private_export['cost_summaries_by_owner'])

    def test_intake_save_confirm_generate_stale_confirmation_and_run(self):
        candidate = preset('cut_85', 2)
        candidate['run'].update(cycle_limit=7, interval_ms=1)
        draft = self.ok('/api/v2/intakes', {'candidate': candidate})
        iid = draft['intake_id']
        self.assertIn(iid, [d['intake_id'] for d in self.ok('/api/v2/intakes')['drafts']])
        draft = self.ok(f'/api/v2/intakes/{iid}/extract', {'text': '同一时段分配配额，明确采用当前合成参数作为演练假设。'})
        self.assertTrue(draft['messages'])
        self.assertTrue(1 <= len(draft['questions']) <= 3)
        status, result, _ = self.request(f'/api/v2/intakes/{iid}/generate',
                                         {'revision': draft['revision'], 'content_hash': draft['content_hash'], 'request_id': 'before-confirm'})
        self.assertEqual((status, result['code']), (400, 'confirmation_required'))
        draft = self.ok(f'/api/v2/intakes/{iid}/revise', {'patch': {'summary': '单时段配额演练，采用已标注的示例假设'}})
        draft = self.ok(f'/api/v2/intakes/{iid}/confirm', {'revision': draft['revision'], 'content_hash': draft['content_hash']})
        confirmed = deepcopy(draft)
        body = {'revision': draft['revision'], 'content_hash': draft['content_hash'], 'request_id': 'generate-fixed'}
        result = self.ok(f'/api/v2/intakes/{iid}/generate', body)
        again = self.ok(f'/api/v2/intakes/{iid}/generate', body)
        self.assertEqual(result['config'], again['config'])
        self.assertEqual(result['config']['agents'], candidate['agents'])
        self.assertTrue(any(s['kind'] == 'confirmed_intake' for s in result['config']['sources']))
        sid = self.ok('/api/v2/sessions', {'scenario': result['config']})['id']
        self.command(sid, 'start')
        completed = self.wait_for(sid, lambda s: s['status'] == 'completed')
        self.assertEqual(completed['state']['cycle'], 7)
        revised = self.ok(f'/api/v2/intakes/{iid}/revise', {'patch': {'summary': '客户更正了说明，需要再次确认'}})
        self.assertIsNone(revised['confirmation'])
        status, result, _ = self.request(f'/api/v2/intakes/{iid}/confirm',
                                         {'revision': confirmed['revision'], 'content_hash': confirmed['content_hash']})
        self.assertEqual((status, result['code']), (400, 'stale_confirmation'))
        self.assertEqual(self.snapshot(sid)['config']['sources'], completed['config']['sources'])
        calls = self.ok(f'/api/v2/intakes/{iid}/calls')
        self.assertEqual((calls['summary']['attempts'], calls['summary']['coverage']), (0, 'no_calls'))

    def test_offline_exports_embed_same_ui_exact_metrics_and_escape_payload(self):
        config = preset('cut_85', 2)
        marker = '</script><script>window.__XSS_TEST__=true</script>'
        config['agents'][0]['name'] = marker
        config['run'].update(cycle_limit=3, interval_ms=1)
        sid = self.ok('/api/v2/sessions', {'scenario': config})['id']
        self.command(sid, 'start')
        self.wait_for(sid, lambda s: s['status'] == 'completed')
        exported = self.ok(f'/api/v2/sessions/{sid}/export?format=json')
        for sample in exported['snapshots']:
            historical = self.ok(f'/api/v2/sessions/{sid}?at_seq={sample["event_seq"]}')
            self.assertEqual(sample['state'], historical['state'])
            self.assertEqual(sample['metrics'], historical['metrics'])
        status, html_raw, headers = self.request(f'/api/v2/sessions/{sid}/export?format=html')
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), 'text/html')
        html = html_raw.decode('utf-8')
        self.assertNotIn(marker, html)
        self.assertNotIn('src="/static/v2.js"', html)
        self.assertNotIn('href="/static/v2.css"', html)
        self.assertIn('window.NegoWorkbench=', html)
        embedded = json.loads(re.search(r'window\.__NEGO_REPLAY__=(.*?);</script>', html, re.S).group(1))
        self.assertEqual(embedded, exported)
        self.assertEqual(embedded['session']['config']['agents'][0]['name'], marker)
        self.assertNotIn(self.token, html)
        status, raw_csv, _ = self.request(f'/api/v2/sessions/{sid}/export?format=csv')
        self.assertEqual(status, 200)
        csv_rows = list(csv.DictReader(io.StringIO(raw_csv.decode('utf-8-sig'))))
        self.assertEqual(len(csv_rows), len(exported['series']))
        self.assertEqual(csv_rows[0]['bill'], exported['series'][0]['bill'])
        for field in ('resource_unit', 'money_unit', 'utility_unit', 'baseline_id', 'metrics_version'):
            self.assertTrue(csv_rows[0][field])
        exports = Path(self.folder.name) / 'exports'
        self.assertTrue((exports / f'{sid}-observer.html').is_file())


if __name__ == '__main__':
    unittest.main()
