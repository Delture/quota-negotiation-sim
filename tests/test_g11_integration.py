"""G1.1 independent integration probes through authenticated HTTP and fake HTTP models."""
from copy import deepcopy
from decimal import Decimal
import json
import threading
import time
import unittest

from nego_v2.runtime_paths import RuntimePaths
from nego_v2.scenario import preset
from v2_app import create_server
import test_v2_http
from test_v2_intake_model import fake_gateway, response


class G11Integration(unittest.TestCase):
    # Reuse only transport helpers, not the G1 suite by inheritance.
    stop_server=test_v2_http.HTTPContracts.stop_server
    request=test_v2_http.HTTPContracts.request
    ok=test_v2_http.HTTPContracts.ok
    snapshot=test_v2_http.HTTPContracts.snapshot
    command=test_v2_http.HTTPContracts.command
    wait_for=test_v2_http.HTTPContracts.wait_for
    agent_token=test_v2_http.HTTPContracts.agent_token

    def setUp(self):
        RuntimePaths.create(runtime='data/g1.1-tests/integration').activate()
        test_v2_http.HTTPContracts.setUp(self)

    def config(self,connection,kind='hybrid',count=2,cycles=2):
        config=preset(count=count)
        config['protocol_version']='continuous_v2.1'
        config['run'].update(cycle_limit=cycles,interval_ms=0,retries=0,timeout_s=1)
        for agent in config['agents']:agent['policy']={'kind':'scripted','actions':{}}
        config['agents'][0]['policy']={'kind':kind,'connection_id':connection['connection_id']}
        config['agents'][1]['policy']['actions']['2']={'action':'accept','offer_from':'A'}
        return config

    def run_config(self,config):
        initial=self.ok('/api/v2/sessions',{'scenario':config})
        self.command(initial['id'],'start')
        final=self.wait_for(initial['id'],lambda s:s['status']=='completed')
        events=self.ok(f"/api/v2/sessions/{initial['id']}/events?limit=500")['events']
        return initial,final,events

    @staticmethod
    def choose_offer(body):
        context=json.loads(body['messages'][-1]['content'])
        choices=context['candidate_set']['candidates']
        choice=next((c for c in choices if c['action']['action']=='offer' and c['action']['qty']==2),
                    next(c for c in choices if c['action']['action']=='pass'))
        return 200,response({'candidate_id':choice['candidate_id'],'reason':'依据本人可行条款选择，等待双方系统检查'}),0

    def test_hybrid_http_selected_candidate_settles_and_candidate_audit_is_private(self):
        with fake_gateway([self.choose_offer]) as (settings,requests,_):
            connection=self.ok('/api/v2/connections',settings)
            initial,final,events=self.run_config(self.config(connection,count=3))
            sid=initial['id']
            self.assertEqual(final['state']['trade_count'],1)
            trade=next(e for e in events if e['type']=='trade')
            selection=next(e['payload']['candidate_audit'] for e in events if e['type']=='reply_received' and e['actor_id']=='A')
            self.assertEqual(selection['selection_status'],'selected')
            selected=next(c for c in selection['candidates'] if c['candidate_id']==selection['candidate_id'])
            self.assertEqual((trade['payload']['qty'],trade['payload']['comp']),(selected['action']['qty'],selected['action']['comp']))
            self.assertFalse(selection['fallback'])
            for request in requests:
                context=json.loads(request['body']['messages'][-1]['content'])
                self.assertEqual(context['view']['private']['id'],'A')
                self.assertNotIn('agents',context['view']['public'])
                self.assertEqual(context['candidate_set']['transmitted_count'],len(context['candidate_set']['candidates']))
            token=self.agent_token(sid,'C')
            public=self.ok(f'/api/v2/sessions/{sid}/events?limit=500',token=token)
            self.assertNotIn(selection['candidate_hash'],json.dumps(public))
            status,_,_=self.request(f'/api/v2/sessions/{sid}/reference',token=token)
            self.assertEqual(status,403)
            calls=self.ok(f'/api/v2/sessions/{sid}/calls',token=token)
            self.assertEqual(calls['attempts'],[])
            exact=self.ok(f'/api/v2/sessions/{sid}/export?format=json',token=token)
            self.assertNotIn(selection['candidate_hash'],json.dumps(exact))
            self.assertTrue(all(Decimal(delta)>=0 for delta in trade['payload']['delta_utility'].values()))

    def test_opponent_private_changes_leave_actual_transmitted_candidates_identical(self):
        with fake_gateway([self.choose_offer]) as (settings,requests,_):
            connection=self.ok('/api/v2/connections',settings)
            config=self.config(connection,cycles=3)
            self.run_config(config)
            changed=deepcopy(config)
            changed['agents'][1].update(m=7,a='7',b='3',h='1',B='90')
            self.run_config(changed)
            contexts=[json.loads(r['body']['messages'][-1]['content']) for r in requests]
            self.assertEqual(len(contexts),6)
            def semantic_view(value):
                value=deepcopy(value)
                # Different real runs have distinct action UUID prefixes. These
                # authorized identifiers are not opponent-dependent information.
                for offer in value.get('inbox',[])+value.get('outbox',[]):
                    if offer.get('action_id'):
                        offer['action_id']='SESSION:'+offer['action_id'].partition(':')[2]
                return value
            for first,second in zip(contexts[:3],contexts[3:]):
                self.assertEqual(semantic_view(first['view']),semantic_view(second['view']))
                self.assertEqual(first['history'],second['history'])
                # The full audit hash includes unique message IDs; the exact
                # transmitted candidate terms and their hash must still match.
                self.assertEqual({k:v for k,v in first['candidate_set'].items() if k!='hash'},
                                 {k:v for k,v in second['candidate_set'].items() if k!='hash'})

    def test_invalid_hybrid_candidate_and_timeout_never_fall_back(self):
        for reply,timeout,expected in ((lambda body:(200,response({'candidate_id':'invented-candidate','reason':'guess'}),0),1,'unknown_candidate_id'),
                                       (lambda body:(200,response({'candidate_id':'late-candidate'}),0.12),0.02,'request_timeout')):
            with self.subTest(expected=expected),fake_gateway([reply]) as (settings,requests,_):
                connection=self.ok('/api/v2/connections',settings)
                config=self.config(connection,cycles=1);config['run']['timeout_s']=timeout
                initial,final,events=self.run_config(config)
                self.assertEqual(final['state']['accounts'],initial['state']['accounts'])
                self.assertFalse(any(e['type'] in ('offer','counter','trade') for e in events))
                reply=next(e for e in events if e['type']=='reply_received' and e['actor_id']=='A')
                self.assertEqual(reply['payload']['candidate_audit']['failure_code'],expected)
                attempts=self.ok(f"/api/v2/sessions/{initial['id']}/calls")['attempts']
                self.assertEqual(len(attempts),1)
                self.assertEqual(attempts[0]['code'],expected)

    def test_cancel_after_hybrid_http_send_keeps_attempt_and_discards_cycle(self):
        with fake_gateway([(200,response({'candidate_id':'late'}),0.3)]) as (settings,requests,arrived):
            connection=self.ok('/api/v2/connections',settings)
            initial=self.ok('/api/v2/sessions',{'scenario':self.config(connection,cycles=5)})
            sid=initial['id'];self.command(sid,'start')
            self.assertTrue(arrived.wait(2))
            self.command(sid,'stop')
            until=time.monotonic()+2
            while time.monotonic()<until:
                attempts=self.ok(f'/api/v2/sessions/{sid}/calls')['attempts']
                if attempts and attempts[0].get('ended_at'):break
                time.sleep(0.01)
            final=self.snapshot(sid)
            self.assertEqual(final['state']['cycle'],0)
            self.assertEqual(final['state']['accounts'],initial['state']['accounts'])
            self.assertEqual(attempts[0]['result'],'cancelled')

    def test_direct_model_may_choose_outside_candidates_and_invalid_terms_are_not_repaired(self):
        offer={'action':'offer','to_id':'B','direction':'buy','qty':1,'comp':'1.11','reason':'纯模型自主条款'}
        with fake_gateway([(200,response(offer),0)]) as (settings,requests,_):
            connection=self.ok('/api/v2/connections',settings)
            initial,final,events=self.run_config(self.config(connection,kind='model'))
            trade=next(e for e in events if e['type']=='trade')
            self.assertEqual(trade['payload']['comp'],'1.11')
            self.assertNotIn('candidate_set',json.loads(requests[0]['body']['messages'][-1]['content']))
            self.assertEqual(trade['payload']['qty'],1)
        for invalid,code in (({**offer,'comp':'-1.00'},'compensation_out_of_range'),({**offer,'comp':1.11},'parse_error')):
            with self.subTest(code=code),fake_gateway([(200,response(invalid),0)]) as (settings,requests,_):
                connection=self.ok('/api/v2/connections',settings)
                initial,final,events=self.run_config(self.config(connection,kind='model',cycles=1))
                self.assertEqual(final['state']['accounts'],initial['state']['accounts'])
                self.assertFalse(any(e['type'] in ('offer','counter','trade') for e in events))
                self.assertTrue(any(e['payload'].get('code')==code for e in events))

    def test_context_budget_failure_is_explicit_and_sends_no_truncated_json(self):
        with fake_gateway([self.choose_offer]) as (settings,requests,_):
            connection=self.ok('/api/v2/connections',{**settings,'context_chars':1000})
            initial,final,events=self.run_config(self.config(connection,cycles=1))
            self.assertEqual(requests,[])
            self.assertEqual(final['state']['accounts'],initial['state']['accounts'])
            reply=next(e for e in events if e['type']=='reply_received' and e['actor_id']=='A')
            self.assertEqual(reply['payload']['candidate_audit']['failure_code'],'context_budget_exceeded')
            self.assertEqual(self.ok(f"/api/v2/sessions/{initial['id']}/calls")['attempts'],[])

    def test_invalid_candidate_bounds_are_rejected_during_scenario_preview(self):
        config=preset(count=2)
        config['agents'][0]['policy']={'kind':'rule_concession','settings':{'max_candidates':65}}
        status,error,_=self.request('/api/v2/scenarios/validate',{'scenario':config})
        self.assertEqual(status,400)
        self.assertEqual(error['code'],'validation_failed')
        self.assertTrue(any('policy.settings' in issue['path'] for issue in error['errors']))

    def test_connection_api_versions_and_restart_need_explicit_confirmation(self):
        with fake_gateway([(200,response({'action':'pass'}),0)]) as (settings,requests,_):
            connection=self.ok('/api/v2/connections',settings);cid=connection['connection_id']
            self.assertEqual(requests,[])
            tested=self.ok(f'/api/v2/connections/{cid}/test',{})
            self.assertTrue(tested['passed'])
            initial=self.ok('/api/v2/sessions',{'scenario':self.config(connection,kind='model',cycles=3)})
            sid=initial['id']
            self.ok(f'/api/v2/connections/{cid}/save',{'settings':{'model':'new-model'}})
            self.command(sid,'step');self.wait_for(sid,lambda s:s['status']=='paused')
            self.assertEqual(requests[-1]['body']['model'],'fake-model')
            call_count=len(requests)
            test_v2_http.HTTPContracts.stop_server(self)
            self.server=create_server(self.paths,port=0)
            self.thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':0.01},daemon=True)
            self.thread.start();self.base=f'http://127.0.0.1:{self.server.server_port}';self.token=self.server.app.token
            saved=self.ok(f'/api/v2/connections/{cid}')
            self.assertEqual(saved['status'],'credentials_required')
            snap=self.snapshot(sid)
            status,error,_=self.request(f'/api/v2/sessions/{sid}/commands',{'command_id':'resume-before-confirm','type':'resume','expected_version':snap['committed_state_version']})
            self.assertEqual(status,409)
            self.assertEqual(len(requests),call_count)
            self.ok(f'/api/v2/connections/{cid}/credentials',{'connection_version':1,'settings':{}})
            self.assertEqual(len(requests),call_count)
            self.command(sid,'resume');self.wait_for(sid,lambda s:s['status']=='completed')
            self.assertTrue(all(r['body']['model']=='fake-model' for r in requests))
            self.assertEqual(self.snapshot(sid)['config']['agents'][0]['policy']['connection_version'],1)


if __name__=='__main__':unittest.main()
