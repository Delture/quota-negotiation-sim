"""Credential containers cannot enter imports, drafts or rejected model diagnostics."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

import test_v2_http
from test_v2_intake_model import fake_gateway, response
from nego_v2.scenario import preset, credential_fields


class CredentialBoundaryTests(unittest.TestCase):
    setUp=test_v2_http.HTTPContracts.setUp
    stop_server=test_v2_http.HTTPContracts.stop_server
    request=test_v2_http.HTTPContracts.request
    ok=test_v2_http.HTTPContracts.ok

    def assert_not_stored(self,secret):
        store=self.server.app.store
        with store.lock:
            logical='\n'.join(store.conn.iterdump())
            self.assertNotIn(secret,logical)
        for path in Path(self.folder.name).rglob('*'):
            if path.is_file() and path.suffix in ('.db','.log','.json','.txt','.html','.csv') or path.is_file() and path.name.endswith(('-wal','-shm','-journal')):
                self.assertNotIn(secret.encode(),path.read_bytes(),str(path))

    def test_raw_csv_credential_column_rejected_even_without_source_metadata(self):
        for key in ('api_key',' API Key ','Authorization','token','access-token','refresh_token','extra headers'):
            secret='fixture-csv-secret-'+key.replace(' ','')
            text='id,name,d,m,a,b,h,B,initial_quota,'+key+'\nA,A,20,14,12,5,5,100,10,'+secret+'\nB,B,20,6,6,2,0,60,10,'+secret+'\n'
            body={'csv':text,'base':preset(count=2)}
            for source in (False,True):
                if source:
                    body['source']={'format':'csv','raw_text':text,'filename':'secret.csv'}
                status,error,_=self.request('/api/v2/scenarios/validate',body)
                self.assertEqual(status,400,error)
                self.assertNotIn(secret,json.dumps(error))
                self.assert_not_stored(secret)
        with self.server.app.store.lock:
            self.assertEqual(self.server.app.store.conn.execute('SELECT count(*) FROM v2_imports').fetchone()[0],0)
            self.assertEqual(self.server.app.store.conn.execute('SELECT count(*) FROM v2_sessions').fetchone()[0],0)

    def test_nested_json_source_credential_spellings_rejected(self):
        for key in ('token','API Key','api-key','ACCESS_TOKEN',' Refresh Token ','password','extra_headers'):
            secret='fixture-json-secret-'+key.replace(' ','')
            config=preset(count=2)
            config['sources'].append({'details':[{key:secret}]})
            for endpoint,body in (('/api/v2/scenarios/validate',{'scenario':config}),('/api/v2/sessions',{'scenario':config})):
                status,error,_=self.request(endpoint,body)
                self.assertEqual(status,400,error)
                self.assertNotIn(secret,json.dumps(error))
                self.assert_not_stored(secret)

    def test_raw_json_metadata_cannot_smuggle_credential_with_clean_config(self):
        secret='fixture-hidden-raw-secret'
        config=preset(count=2)
        raw=deepcopy(config);raw['discarded_extra']={'token':secret}
        status,error,_=self.request('/api/v2/scenarios/validate',{'scenario':config,'source':{'format':'json','raw_text':json.dumps(raw),'filename':'clean-looking.json'}})
        self.assertEqual(status,400,error)
        self.assertNotIn(secret,json.dumps(error))
        self.assert_not_stored(secret)

    def test_new_and_revised_draft_reject_credentials_without_partial_save(self):
        secret='fixture-draft-secret'
        candidate=preset(count=2)
        candidate['sources'].append({'api_key':secret})
        status,error,_=self.request('/api/v2/intakes',{'candidate':candidate})
        self.assertEqual((status,error['code']),(400,'credential_in_draft'))
        self.assertEqual(self.ok('/api/v2/intakes')['drafts'],[])
        clean=self.ok('/api/v2/intakes',{'candidate':preset(count=2)})
        iid=clean['intake_id']
        for patch in ({'candidate':candidate},{'sources':[{'source_ref':'owner-file','token':secret}]},
                      {'requirements':[{'requirement_id':'r1','secret':secret}]}):
            status,error,_=self.request(f'/api/v2/intakes/{iid}/revise',{'patch':patch})
            self.assertEqual((status,error['code']),(400,'credential_in_draft'))
            self.assertEqual(self.ok(f'/api/v2/intakes/{iid}')['revision'],clean['revision'])
            self.assertNotIn(secret,json.dumps(error))
            self.assert_not_stored(secret)

    def test_model_credential_suggestion_preserves_draft_and_attempt_without_raw_secret(self):
        secret='fixture-model-suggested-secret'
        candidate=preset(count=2)
        candidate['sources'].append({'token':secret})
        with fake_gateway([(200,response({'summary':'model suggested credentials','candidate':candidate,'questions':['请核对']}),0)]) as (settings,requests,_):
            connection=self.ok('/api/v2/connections',settings)
            draft=self.ok('/api/v2/intakes',{'candidate':preset(count=2)})
            iid=draft['intake_id']
            changed=self.ok(f'/api/v2/intakes/{iid}/extract',{'text':'保留我的配额需求','connection_id':connection['connection_id']})
        self.assertEqual(changed['last_error']['code'],'credential_in_model_output')
        self.assertEqual(changed['candidate'],draft['candidate'])
        self.assertEqual(changed['messages'][-1]['text'],'保留我的配额需求')
        calls=self.ok(f'/api/v2/intakes/{iid}/calls')['attempts']
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0]['result'],'failed')
        self.assertEqual(calls[0]['total_tokens'],120)
        self.assertIsNone(calls[0]['actual_output'])
        self.assertEqual(calls[0]['output_omitted_reason'],'structured_credential_fields_rejected')
        self.assert_not_stored(secret)
        status,export,_=self.request(f'/api/v2/intakes/{iid}/export')
        self.assertEqual(status,200)
        self.assertNotIn(secret,json.dumps(export))

    def test_token_usage_fields_remain_legal_metadata(self):
        self.assertEqual(credential_fields({'input_tokens':5,'output_tokens':6,'total_tokens':11,'cache_read_tokens':2,'token_count':11}),[])
        config=preset(count=2)
        config['sources'].append({'kind':'test-usage-note','input_tokens':5,'total_tokens':11})
        created=self.ok('/api/v2/sessions',{'scenario':config})
        self.assertEqual(created['config']['sources'][-1]['total_tokens'],11)


if __name__=='__main__':
    unittest.main()
