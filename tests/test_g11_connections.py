"""G1.1 connection lifecycle, real loopback HTTP and durable accounting contracts."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
import unittest

from nego_v2.connections import ConnectionRegistry
from nego_v2.model_gateway import Gateway, GatewayError
from nego_v2.runtime_paths import RuntimePaths
from nego_v2.scenario import normalize, preset
from nego_v2.storage_v2 import Store, Conflict
from test_v2_intake_model import fake_gateway, response


class ConnectionContracts(unittest.TestCase):
    def setUp(self):
        self.paths=RuntimePaths.create(runtime='data/g1.1-tests/connections').activate()
        self.folder=tempfile.TemporaryDirectory(dir=self.paths.directory(self.paths.runtime),prefix='case-')
        self.path=Path(self.folder.name)/'connections.db'
        self.store=Store(self.path,self.paths)
        self.registry=ConnectionRegistry(self.store)

    def tearDown(self):
        self.store.close()
        self.folder.cleanup()

    def reopen(self):
        self.store.close()
        self.store=Store(self.path,self.paths)
        self.registry=ConnectionRegistry(self.store)

    def test_save_copy_restart_have_no_requests_and_never_persist_credentials(self):
        secret='fixture-memory-only-secret'
        with fake_gateway([(200,response(),0)]) as (settings,requests,_):
            config={**settings,'fake_gateway':False,'live_enabled':True,'api_key':secret,
                    'extra_headers':{'X-Test-Secret':'fixture-extra-secret'},'name':'测试连接'}
            saved=self.registry.save(config)
            self.assertEqual(saved['status'],'configuration_checked')
            copied=self.registry.copy(saved['connection_id'])
            self.assertEqual(copied['status'],'credentials_required')
            self.assertEqual(requests,[])
            raw='\n'.join(self.store.conn.iterdump())
            self.assertNotIn(secret,raw)
            self.assertNotIn('fixture-extra-secret',raw)
            self.reopen()
            restored=self.registry.get(saved['connection_id'])
            self.assertEqual(restored['status'],'credentials_required')
            with self.assertRaises(GatewayError):self.registry.gateway(saved['connection_id'])
            self.registry.credentials(saved['connection_id'],{'api_key':secret,'live_enabled':True})
            self.assertEqual(requests,[])
            self.assertTrue(self.registry.test(saved['connection_id'])['passed'])
            self.registry.credentials(saved['connection_id'],{'api_key':'fixture-rotated-secret','live_enabled':True})
            self.assertEqual(self.registry.get(saved['connection_id'])['status'],'configuration_checked')
            self.assertTrue(self.registry.get(saved['connection_id'])['last_test']['passed'])

    def test_explicit_test_single_attempt_owner_and_preserved_status(self):
        for status,payload,delay,timeout,expected in (
            (200,response(),0,1,None),(401,{'error':'unauthorized'},0,1,'http_rejected'),
            (429,{'error':'rate limit'},0,1,'rate_limited'),
            (404,{'error':'wrong model'},0,1,'http_rejected'),
            (200,response(),0.1,0.02,'request_timeout'),
            (200,{'choices':[{'message':{'content':'not json'}}]},0,1,'parse_error'),
            (200,response(usage=False),0,1,None)):
            with self.subTest(status=status,code=expected),fake_gateway([(status,payload,delay)]) as (settings,requests,_):
                saved=self.registry.save({**settings,'retries':3,'timeout_s':timeout})
                result=self.registry.test(saved['connection_id'])
                self.assertEqual(result['code'],expected)
                self.assertEqual(len(requests),1)
                attempts=self.registry.calls(saved['connection_id'])
                self.assertEqual(len(attempts),1)
                self.assertEqual(attempts[0]['owner_kind'],'connection_test')
                self.assertEqual(attempts[0]['max_retries'],0)
                self.assertEqual(attempts[0]['connection_version'],1)
                self.assertTrue(attempts[0]['request_id'])
                self.assertIsNotNone(attempts[0]['ended_at'])
                self.assertEqual(len(self.store.calls(owner_id=saved['connection_id'])),1)
                if not payload.get('usage'):
                    self.assertEqual(attempts[0]['cost_status'],'unknown')
                    self.assertIsNone(attempts[0]['amount'])
                self.assertEqual(self.registry.get(saved['connection_id'])['last_test']['passed'],expected is None)

    def test_shared_atomic_limit_across_owners_versions_and_restart(self):
        with fake_gateway([(200,response(),0.015)]) as (settings,requests,_):
            saved=self.registry.save({**settings,'max_calls':3,'concurrency':8})
            id=saved['connection_id']
            gateway=self.registry.gateway(id)
            def call(index):
                try:
                    return gateway.request([{'role':'user','content':'test'}],owner_kind=('negotiation','intake','connection_test')[index%3],owner_id=str(index))
                except GatewayError as exc:return exc.code
            with ThreadPoolExecutor(max_workers=8) as pool:
                results=list(pool.map(call,range(8)))
            self.assertEqual(len(requests),3)
            self.assertEqual(len(self.registry.calls(id)),3)
            self.registry.save({'name':'编辑不清零'},id=id)
            self.reopen()
            self.assertEqual(self.registry.get(id)['status'],'quota_exhausted')
            self.registry.credentials(id,{})
            with self.assertRaises(GatewayError):
                self.registry.gateway(id).request([{'role':'user','content':'test'}],owner_kind='intake',owner_id='new')
            self.assertEqual(len(requests),3)
            self.assertEqual(self.registry.get(id)['remaining_calls'],0)

    def test_retry_linkage_and_atomic_upstream_reservation_rollback(self):
        with fake_gateway([(429,{'error':'busy'},0),(200,response(),0)]) as (settings,requests,_):
            saved=self.registry.save({**settings,'retries':1})
            id=saved['connection_id']
            gateway=self.registry.gateway(id)
            _,meta=gateway.request([{'role':'user','content':'test'}],owner_kind='intake',owner_id='intake-one',
                on_attempt=lambda item:self.store.record_call(None,item))
            first,second=meta['attempts']
            self.assertEqual(first['request_id'],second['request_id'])
            self.assertEqual(second['retry_of'],first['call_attempt_id'])
            self.assertNotEqual(first['call_attempt_id'],second['call_attempt_id'])
            def failing_reserve(item):
                self.store.record_call(None,item)
                raise GatewayError('max_calls','fixture upstream refuses')
            with self.assertRaises(GatewayError):
                gateway.request([{'role':'user','content':'test'}],owner_kind='intake',owner_id='rollback',reserve_attempt=failing_reserve)
            self.assertEqual(len(requests),2)
            self.assertEqual(self.store.calls(owner_id='rollback'),[])
            self.assertEqual(len(self.registry.calls(id)),2)

    def test_frozen_binding_and_explicit_rebind_no_auto_call(self):
        with fake_gateway([(200,response(),0)]) as (settings,requests,_):
            saved=self.registry.save(settings);id=saved['connection_id']
            snap=self.store.create(normalize(preset(count=2)))
            sid=snap['id']
            first=self.registry.bind(sid,'A',id)
            self.registry.save({'model':'fake-new-model','pricing':{'input_per_million':'1','output_per_million':'2','currency':'USD','version':'v2'}},id=id)
            self.assertEqual(self.registry.resolve(sid,'A',id).public_config()['model'],'fake-model')
            second=self.registry.bind(sid,'A',id)
            self.assertTrue(second['mixed_configuration'])
            self.assertEqual(second['previous']['version'],1)
            self.assertEqual(self.registry.resolve(sid,'A',id).public_config()['model'],'fake-new-model')
            self.assertEqual(requests,[])
            with self.assertRaises(Conflict):self.registry.delete(id)
            self.registry.disable(id)
            with self.assertRaises(GatewayError):self.registry.resolve(sid,'A',id)

    def test_local_no_auth_is_explicit_and_remote_http_never_allowed(self):
        with fake_gateway([(200,response(),0)]) as (settings,requests,_):
            saved=self.registry.save({**settings,'fake_gateway':False,'auth_mode':'local_none','live_enabled':True})
            result=self.registry.test(saved['connection_id'])
            self.assertTrue(result['passed'])
            self.assertNotIn('Authorization',requests[0]['headers'])
            self.assertFalse(result['connection']['fake_gateway'])
            self.reopen()
            self.assertEqual(self.registry.get(saved['connection_id'])['status'],'credentials_required')
        for patch in ({'base_url':'http://example.invalid/v1'},
                      {'base_url':'https://example.invalid/v1','auth_mode':'local_none'},
                      {'base_url':'http://127.0.0.1/v1/chat/completions'},
                      {'base_url':'http://user:secret@127.0.0.1/v1'},
                      {'protocol':'anthropic'}, {'extra_headers':{'Host':'evil'}}):
            with self.subTest(patch=patch),self.assertRaises(GatewayError):
                self.registry.save({'base_url':'http://127.0.0.1/v1','model':'fixture','max_calls':10,**patch})

    def test_unknown_fee_gate_cancellation_and_historical_delete(self):
        with fake_gateway([(200,response(usage=False),0)]) as (settings,requests,_):
            saved=self.registry.save({**settings,'strict_unknown':True});id=saved['connection_id']
            self.assertTrue(self.registry.test(id)['passed'])
            self.assertEqual(self.registry.test(id)['code'],'connection_cost_unknown')
            self.assertEqual(len(requests),1)
            self.registry.delete(id)
            self.assertEqual(len(self.registry.calls(id)),1)
        with fake_gateway([(200,response(),0.15)]) as (settings,requests,arrived):
            saved=self.registry.save(settings);id=saved['connection_id'];cancel=threading.Event()
            with ThreadPoolExecutor(max_workers=1) as pool:
                result=pool.submit(self.registry.test,id,cancel=cancel)
                self.assertTrue(arrived.wait(1));cancel.set()
                self.assertEqual(result.result()['code'],'cancelled')
            self.assertEqual(self.registry.calls(id)[0]['result'],'cancelled')

    def test_fee_summary_keeps_currencies_unknown_and_sql_page_bound(self):
        replies=[(200,response(cost={'amount':'0.01','currency':'USD','source':'fixture-us'}),0),
                 (200,response(cost={'amount':'0.03','currency':'EUR','source':'fixture-eu'}),0),
                 (200,response(usage=False),0)]
        with fake_gateway(replies) as (settings,requests,_):
            id=self.registry.save(settings)['connection_id']
            for _ in replies:self.registry.test(id)
            summary=self.registry.summary(id)
            self.assertEqual(summary['attempts'],3)
            self.assertEqual(summary['unknown_attempts'],1)
            self.assertEqual(summary['currencies']['USD']['confirmed'],'0.01')
            self.assertEqual(summary['currencies']['EUR']['confirmed'],'0.03')
            page=self.registry.page(id,limit=1)
            self.assertEqual(len(page['attempts']),1)
            self.assertTrue(page['has_more'])
            self.assertEqual(page['summary'],summary)
            second=self.registry.page(id,after=page['next_cursor'],limit=1)
            self.assertNotEqual(page['attempts'][0]['call_attempt_id'],second['attempts'][0]['call_attempt_id'])


if __name__=='__main__':unittest.main()
