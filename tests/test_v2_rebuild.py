"""The sample cache can be removed/rebuilt without changing committed authority."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from nego_v2.replay_v2 import collect, render
from nego_v2.runtime_paths import RuntimePaths, isolated_temp_dir
from nego_v2.scenario import preset
from nego_v2.session import SessionService
from nego_v2.storage_v2 import Store, Conflict, dumps
from tools.recompute_export import verify


class RebuildTests(unittest.TestCase):
    def setUp(self):
        self.paths=RuntimePaths.create()
        self.folder=tempfile.TemporaryDirectory(prefix='rebuild-series-',dir=isolated_temp_dir())
        self.addCleanup(self.folder.cleanup)
        self.path=Path(self.folder.name)/'series.db'
        self.store=Store(self.path,self.paths)
        self.service=SessionService(self.store)
        self.addCleanup(self.store.close)
        self.addCleanup(self.service.close)
        config=preset('cut_85')
        for a in config['agents']:
            a['policy']={'kind':'manual'}
        next(a for a in config['agents'] if a['id']=='D')['policy']={'kind':'scripted','actions':{'1':{'action':'offer','to_id':'C','direction':'sell','qty':2,'comp':'8'}}}
        next(a for a in config['agents'] if a['id']=='C')['policy']={'kind':'scripted','actions':{'2':{'action':'accept','offer_from':'D'}}}
        config['run']['cycle_limit']=5
        self.sid=self.service.create(config)['id']
        self.store.command(self.sid,{'type':'start','command_id':'start'})
        for _ in range(5):
            self.service.run_cycle(self.sid)

    def samples(self):
        return [row[0] for row in self.store.conn.execute('SELECT data FROM v2_samples WHERE session_id=? ORDER BY agent_id,seq',(self.sid,))]

    def fingerprint(self,rows):
        return hashlib.sha256(('\n'.join(rows)+'\n').encode()).hexdigest()

    def authority(self):
        result={}
        for table in ('v2_sessions','v2_events','v2_boundaries','v2_actions','v2_calls','v2_commands'):
            result[table]=[tuple(row) for row in self.store.conn.execute('SELECT * FROM '+table+' ORDER BY rowid')]
        return result

    def test_missing_samples_restore_original_fingerprint_and_repeat(self):
        original=self.samples()
        authority=self.authority()
        with self.store.transaction() as c:
            c.execute('DELETE FROM v2_samples WHERE session_id=? AND agent_id=?',(self.sid,'C'))
            c.execute('DELETE FROM v2_samples WHERE session_id=? AND cycle=3',(self.sid,))
        report=self.store.rebuild_samples(self.sid)
        self.assertEqual(report['samples_sha256'],self.fingerprint(original))
        self.assertEqual(self.samples(),original)
        self.assertEqual(self.authority(),authority)
        second=self.store.rebuild_samples(self.sid)
        self.assertEqual(second['samples_sha256'],report['samples_sha256'])
        self.assertEqual(self.samples(),original)
        self.assertEqual(self.authority(),authority)
        exported=json.loads(render(collect(self.store,self.sid,{'role':'observer'}),'json')[0])
        independently=verify(exported)
        self.assertTrue(independently['verified'])
        self.assertEqual((independently['cycles'],independently['trades']),(5,1))

    def test_failure_during_rebuild_restores_preexisting_partial_cache(self):
        with self.store.transaction() as c:
            c.execute('DELETE FROM v2_samples WHERE session_id=? AND cycle=2',(self.sid,))
        partial=self.samples()
        authority=self.authority()

        def fault(stage,index):
            if stage=='rebuild_event' and index>20:
                raise sqlite3.OperationalError('injected rebuild failure')

        self.store.fault=fault
        with self.assertRaises(sqlite3.OperationalError):
            self.store.rebuild_samples(self.sid)
        self.store.fault=None
        self.assertEqual(self.samples(),partial)
        self.assertEqual(self.authority(),authority)

    def test_inconsistent_trade_and_unknown_event_refuse_rebuild(self):
        original=self.samples()
        row=self.store.conn.execute("SELECT seq,data FROM v2_events WHERE session_id=? AND type='trade'",(self.sid,)).fetchone()
        event=json.loads(row['data'])
        event['payload']['before']['C']['bill']='999.00'
        with self.store.transaction() as c:
            c.execute('UPDATE v2_events SET data=? WHERE session_id=? AND seq=?',(dumps(event),self.sid,row['seq']))
        with self.assertRaisesRegex(Conflict,'trade_values_inconsistent'):
            self.store.rebuild_samples(self.sid)
        self.assertEqual(self.samples(),original)
        with self.store.transaction() as c:
            c.execute('UPDATE v2_events SET data=? WHERE session_id=? AND seq=?',(row['data'],self.sid,row['seq']))
        self.store.note(self.sid,'unknown_future_account_change',{'quota':5})
        with self.assertRaisesRegex(Conflict,'event_sequence_or_type'):
            self.store.rebuild_samples(self.sid)
        self.assertEqual(self.samples(),original)

    def test_final_account_or_boundary_corruption_refuses_without_cache_changes(self):
        original=self.samples()
        row=self.store.conn.execute('SELECT state FROM v2_sessions WHERE id=?',(self.sid,)).fetchone()
        state=json.loads(row[0]);state['accounts']['C']['quota']+=1
        with self.store.transaction() as c:
            c.execute('UPDATE v2_sessions SET state=? WHERE id=?',(dumps(state),self.sid))
        with self.assertRaisesRegex(Conflict,'authoritative_state_inconsistent'):
            self.store.rebuild_samples(self.sid)
        self.assertEqual(self.samples(),original)
        with self.store.transaction() as c:
            c.execute('UPDATE v2_sessions SET state=? WHERE id=?',(row[0],self.sid))
            c.execute('DELETE FROM v2_boundaries WHERE session_id=? AND seq=(SELECT min(seq) FROM v2_boundaries WHERE session_id=? AND seq>1)',(self.sid,self.sid))
        with self.assertRaisesRegex(Conflict,'missing_commit_boundary'):
            self.store.rebuild_samples(self.sid)
        self.assertEqual(self.samples(),original)

    def test_cli_requires_exclusive_writer_then_backs_up_and_rebuilds(self):
        root=Path(__file__).resolve().parent.parent
        report=Path(self.folder.name)/'rebuild-report.json'
        command=[sys.executable,'-B','tools/rebuild_series.py','--db',str(self.path),'--session-id',self.sid,'--report',str(report)]
        busy=subprocess.run(command,cwd=root,capture_output=True,timeout=15)
        self.assertNotEqual(busy.returncode,0)
        self.assertFalse(report.exists())
        original=self.fingerprint(self.samples())
        with self.store.transaction() as c:
            c.execute('DELETE FROM v2_samples WHERE session_id=?',(self.sid,))
        self.service.close();self.store.close()
        completed=subprocess.run(command,cwd=root,capture_output=True,timeout=15)
        self.assertEqual(completed.returncode,0,completed.stderr.decode('utf-8',errors='replace'))
        result=json.loads(report.read_text(encoding='utf-8'))
        self.assertEqual(result['samples_sha256'],original)
        self.assertTrue(Path(result['backup']).is_file())


if __name__=='__main__':
    unittest.main()
