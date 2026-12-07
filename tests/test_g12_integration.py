"""Real HTTP boundaries: energy, cursor, privacy, original decision evidence."""
from copy import deepcopy
import csv
import io
import json
import unittest
from unittest.mock import patch

from nego_v2 import decision_evidence
from nego_v2 import electricity
from nego_v2.scenario import preset
import test_v2_http


class G12Integration(unittest.TestCase):
    setUp = test_v2_http.HTTPContracts.setUp
    stop_server = test_v2_http.HTTPContracts.stop_server
    request = test_v2_http.HTTPContracts.request
    ok = test_v2_http.HTTPContracts.ok
    snapshot = test_v2_http.HTTPContracts.snapshot
    command = test_v2_http.HTTPContracts.command
    wait_for = test_v2_http.HTTPContracts.wait_for
    agent_token = test_v2_http.HTTPContracts.agent_token

    def run_energy(self, count=2):
        config=preset('electricity',count)
        config['run'].update(cycle_limit=12,interval_ms=0)
        initial=self.ok('/api/v2/sessions',{'scenario':config})
        sid=initial['id']
        self.command(sid,'start')
        final=self.wait_for(sid,lambda s:s['status']=='completed')
        events=self.ok(f'/api/v2/sessions/{sid}/events?limit=500')['events']
        return initial,final,events

    def test_energy_roundtrip_export_cursor_rebuild_and_independent_formula(self):
        initial,final,events=self.run_energy()
        sid=final['id'];self.assertGreater(final['state']['trade_count'],0)
        trade=next(e for e in events if e['type']=='trade')
        end=trade['seq']
        export=self.ok(f'/api/v2/sessions/{sid}/export?format=json&until_seq={end}')
        self.assertEqual(export['session']['last_seq'],end)
        self.assertTrue(all(e['seq']<=end for e in export['events']))
        self.assertTrue(all(e['event_seq']<=end for e in export['series']))
        self.assertEqual(export['session']['state'],self.ok(f'/api/v2/sessions/{sid}?at_seq={end}')['state'])
        self.assertEqual(export['metrics_version'],'electricity_metrics_v1')
        from nego_v2 import replay_v2
        data,_=replay_v2.render(export,'csv')
        rows=list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'))))
        self.assertTrue(rows and all(r['quantity_quantum']=='0.1' for r in rows))
        self.assertIn('delivery_start',rows[0]);self.assertIn('energy_kwh',rows[0])
        from test_g12_energy import independent
        from decimal import Decimal
        for row in export['series']:
            oracle=independent(export['session']['config'],row['agent_id'],row['quota'],row['comp_paid'],row['comp_received'])
            self.assertEqual(Decimal(row['utility']),oracle['utility'])
        rebuilt=self.server.app.store.rebuild_samples(sid)
        self.assertEqual(rebuilt['metrics_version'],'electricity_metrics_v1')

    def test_private_projection_and_global_overview_same_cursor(self):
        initial,final,events=self.run_energy(3)
        sid=final['id'];token=self.agent_token(sid,'A')
        hidden=self.ok(f'/api/v2/sessions/{sid}',token=token)
        self.assertNotIn('provenance',hidden['config'])
        other=hidden['metrics']['agents']['B']
        self.assertIn('energy_kwh',other)
        for key in ('budget_cny','hard_min_energy','target_energy','max_energy','shortage_kwh'):
            self.assertNotIn(key,other)
        self.assertNotIn('shortage_kwh',hidden['metrics']['summary'])
        first=next(e for e in events if e['type']=='trade')
        overview=self.ok(f'/api/v2/sessions/{sid}/overview?at_seq={first["seq"]}')
        self.assertEqual(overview['visible_trade_count'],1)
        self.assertEqual(overview['cursor_seq'],first['seq'])
        own=self.ok(f'/api/v2/sessions/{sid}/overview?at_seq={first["seq"]}',token=token)
        self.assertEqual(own['scope'],'authorized_participating_trades')
        self.assertNotIn('hard_min_energy',next(a for a in own['allocations'] if a['id']=='B'))

    def test_candidate_rebuild_original_memory_settings_source_and_authorization(self):
        _,final,events=self.run_energy()
        sid=final['id']
        reply=next(e for e in events if e['type']=='reply_received' and e['actor_id']=='A')
        route=f'/api/v2/sessions/{sid}/evidence?event_seq={reply["seq"]}&cursor_seq={reply["seq"]}'
        result=self.ok(route)
        self.assertEqual(result['decisions'][0]['status'],'verified')
        self.assertEqual(result['decisions'][0]['candidate_hash'],reply['payload']['candidate_audit']['candidate_hash'])
        token=self.agent_token(sid,'B')
        status,_,_=self.request(route,token=token);self.assertEqual(status,403)
        old=deepcopy(reply);old['payload'].pop('decision_capsule')
        self.assertEqual(decision_evidence.rebuild(old,{'role':'observer'})['reason'],'missing_original_inputs')
        tampered=deepcopy(reply);tampered['payload']['decision_capsule']['memory_before']={'bad':'alteration'}
        self.assertEqual(decision_evidence.rebuild(tampered,{'role':'observer'})['reason'],'input_hash_mismatch')
        with patch.object(decision_evidence,'source_identity',return_value={'new':'source'}):
            self.assertEqual(decision_evidence.rebuild(reply,{'role':'observer'})['reason'],'source_version_mismatch')

    def test_preview_decimal_input_and_historical_baseline(self):
        _,final,events=self.run_energy()
        sid=final['id']
        result=self.ok(f'/api/v2/sessions/{sid}/preview',dict(buyer_id='A',seller_id='B',quantity_kwh='0.1',comp='0.01',cursor_seq=1))
        self.assertEqual(result['observed_state_version'],0)
        self.assertEqual(result['quantity_kwh'],'0.1')
        status,_,_=self.request(f'/api/v2/sessions/{sid}/preview',dict(buyer_id='A',seller_id='B',quantity_kwh='0.15',comp='0.01',cursor_seq=1))
        self.assertEqual(status,400)

    def test_unsubmitted_preview_cannot_probe_other_budget(self):
        config=preset('electricity',2)
        config['agents'][0]['budget_cny']='6.70'
        sid=self.ok('/api/v2/sessions',{'scenario':config})['id']
        token=self.agent_token(sid,'B')
        private=[]
        observer=[]
        for amount in ('0.10','0.11'):
            terms=dict(buyer_id='A',seller_id='B',quantity_kwh='1.0',comp=amount)
            observer.append(self.ok(f'/api/v2/sessions/{sid}/preview',terms))
            private.append(self.ok(f'/api/v2/sessions/{sid}/preview',terms,token=token))
        self.assertEqual([row['ok'] for row in observer],[True,False])
        for row in private:
            self.assertTrue(row['ok'])
            self.assertEqual(row['code'],'own_checks_passed')
            self.assertEqual(row['counterparty_status'],'unknown')
            self.assertEqual(row['settlement_status'],'not_submitted')
            self.assertEqual(row['preview_scope'],'own_and_public_constraints')
            self.assertEqual(set(row['before']),{'B'})
            self.assertEqual(row['violations'],[])
        self.assertEqual(self.ok(f'/api/v2/sessions/{sid}')['state']['trade_count'],0)

    def test_superseded_history_and_comparison_business_units(self):
        _,final,events=self.run_energy()
        sid=final['id']
        event=next(e for e in events if e['type']=='superseded')
        snap=self.ok(f'/api/v2/sessions/{sid}?at_seq={event["seq"]}')
        self.assertNotIn(event['offer_id'],snap['state']['offers'])
        from nego_v2.comparison import summary
        exported=self.ok(f'/api/v2/sessions/{sid}/export?format=json')
        result=summary(exported,include_opportunities=False)
        self.assertEqual(result['final_shortage'],final['metrics']['summary']['shortage_kwh'])
        self.assertEqual(result['final_shortage_kwh'],result['final_shortage'])
        self.assertEqual(result['final_shortage_quanta'],final['metrics']['summary']['shortage'])
        for key,value in dict(model_version='electricity_single_slot_v1',metrics_version='electricity_metrics_v1',
                              resource_unit='kWh',quantity_quantum='0.1').items():
            self.assertEqual(result[key],value)
        self.assertEqual(result['delivery_start'],final['config']['resource']['delivery_start'])

    def test_selected_candidate_and_action_tampering_are_unavailable(self):
        _,_,events=self.run_energy()
        reply=next(e for e in events if e['type']=='reply_received' and e['payload'].get('candidate_audit'))
        altered=deepcopy(reply)
        altered['payload']['candidate_audit']['candidate_id']='nonexistent-selection'
        self.assertEqual(decision_evidence.rebuild(altered,{'role':'observer'})['reason'],'selected_candidate_missing')
        altered=deepcopy(reply)
        altered['payload']['action']['action']='nonexistent-action'
        self.assertEqual(decision_evidence.rebuild(altered,{'role':'observer'})['reason'],'selected_action_mismatch')

    def test_nonfinite_supply_is_a_structured_intake_diagnostic(self):
        from nego_v2 import intake
        for value in ('NaN','Infinity','-Infinity'):
            with self.subTest(value=value):
                config=preset('electricity',2)
                config['resource']['total_supply']=value
                draft=intake.new_draft(config)
                self.assertTrue(any(row.get('blocking') and 'total_supply' in row.get('path','') for row in draft['diagnostics']))


if __name__=='__main__':unittest.main()
