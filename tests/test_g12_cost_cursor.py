"""Cost knowledge revisions stay behind their exact historical cursor."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nego_v2 import projections
from nego_v2 import replay_v2
from nego_v2 import storage_v2
from nego_v2.runtime_paths import RuntimePaths, isolated_temp_dir
from nego_v2.scenario import preset


class CostCursorTests(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory(prefix='g12-cost-cursor-',dir=isolated_temp_dir())
        self.addCleanup(self.folder.cleanup)
        self.store=storage_v2.Store(Path(self.folder.name)/'ledger.db',RuntimePaths.create())
        self.addCleanup(self.store.close)
        with patch.object(storage_v2,'now',return_value='2026-01-01T00:00:00.000000+00:00'):
            self.sid=self.store.create(preset('electricity',2))['id']
        self.row=dict(call_attempt_id='revised-fee',owner_kind='negotiation',owner_id='A',
                      started_at='2026-01-01T00:00:00.500000+00:00',
                      ended_at='2026-01-01T00:00:01.000000+00:00',result='success',
                      actual_output='response',total_tokens=15,cost_status='unknown',
                      amount=None,currency=None,cost_source=None,pricing_version=None,cost_reason='missing_price')

    def record(self,stamp,**changes):
        self.row.update(changes)
        with patch.object(storage_v2,'datetime') as clock:
            clock.now.return_value=datetime.fromisoformat(stamp)
            clock.fromisoformat.side_effect=datetime.fromisoformat
            self.store.record_call(self.sid,self.row)

    def at(self,stamp):
        return projections.calls_at(self.store.calls(self.sid),stamp)[0]

    def revision_sequence(self):
        self.record('2026-01-01T00:00:01.100100+00:00')
        self.record('2026-01-01T00:00:01.100400+00:00',cost_status='estimated',amount='0.020',
                    currency='USD',cost_source='price-v1',pricing_version='v1',cost_reason=None)
        self.record('2026-01-01T00:00:01.100800+00:00',cost_status='confirmed',amount='0.018',
                    cost_source='later-invoice',pricing_version=None)

    def test_unknown_estimate_confirmation_and_same_millisecond_are_separate(self):
        self.revision_sequence()
        before=self.at('2026-01-01T00:00:01.100000+00:00')
        self.assertEqual((before['cost_status'],before['amount']),('unknown',None))
        self.assertNotIn('later-invoice',json.dumps(before))
        unknown=self.at('2026-01-01T00:00:01.100300+00:00')
        self.assertEqual(unknown['cost_reason'],'missing_price')
        estimated=self.at('2026-01-01T00:00:01.100500+00:00')
        self.assertEqual((estimated['cost_status'],estimated['amount']),('estimated','0.020'))
        self.assertNotIn('later-invoice',json.dumps(estimated))
        self.assertEqual(estimated['cost_version'],2)
        confirmed=self.at('2026-01-01T00:00:01.100800+00:00')
        self.assertEqual((confirmed['cost_status'],confirmed['amount']),('confirmed','0.018'))
        self.assertEqual(confirmed['cost_version'],3)

    def test_provider_cannot_backdate_invoice_or_inject_history(self):
        self.record('2026-01-01T00:00:01.100400+00:00',cost_status='estimated',amount='0.020',currency='USD')
        self.record('2026-01-01T00:00:01.100800+00:00',cost_status='confirmed',amount='0.018',
                    cost_source='later-invoice',cost_updated_at='2020-01-01T00:00:00Z',
                    cost_version=-100,cost_history=[{'known_at':'2020-01-01T00:00:00Z','amount':'9'}])
        row=self.store.calls(self.sid)[0]
        self.assertEqual(row['cost_updated_at'],'2026-01-01T00:00:01.100800+00:00')
        self.assertEqual(len(row['cost_history']),1)
        self.assertEqual(self.at('2026-01-01T00:00:01.100500Z')['amount'],'0.020')

    def test_clock_regression_is_monotonic_and_identical_record_keeps_time(self):
        self.record('2026-01-01T00:00:01.100400+00:00',cost_status='estimated',amount='0.020',currency='USD')
        self.record('2026-01-01T00:00:01.100800+00:00')
        self.assertEqual(self.store.calls(self.sid)[0]['cost_version'],1)
        self.record('2026-01-01T00:00:01.100000+00:00',cost_status='confirmed',amount='0.018')
        self.assertEqual(self.store.calls(self.sid)[0]['cost_updated_at'],'2026-01-01T00:00:01.100401+00:00')
        self.assertEqual(self.at('2026-01-01T00:00:01.100400Z')['amount'],'0.020')

    def test_old_record_without_cost_knowledge_time_is_unknown(self):
        legacy={**self.row,'cost_status':'confirmed','amount':'0.018','currency':'USD','cost_source':'later-invoice',
                'cost_history':[{'cost_status':'estimated','amount':'0.020','cost_source':'old-price'}]}
        row=projections.calls_at([legacy],'2026-01-01T00:00:02Z')[0]
        self.assertEqual(row['cost_reason'],'cost_not_known_at_cursor')
        self.assertIsNone(row['amount'])
        self.assertIsNone(row['cost_source'])
        self.assertNotIn('cost_history',row)

    def test_pending_response_does_not_expose_future_cost_or_output(self):
        self.revision_sequence()
        row=self.at('2026-01-01T00:00:00.900000Z')
        self.assertEqual(row['result'],'requesting')
        for key in ('actual_output','total_tokens','amount','cost_source','pricing_version'):
            self.assertIsNone(row[key])
        self.assertNotIn('later-invoice',json.dumps(row))

    def test_export_and_offline_timeline_use_identical_cost_versions(self):
        self.revision_sequence()
        stamps=['2026-01-01T00:00:01.100000+00:00','2026-01-01T00:00:01.100300+00:00',
                '2026-01-01T00:00:01.100500+00:00','2026-01-01T00:00:01.100900+00:00']
        with self.store.transaction() as connection:
            seqs=[self.store._append(connection,self.sid,dict(type='passed',cycle=0,state_version=0,
                generation=0,timestamp=stamp,payload={'code':'audit_cursor'},visibility='public'))['seq'] for stamp in stamps]
        exported=replay_v2.collect(self.store,self.sid,{'role':'observer'})
        self.assertEqual(exported['cost_timeline_version'],'cost_known_at_v1')
        for seq,stamp in zip(seqs,stamps):
            with self.subTest(cursor=seq):
                historical=replay_v2.collect(self.store,self.sid,{'role':'observer'},seq)
                direct=self.at(stamp)
                self.assertEqual(historical['attempts'][0],direct)
                line=max((row for row in exported['cost_timeline'] if row['event_seq']<=seq),key=lambda row:row['event_seq'])
                self.assertEqual(line['summary'],historical['cost_summary'])
                self.assertEqual(line['by_owner'],historical['cost_summaries_by_owner'])
                if seq!=seqs[-1]:
                    self.assertNotIn('later-invoice',json.dumps(historical['attempts']))
        self.assertEqual(exported['cost_summary']['currencies']['USD']['confirmed'],'0.018')


if __name__=='__main__':unittest.main()
