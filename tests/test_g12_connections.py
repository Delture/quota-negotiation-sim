"""Real API-key loopback contracts for explicit credentials and idempotent tests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import tempfile
import threading
import unittest
from uuid import uuid4

from nego_v2.connections import ConnectionRegistry
from nego_v2.model_gateway import GatewayError
from nego_v2.runtime_paths import RuntimePaths
from nego_v2.storage_v2 import Store, dumps, now
from test_v2_intake_model import fake_gateway, response


@contextmanager
def raw_gateway(status, payload):
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            requests.append(self.path)
            self.send_response(status)
            self.send_header('Content-Length',str(len(payload)))
            self.send_header('Location','/must-not-follow')
            self.end_headers()
            self.wfile.write(payload)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True
    thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.01},daemon=True)
    thread.start()
    try:
        yield {'base_url':f'http://127.0.0.1:{server.server_port}/v1','model':'fixture-raw','max_calls':10},requests
    finally:
        server.shutdown();thread.join(2);server.server_close()


class ExplicitConnectionContracts(unittest.TestCase):
    def setUp(self):
        self.paths = RuntimePaths.create(runtime='data/g1.2-tests/connections').activate()
        self.folder = tempfile.TemporaryDirectory(dir=self.paths.directory(self.paths.runtime), prefix='case-')
        self.path = Path(self.folder.name) / 'connections.db'
        self.store = Store(self.path, self.paths)
        self.registry = ConnectionRegistry(self.store)

    def tearDown(self):
        self.store.close()
        self.folder.cleanup()

    def reopen(self):
        self.store.close()
        self.store = Store(self.path, self.paths)
        self.registry = ConnectionRegistry(self.store)

    def save_real(self, settings, **patch):
        return self.registry.save({**settings, 'fake_gateway': False, 'auth_mode': 'api_key', **patch})

    def actions(self, key=None, **patch):
        return {'api_key': {'action': 'keep'} if key is None else {'action': 'update', 'value': key},
                'extra_headers': {'action': 'keep'}, 'live_enabled': True, **patch}

    def call_test(self, saved, actions=None, **kwargs):
        options = {'operation_id': uuid4().hex, 'config_hash': saved['config_hash'],
                   'credential_actions': actions or self.actions(), **kwargs}
        return self.registry.apply_and_test(saved['connection_id'], saved['connection_version'], **options)

    def test_current_key_and_activation_apply_exactly_once_and_never_persist(self):
        key, header = 'fixture-g12-memory-key', 'fixture-g12-memory-header'
        with fake_gateway([(200, response(), 0)]) as (settings, requests, _):
            saved = self.save_real(settings)
            self.assertFalse(saved['api_key_present'])
            operation = uuid4().hex
            result = self.call_test(saved, self.actions(key, extra_headers={'action': 'update', 'value': {'X-Private': header}}), operation_id=operation)
            duplicate = self.call_test(saved, self.actions('replacement-must-not-apply'), operation_id=operation)
            self.assertTrue(result['passed'])
            self.assertEqual(result['attempt_ids'], duplicate['attempt_ids'])
            self.assertEqual(result['credential_epoch'], duplicate['credential_epoch'])
            self.assertEqual((len(requests), result['remote_request_count']), (1, 1))
            self.assertEqual(requests[0]['headers']['Authorization'], 'Bearer ' + key)
            self.assertEqual(requests[0]['headers']['X-Private'], header)
            self.assertLessEqual(requests[0]['body']['max_tokens'],256)
            self.assertEqual(self.registry.calls(saved['connection_id'])[0]['max_retries'], 0)
            self.assertEqual(self.registry.get(saved['connection_id'])['credential_epoch'], result['credential_epoch'])
            logical = '\n'.join(self.store.conn.iterdump())
            for secret in (key, header, 'replacement-must-not-apply'):
                self.assertNotIn(secret, logical)
                self.assertNotIn(secret, json.dumps(result))
            self.reopen()
            repeated = self.call_test(saved, self.actions(key), operation_id=operation)
            self.assertEqual(repeated['attempt_ids'], result['attempt_ids'])
            self.assertEqual(len(requests), 1)
            self.assertFalse(repeated['connection']['api_key_present'])
            self.assertFalse(repeated['connection']['live_enabled'])

    def test_preflight_missing_key_activation_and_dirty_config_make_zero_requests(self):
        with fake_gateway([(200, response(), 0)]) as (settings, requests, _):
            saved = self.save_real(settings)
            for actions, patch, code in (
                (self.actions(), {}, 'api_key_required'),
                (self.actions('fixture-key', live_enabled=False), {}, 'live_disabled'),
                (self.actions('fixture-key'), {'config_hash': '0' * 64}, 'configuration_changed'),
                (self.actions('fixture-key'), {'public_settings': {'model': 'unsaved-model'}}, 'unsaved_public_config'),
                (self.actions('fixture-key'), {'public_settings': {'max_calls': 0}}, 'invalid_limits'),
                (self.actions('fixture-key'), {'public_settings': {'max_cost': '-0.01'}}, 'invalid_limits'),
                (self.actions('fixture-key'), {'public_settings': {'max_cost': 'NaN'}}, 'invalid_limits'),
                (self.actions('fixture-key'), {'public_settings': {'max_cost': 'Infinity'}}, 'invalid_limits'),
                (self.actions('fixture-key'), {'public_settings': {'max_cost': 'bad'}}, 'invalid_limits')):
                with self.subTest(code=code):
                    result = self.call_test(saved, actions, **patch)
                    self.assertEqual(result['code'], code)
                    self.assertEqual(result['failure_stage'], 'preflight')
                    self.assertEqual(result['remote_request_count'], 0)
                    self.assertFalse(result['http_sent'])
            self.assertEqual(requests, [])
            self.assertEqual(self.registry.calls(saved['connection_id']), [])

    def test_key_and_headers_actions_are_independent_and_clear_is_explicit(self):
        with fake_gateway([(200, response(), 0)]) as (settings, requests, _):
            saved = self.save_real(settings)
            cid = saved['connection_id']
            first = self.registry.credentials_actions(cid, self.actions('fixture-key', extra_headers={'action': 'update', 'value': {'X-Token': 'fixture-header'}}), 1)
            keep = self.registry.credentials_actions(cid, self.actions(), 1)
            self.assertEqual(first['credential_epoch'], keep['credential_epoch'])
            self.registry.credentials_actions(cid, self.actions(extra_headers={'action': 'clear'}), 1)
            self.assertTrue(self.call_test(saved)['passed'])
            self.assertEqual(requests[0]['headers']['Authorization'], 'Bearer fixture-key')
            self.assertNotIn('X-Token', requests[0]['headers'])
            cleared = self.registry.credentials_actions(cid, self.actions(api_key={'action': 'clear'}), 1)
            self.assertFalse(cleared['api_key_present'])
            self.assertEqual(self.call_test(saved)['code'], 'api_key_required')
            with self.assertRaises(GatewayError):
                self.registry.credentials_actions(cid, self.actions(''), 1)
            self.assertEqual(len(requests), 1)

    def test_new_config_explicit_same_target_inheritance_and_old_version_isolation(self):
        with fake_gateway([(200, response(), 0)]) as (settings, requests, _):
            saved = self.save_real(settings, api_key='fixture-v1-key', live_enabled=True)
            cid = saved['connection_id']
            plain = self.registry.save({'name': 'new empty version'}, id=cid)
            self.assertFalse(plain['api_key_present'])
            copied = self.registry.save({'name': 'explicit copied credentials'}, id=cid, inherit_credentials=True, source_version=1)
            self.assertTrue(copied['api_key_present'])
            self.assertNotEqual(copied['credential_epoch'], saved['credential_epoch'])
            for changed in ({'base_url': settings['base_url'] + '/other'}, {'model': 'other'}, {'auth_mode': 'local_none'}):
                with self.subTest(changed=changed), self.assertRaises(GatewayError):
                    self.registry.save(changed, id=cid, inherit_credentials=True, source_version=1)
            self.assertEqual(self.registry.get(cid)['connection_version'], 3)
            self.assertTrue(self.call_test(saved)['passed'])
            self.assertEqual(self.registry.calls(cid)[0]['connection_version'], 1)
            copy = self.registry.copy(cid)
            self.assertFalse(copy['api_key_present'])
            self.assertFalse(copy['live_enabled'])

    def test_inflight_duplicate_and_credential_rotation_keep_original_epoch(self):
        with fake_gateway([(200, response(), .15)]) as (settings, requests, arrived):
            saved = self.save_real(settings)
            op = uuid4().hex
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.call_test, saved, self.actions('fixture-old'), operation_id=op)
                self.assertTrue(arrived.wait(2))
                pending = self.call_test(saved, self.actions('fixture-never'), operation_id=op)
                self.assertEqual(pending['status'], 'in_progress')
                concurrent = self.call_test(saved, self.actions('fixture-never-either'))
                self.assertEqual(concurrent['code'], 'test_in_progress')
                self.assertEqual(concurrent['remote_request_count'], 0)
                rotated = self.registry.credentials_actions(saved['connection_id'], self.actions('fixture-new'), 1)
                final = future.result(timeout=2)
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0]['headers']['Authorization'], 'Bearer fixture-old')
            self.assertNotEqual(final['credential_epoch'], rotated['credential_epoch'])
            self.assertEqual(self.registry.get(saved['connection_id'])['status'], 'configuration_checked')
            self.assertEqual(self.registry.calls(saved['connection_id'])[0]['credential_epoch'], final['credential_epoch'])

    def test_interrupted_durable_operation_remains_unknown_after_restart(self):
        with fake_gateway([(200, response(), 0)]) as (settings, requests, _):
            saved = self.save_real(settings)
            op = uuid4().hex
            pending = {'status':'in_progress', 'operation_id':op, 'passed':False,
                       'attempt_ids':[], 'credential_epoch':uuid4().hex,
                       'connection_id':saved['connection_id'], 'connection_version':1}
            with self.store.transaction() as c:
                c.execute('INSERT INTO g12_connection_test_operations VALUES(?,?,?,?,?,?)',
                          (saved['connection_id'],op,1,saved['config_hash'],dumps(pending),now()))
            self.reopen()
            repeated = self.call_test(saved, self.actions('fixture-new-after-crash'), operation_id=op)
            self.assertEqual(repeated['status'], 'unknown')
            self.assertEqual(repeated['code'], 'test_interrupted')
            self.assertIsNone(repeated['http_sent'])
            self.assertFalse(repeated['connection']['api_key_present'])
            self.assertEqual(requests, [])

    def test_timeout_has_one_attempt_and_same_operation_never_retries(self):
        with fake_gateway([(200,response(),.15)]) as (settings, requests, _):
            saved = self.save_real(settings, timeout_s=.02, retries=5)
            op = uuid4().hex
            result = self.call_test(saved, self.actions('fixture-timeout'), operation_id=op)
            self.assertEqual(result['code'],'request_timeout')
            self.assertEqual(result['failure_stage'],'transport')
            self.assertIsNone(result['http_sent'])
            self.assertEqual(result['remote_request_count'],1)
            self.assertEqual(self.call_test(saved, operation_id=op)['attempt_ids'],result['attempt_ids'])
            self.assertEqual(len(requests),1)

    def test_one_call_limit_is_shared_after_rotation_new_version_and_restart(self):
        with fake_gateway([(200,response(),0)]) as (settings,requests,_):
            saved=self.save_real(settings,max_calls=1)
            self.assertTrue(self.call_test(saved,self.actions('fixture-limit'))['passed'])
            updated=self.registry.save({'name':'new version'},id=saved['connection_id'],inherit_credentials=True,source_version=1)
            self.reopen()
            blocked=self.call_test(updated,self.actions('fixture-rotated'))
            self.assertEqual(blocked['code'],'connection_call_limit')
            self.assertEqual(blocked['remote_request_count'],0)
            self.assertEqual(len(requests),1)

    def test_server_echo_of_key_is_scrubbed_from_records_and_results(self):
        secret='fixture-g12-echo-secret'
        with fake_gateway([(200,response({'action':'pass','reason':secret}),0)]) as (settings,requests,_):
            saved=self.save_real(settings)
            result=self.call_test(saved,self.actions(secret))
            self.assertTrue(result['passed'])
            self.assertNotIn(secret,json.dumps(result))
            self.assertNotIn(secret,'\n'.join(self.store.conn.iterdump()))
            self.assertNotIn(secret,json.dumps(self.registry.calls(saved['connection_id'])))

    def test_credential_in_public_field_or_operation_identity_is_not_persisted(self):
        secret=uuid4().hex
        with fake_gateway([(200,response(),0)]) as (settings,requests,_):
            saved=self.save_real(settings)
            with self.assertRaises(GatewayError) as caught:
                self.call_test(saved,self.actions(secret),operation_id=secret)
            self.assertEqual(caught.exception.code,'credential_in_operation_id')
            self.registry.credentials_actions(saved['connection_id'],self.actions(secret),1)
            with self.assertRaises(GatewayError):
                self.registry.save({'name':secret},id=saved['connection_id'])
            self.assertEqual(requests,[])
            self.assertNotIn(secret,'\n'.join(self.store.conn.iterdump()))

    def test_amount_threshold_requires_known_currency_and_remains_shared(self):
        pricing={'input_per_million':'1','output_per_million':'1','currency':'CNY','version':'fixture'}
        with fake_gateway([(200,response(cost={'amount':'0.01','currency':'CNY','source':'fixture'}),0)]) as (settings,requests,_):
            no_basis=self.save_real(settings,max_cost='0.01')
            self.assertEqual(self.call_test(no_basis,self.actions('fixture-cost-key'))['code'],'connection_cost_unknown')
            saved=self.save_real(settings,max_cost='0.01',pricing=pricing)
            self.assertTrue(self.call_test(saved,self.actions('fixture-cost-key'))['passed'])
            self.registry.credentials_actions(saved['connection_id'],self.actions('fixture-cost-rotated'),1)
            blocked=self.call_test(saved)
            self.assertEqual(blocked['code'],'connection_cost_limit')
            self.assertEqual(blocked['remote_request_count'],0)
            self.assertFalse(blocked['connection']['ready'])
            self.assertEqual(blocked['connection']['status'],'cost_exhausted')
            self.assertEqual(len(requests),1)

    def test_amount_gate_blocks_other_owner_while_charge_is_inflight(self):
        with fake_gateway([(200,response(cost={'amount':'0.01','currency':'CNY','source':'fixture'}),.15)]) as (settings,requests,arrived):
            saved=self.save_real(settings,max_cost='0.01',pricing={'currency':'CNY'},strict_unknown=False,
                                 api_key='fixture-inflight-cost',live_enabled=True,concurrency=2)
            gateway=self.registry.gateway(saved['connection_id'])
            with ThreadPoolExecutor(1) as pool:
                future=pool.submit(gateway.request,[{'role':'user','content':'minimal'}],owner_kind='intake',owner_id='first',retries=0)
                self.assertTrue(arrived.wait(2))
                with self.assertRaises(GatewayError) as caught:
                    gateway.request([{'role':'user','content':'minimal'}],owner_kind='connection_test',owner_id='second',retries=0)
                self.assertEqual(caught.exception.code,'connection_cost_unknown')
                future.result(timeout=2)
            self.assertEqual(len(requests),1)

    def test_cancel_during_reservation_rolls_back_and_sends_zero_requests(self):
        with fake_gateway([(200,response(),0)]) as (settings,requests,_):
            saved=self.save_real(settings,api_key='fixture-cancel-reservation',live_enabled=True)
            gateway=self.registry.gateway(saved['connection_id']);cancel=threading.Event()
            with self.assertRaises(GatewayError) as caught:
                gateway.request([{'role':'user','content':'minimal'}],owner_kind='intake',owner_id='first',
                                cancel=cancel,retries=0,reserve_attempt=lambda row:cancel.set())
            self.assertEqual(caught.exception.code,'cancelled')
            self.assertEqual(caught.exception.attempts,[])
            self.assertEqual(requests,[])
            self.assertEqual(self.registry.calls(saved['connection_id']),[])

    def test_cancel_on_started_notification_stops_before_http(self):
        with fake_gateway([(200,response(),0)]) as (settings,requests,_):
            saved=self.save_real(settings,api_key='fixture-cancel-started',live_enabled=True)
            gateway=self.registry.gateway(saved['connection_id']);cancel=threading.Event()
            with self.assertRaises(GatewayError) as caught:
                gateway.request([{'role':'user','content':'minimal'}],owner_kind='intake',owner_id='first',
                                cancel=cancel,retries=0,on_attempt=lambda row:cancel.set())
            self.assertEqual(caught.exception.code,'cancelled')
            self.assertFalse(caught.exception.attempts[0]['http_sent'])
            self.assertEqual(caught.exception.attempts[0]['cost_reason'],'cancelled_before_http')
            self.assertEqual(requests,[])

    def test_error_stages_and_shared_unknown_gate(self):
        for status, payload, expected in (
            (401, {'error': 'unauthorized'}, 'authentication'),
            (403, {'error': 'forbidden'}, 'authentication'),
            (404, {'error': 'model'}, 'http'),
            (429, {'error': 'limit'}, 'http'),
            (503, {'error': 'down'}, 'http'),
            (200, {}, 'response_text'),
            (200, response({'action': 'offer'}), 'action_format')):
            with self.subTest(status=status, stage=expected), fake_gateway([(status, payload, 0)]) as (settings, requests, _):
                saved = self.save_real(settings)
                result = self.call_test(saved, self.actions('fixture-key'))
                self.assertEqual(result['failure_stage'], expected)
                self.assertEqual(result['http_status'], status)
                self.assertEqual(len(requests), 1)
        with fake_gateway([(200, response(usage=False), 0)]) as (settings, requests, _):
            saved = self.save_real(settings, strict_unknown=True)
            self.assertTrue(self.call_test(saved, self.actions('fixture-key'))['passed'])
            blocked = self.call_test(saved)
            self.assertEqual(blocked['code'], 'connection_cost_unknown')
            self.assertEqual(blocked['remote_request_count'], 0)
            self.assertEqual(len(requests), 1)

    def test_non_json_envelope_and_redirect_are_distinct_and_never_followed(self):
        for status,payload,stage in ((200,b'<html>unavailable</html>','response_json'),
                                     (302,b'forwarding','http')):
            with self.subTest(status=status),raw_gateway(status,payload) as (settings,requests):
                saved=self.save_real(settings,retries=4)
                result=self.call_test(saved,self.actions('fixture-raw-secret'))
                self.assertEqual(result['failure_stage'],stage)
                self.assertEqual(result['http_status'],status)
                self.assertTrue(result['http_sent'])
                self.assertEqual(requests,['/v1/chat/completions'])


if __name__ == '__main__':
    unittest.main()
