"""Versioned protocol protection and the authoritative history cursor."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from nego_v2.engine_v2 import advance
from nego_v2.evaluation import initial_state, assert_invariants
from nego_v2.scenario import normalize,preset
from nego_v2.runtime_paths import RuntimePaths,isolated_temp_dir
from nego_v2.storage_v2 import Store
from nego_v2 import projections


def fixture():
    c=preset(count=2)
    c['protocol_version']='continuous_v2.1'
    c['run'].update(max_chain_messages=3,order_offset=1)
    return normalize(c)


class EnhancedProtocol(unittest.TestCase):
    def test_counter_identity_message_limit_and_accept_after_cap(self):
        c=fixture();s=initial_state(c)
        s,e=advance(c,s,{'A':{'action':'offer','to_id':'B','direction':'buy','qty':2,'comp':'6'}})
        oid=next(e['offer_id'] for e in e if e['type']=='offer')
        before=deepcopy(s['accounts'])
        blocked,ev=advance(c,s,{'B':{'action':'counter','offer_id':oid,'direction':'buy','qty':2,'comp':'6'}})
        self.assertTrue(any(x['payload'].get('code')=='counter_direction_reversal' for x in ev))
        self.assertEqual(blocked['accounts'],before)
        s,e=advance(c,s,{'B':{'action':'counter','offer_id':oid,'direction':'sell','qty':2,'comp':'8'}})
        self.assertTrue(any(x['type']=='superseded' and x['offer_id']==oid for x in e))
        oid=next(x['offer_id'] for x in e if x['type']=='counter')
        s,e=advance(c,s,{'A':{'action':'counter','offer_id':oid,'direction':'buy','qty':2,'comp':'6'}})
        oid=next(x['offer_id'] for x in e if x['type']=='counter')
        blocked,ev=advance(c,s,{'B':{'action':'counter','offer_id':oid,'direction':'sell','qty':2,'comp':'8'}})
        self.assertTrue(any(x['payload'].get('code')=='chain_message_limit' for x in ev))
        settled,ev=advance(c,s,{'B':{'action':'accept','offer_id':oid}})
        self.assertEqual([x['type'] for x in ev if x['type'] in ('accepted','trade')],['accepted','trade'])
        self.assertEqual(settled['trade_count'],1)
        assert_invariants(c,settled)

    def test_declared_offset_only_affects_new_protocol(self):
        c=fixture();s=initial_state(c)
        _,events=advance(c,s,{})
        self.assertEqual(events[-1]['payload']['order'],['B','A'])
        c['protocol_version']='continuous_v2'
        _,events=advance(c,s,{})
        self.assertEqual(events[-1]['payload']['order'],['A','B'])

    def test_bad_own_terms_remain_raw_and_cannot_change_accounts(self):
        c=fixture();s=initial_state(c)
        raw={'action':'offer','to_id':'B','direction':'buy','qty':2,'comp':'40'}
        result,events=advance(c,s,{'A':raw})
        self.assertEqual(result['accounts'],s['accounts'])
        self.assertEqual(next(e for e in events if e['type']=='action' and e['actor_id']=='A')['payload']['submitted']['comp'],'40')
        self.assertTrue(any(e['payload'].get('code')=='own_constraint' for e in events))
        self.assertFalse(any(e['type']=='offer' for e in events))

    def test_history_initial_counter_and_trade_are_distinct(self):
        with tempfile.TemporaryDirectory(dir=isolated_temp_dir()) as folder:
            store=Store(Path(folder)/'history.db',RuntimePaths.create())
            try:
                c=fixture();row=store.create(c);sid=row['id']
                store.command(sid,{'type':'start','command_id':'start'})
                s=store.get(sid)['state']
                s1,e=advance(c,s,{'A':{'action':'offer','to_id':'B','direction':'buy','qty':2,'comp':'6'}})
                store.commit_cycle(sid,s,s1,e,'first')
                offer=next(x for x in store.events(sid)['events'] if x['type']=='offer')
                s2,e=advance(c,s1,{'B':{'action':'accept','offer_id':offer['offer_id']}})
                store.commit_cycle(sid,s1,s2,e,'second')
                old=store.get(sid,offer['seq'])
                self.assertEqual(old['state']['accounts'],s['accounts'])
                self.assertEqual(old['initial_seq'],1)
                self.assertEqual(store.get(sid,1)['snapshot_kind'],'initial')
                chain=store.events(sid,negotiation_id=offer['payload']['negotiation_id'],until=offer['seq'])
                self.assertEqual([v['type'] for v in chain['events']],['offer'])
                self.assertTrue(all(x['seq']<=offer['seq'] for x in store.relations(sid,'A',offer['seq'])['events']))
                self.assertTrue(all(x['event_seq']<=offer['seq'] for x in store.series(sid,'A',until=offer['seq'])['points']))
                self.assertEqual(store.get(sid)['state']['trade_count'],1)
            finally:store.close()

    def test_nested_reservation_is_atomic_with_parent_rollback(self):
        with tempfile.TemporaryDirectory(dir=isolated_temp_dir()) as folder:
            store=Store(Path(folder)/'nested.db',RuntimePaths.create())
            try:
                with self.assertRaises(RuntimeError):
                    with store.transaction() as c:
                        with store.transaction() as nested:
                            nested.execute("INSERT INTO v2_runtime VALUES('reservation',1)")
                        raise RuntimeError('injected parent failure')
                self.assertEqual(store.conn.execute('SELECT count(*) FROM v2_runtime').fetchone()[0],0)
            finally:store.close()

    def test_cost_cursor_does_not_reveal_later_response(self):
        row={'started_at':'2026-01-01T00:00:01Z','ended_at':'2026-01-01T00:00:03Z',
             'actual_output':'future','amount':'9','cost_status':'confirmed','total_tokens':25}
        view=projections.calls_at([row],'2026-01-01T00:00:02Z')[0]
        self.assertEqual(view['result'],'requesting');self.assertIsNone(view['actual_output'])
        self.assertIsNone(view['amount']);self.assertIsNone(view['total_tokens'])
        self.assertEqual(projections.calls_at([row],'2026-01-01T00:00:00Z'),[])

if __name__=='__main__':unittest.main()
