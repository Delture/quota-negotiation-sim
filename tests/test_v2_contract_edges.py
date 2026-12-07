"""Cross-entry risks found during independent G1 acceptance review."""
from copy import deepcopy
import hashlib
import json
import unittest
from uuid import uuid4
import test_v2_http
from nego_v2.scenario import preset,normalize,ValidationError


class ContractEdgeTests(unittest.TestCase):
    setUp=test_v2_http.HTTPContracts.setUp
    stop_server=test_v2_http.HTTPContracts.stop_server
    request=test_v2_http.HTTPContracts.request
    ok=test_v2_http.HTTPContracts.ok
    snapshot=test_v2_http.HTTPContracts.snapshot
    command=test_v2_http.HTTPContracts.command
    wait_for=test_v2_http.HTTPContracts.wait_for

    def test_session_create_request_id_atomic_and_restart_persistent(self):
        config=preset('synthetic',2)
        key=uuid4().hex
        first=self.ok('/api/v2/sessions',{'scenario':config,'request_id':key})
        second=self.ok('/api/v2/sessions',{'scenario':config,'request_id':key})
        self.assertEqual(first['id'],second['id'])
        self.assertEqual(len(self.ok('/api/v2/sessions')['sessions']),1)
        config['name']='changed'
        code,error,_=self.request('/api/v2/sessions',{'scenario':config,'request_id':key})
        self.assertEqual((code,error['code']),(409,'request_id_reused'))
        with self.server.app.store.lock:
            row=self.server.app.store.conn.execute('SELECT session_id FROM v2_create_requests WHERE id=?',(key,)).fetchone()
            self.assertEqual(row[0],first['id'])

    def test_exact_uploaded_json_bytes_and_source_binding(self):
        config=preset('synthetic',2)
        raw=json.dumps(config,ensure_ascii=False,indent=4)+'\n\n'
        source={'filename':'原始 参数.json','format':'json','raw_text':raw}
        validated=self.ok('/api/v2/scenarios/validate',{'scenario':config,'source':source})
        row=self.server.app.store.conn.execute('SELECT * FROM v2_imports WHERE id=?',(validated['import_id'],)).fetchone()
        self.assertEqual(row['raw'],raw)
        self.assertEqual(row['sha256'],hashlib.sha256(raw.encode()).hexdigest())
        created=self.ok('/api/v2/sessions',{'scenario':validated['config']})
        self.assertIn(row['sha256'],json.dumps(created['config']['sources']))

    def test_relations_recover_selected_agent_outside_global_tail(self):
        config=preset('synthetic',100)
        config['run'].update(cycle_limit=8,interval_ms=0)
        for a in config['agents']:a['policy']={'kind':'manual'}
        config['agents'][0]['policy']={'kind':'scripted','actions':{'1':{'action':'offer','to_id':'F002','direction':'buy','qty':1,'comp':'1.00','ttl_cycles':20}}}
        created=self.ok('/api/v2/sessions',{'scenario':config})
        sid=created['id'];self.command(sid,'start')
        self.wait_for(sid,lambda s:s['status']=='completed')
        events=self.ok(f'/api/v2/sessions/{sid}/events?tail=200')['events']
        self.assertFalse(any(e['type']=='offer' and e['actor_id']=='F001' for e in events))
        rel=self.ok(f'/api/v2/sessions/{sid}/relations?agent_id=F001&limit=50')
        self.assertEqual(rel['events'][0]['type'],'offer')
        self.assertEqual(rel['pending'][0]['from_id'],'F001')
        token=self.ok(f'/api/v2/sessions/{sid}/tokens',{'agent_id':'F003'})['token']
        status,_,_=self.request(f'/api/v2/sessions/{sid}/relations?agent_id=F001',token=token)
        self.assertEqual(status,403)
        self.assertEqual(self.ok(f'/api/v2/sessions/{sid}/relations?agent_id=F003',token=token)['events'],[])

    def test_order_hash_matches_execution_order_and_bad_limits_rejected(self):
        config=preset('synthetic',8)
        reverse=deepcopy(config);reverse['agents'].reverse()
        self.assertEqual(normalize(reverse),config)
        for change in ({'max_calls':-1},{'max_calls':True},{'max_duration_s':float('inf')},
                       {'model_cost_limit':{'amount':'1','currency':''}},{'model_cost_limit':{'amount':'NaN','currency':'USD'}},
                       {'retries':6},{'timeout_s':121}):
            raw=deepcopy(config);raw['run'].update(change)
            with self.subTest(change=change),self.assertRaises(ValidationError):normalize(raw)

    def test_offline_viewer_serves_saved_html_and_rejects_all_writes(self):
        target=self.paths.runtime/'offline.html'
        raw=b'<!doctype html><title>Saved replay</title><script>window.__NEGO_REPLAY__={};</script>'
        target.write_bytes(raw)
        self.server.app.replay_path=target
        code,data,headers=self.request('/?token='+self.token,token=None)
        self.assertEqual((code,data),(200,raw))
        self.assertIn("'unsafe-inline'",headers['Content-Security-Policy'])
        self.assertEqual(self.request('/api/v2/sessions',{'scenario':preset()})[0],403)

    def test_zero_call_agent_online_offline_costs_are_equivalent(self):
        created=self.ok('/api/v2/sessions',{'scenario':preset('synthetic',2)})
        sid=created['id']
        data=self.ok(f'/api/v2/sessions/{sid}/export?format=json')
        for aid in ('A','B'):
            online=self.ok(f'/api/v2/sessions/{sid}/calls?owner_id={aid}')['summary']
            self.assertEqual(data['cost_summaries_by_owner']['negotiation:'+aid],online)
            self.assertEqual(online['coverage'],'no_calls')
            self.assertEqual(online['zero_calls_amount'],'0')
        token=self.ok(f'/api/v2/sessions/{sid}/tokens',{'agent_id':'A'})['token']
        own=self.ok(f'/api/v2/sessions/{sid}/export?format=json',token=token)
        self.assertEqual(set(own['cost_summaries_by_owner']),{'negotiation:A'})
