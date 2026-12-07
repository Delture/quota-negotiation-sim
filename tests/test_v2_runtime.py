"""Persistent shared-runtime tests; UI and desktop interaction need separate evidence."""
from copy import deepcopy
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from uuid import uuid4

from nego_v2.evaluation import assert_invariants
from nego_v2.model_gateway import summarize_costs
from nego_v2.policies import agent_view
from nego_v2.runtime_paths import RuntimePaths, isolated_temp_dir
from nego_v2.scenario import preset
from nego_v2.session import SessionService
from nego_v2.storage_v2 import Store, Conflict
from test_v2_intake_model import fake_gateway, response


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="v2-runtime-", dir=isolated_temp_dir())
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "ledger.db"
        self.paths = RuntimePaths.create()
        self.store = Store(self.path, self.paths)
        self.service = SessionService(self.store)
        self.addCleanup(lambda: self.store.close())
        self.addCleanup(lambda: self.service.close())

    def new(self, name="cut_85", count=None, kind="manual", scripts=None, limit=None):
        config = preset(name, count=count)
        config["run"].update(interval_ms=0, cycle_limit=limit)
        for agent in config["agents"]:
            agent["policy"] = {"kind": "scripted", "actions": (scripts or {}).get(agent["id"], {})} if scripts else {"kind": kind}
        return self.service.create(config)

    def command(self, sid, kind, **fields):
        return self.service.command(sid, {"command_id": uuid4().hex, "type": kind, **fields})

    def sync_start(self, sid):
        return self.store.command(sid, {"command_id": uuid4().hex, "type": "start"})

    def run_cycles(self, sid, count):
        self.sync_start(sid)
        for _ in range(count):
            result = self.service.run_cycle(sid)
        return result

    def wait(self, sid, predicate, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.store.get(sid)
            if predicate(result):
                return result
            if result["status"] == "failed":
                self.fail(result["reason"])
            time.sleep(0.005)
        self.fail(f"session timeout: {self.store.get(sid)['status']}")

    def events(self, sid):
        result, cursor = [], 0
        while True:
            page = self.store.events(sid, after=cursor, limit=100)
            result.extend(page["events"])
            cursor = page["next_cursor"]
            if not page["has_more"]:
                return result

    def test_initial_three_no_trade_cycles_and_progress_do_not_change_ledger(self):
        created = self.new()
        sid = created["id"]
        before = created["metrics"]
        progress = self.store.progress(sid, "request_started", {"stage": "waiting"}, actor="A", attempt="unfinished")
        at_progress = self.store.get(sid, at_seq=progress["seq"])
        self.assertEqual(at_progress["state"]["cycle"], 0)
        self.assertEqual(at_progress["metrics"], before)
        result = self.run_cycles(sid, 3)
        self.assertEqual(result["metrics"]["agents"], before["agents"])
        for aid in result["state"]["accounts"]:
            points = self.store.series(sid, aid)["points"]
            self.assertEqual([point["cycle"] for point in points], [0, 1, 2, 3])
            self.assertEqual([point["sample_kind"] for point in points], ["initial"] + ["cycle_end"] * 3)
            self.assertEqual(len({(point["quota"], point["bill"], point["utility"]) for point in points}), 1)
        self.assertEqual(self.store.calls(sid), [])

    def test_fixed_trade_history_and_two_commits_same_cycle(self):
        scripts = {"D": {"1": {"action": "offer", "to_id": "C", "direction": "sell", "qty": 2, "comp": "8"}},
                   "C": {"2": {"action": "accept", "offer_from": "D"}},
                   "E": {"1": {"action": "offer", "to_id": "A", "direction": "sell", "qty": 2, "comp": "8"}},
                   "A": {"2": {"action": "accept", "offer_from": "E"}}}
        sid = self.new(scripts=scripts)["id"]
        result = self.run_cycles(sid, 2)
        trades = [event for event in self.events(sid) if event["type"] == "trade"]
        self.assertEqual(len(trades), 2)
        trade = next(event for event in trades if event["payload"]["buyer_id"] == "C")
        payload = trade["payload"]
        self.assertEqual(payload["delta_utility"], {"C": "10.00", "D": "6.00"})
        self.assertEqual([payload["before"]["C"][key] for key in ("quota", "base_charge", "net_transfer", "bill", "utility")], [17, "34.00", "0.00", "34.00", "115.00"])
        self.assertEqual([payload["after"]["C"][key] for key in ("quota", "base_charge", "net_transfer", "bill", "utility")], [19, "38.00", "8.00", "46.00", "125.00"])
        self.assertEqual([payload["after"]["D"][key] for key in ("quota", "base_charge", "net_transfer", "bill", "utility")], [15, "30.00", "-8.00", "22.00", "79.00"])
        first = self.store.get(sid, at_seq=trades[0]["seq"])
        self.assertEqual(first["state"]["trade_count"], 1)
        self.assertEqual(result["state"]["trade_count"], 2)
        points = self.store.series(sid, "C", granularity="event")["points"]
        after = next(point for point in points if point["sample_kind"] == "event_after")
        self.assertEqual(after["event_seq"], trade["seq"])
        self.assertEqual(after["utility"], "125.00")
        assert_invariants(result["config"], result["state"])

    def test_budget_block_48_56_retains_all_metrics(self):
        config = preset("tight_budget_100")
        for agent in config["agents"]:
            agent["policy"] = {"kind": "manual"}
            if agent["id"] == "B":
                agent["initial_quota"] = 24
                agent["policy"] = {"kind": "scripted", "actions": {"2": {"action": "accept", "offer_from": "D"}}}
            elif agent["id"] == "E":
                agent["initial_quota"] = 16
            elif agent["id"] == "D":
                agent["policy"] = {"kind": "scripted", "actions": {"1": {"action": "offer", "to_id": "B", "direction": "sell", "qty": 1, "comp": "6"}}}
        initial = self.service.create(config)
        sid = initial["id"]
        result = self.run_cycles(sid, 2)
        block = next(event for event in self.events(sid) if event["type"] == "blocked" and event["payload"]["code"] == "budget_exceeded")
        evaluation = block["payload"]["evaluation"]
        self.assertEqual(evaluation["before"]["B"]["bill"], "48.00")
        self.assertEqual(evaluation["after"]["B"]["bill"], "56.00")
        self.assertEqual(evaluation["after"]["B"]["budget_headroom"], "-8.00")
        self.assertEqual(initial["metrics"]["agents"], result["metrics"]["agents"])
        self.assertFalse(any(event["type"] == "trade" for event in self.events(sid)))
        self.assertFalse(any(point["sample_kind"] == "event_after" for point in self.store.series(sid, "B", granularity="event")["points"]))

    def test_compensation_in_and_out_separately_and_no_period_sum(self):
        scripts = {"E": {"1": {"action": "offer", "to_id": "C", "direction": "sell", "qty": 2, "comp": "8"}},
                   "C": {"2": {"action": "accept", "offer_from": "E"}, "3": {"action": "offer", "to_id": "A", "direction": "sell", "qty": 1, "comp": "5"}},
                   "A": {"4": {"action": "accept", "offer_from": "C"}}}
        sid = self.new("normal_100", scripts=scripts)["id"]
        result = self.run_cycles(sid, 7)
        row = result["metrics"]["agents"]["C"]
        self.assertEqual([row[key] for key in ("comp_paid", "comp_received", "net_transfer")], ["8.00", "5.00", "3.00"])
        self.assertEqual(result["metrics"]["summary"]["net_transfer"], "0.00")
        points = self.store.series(sid, "C")["points"]
        self.assertEqual([(point["bill"], point["utility"]) for point in points[4:]], [(row["bill"], row["utility"])] * 4)
        self.assertTrue(all(Decimal(a["utility"]) <= Decimal(b["utility"]) for a, b in zip(points, points[1:])))

    def test_atomic_fault_rolls_back_candidate_events_actions_samples_and_retries_once(self):
        scripts = {"D": {"1": {"action": "offer", "to_id": "C", "direction": "sell", "qty": 2, "comp": "8"}},
                   "C": {"2": {"action": "accept", "offer_from": "D"}}}
        sid = self.new(scripts=scripts)["id"]
        self.run_cycles(sid, 1)
        before = self.store.get(sid)
        samples = self.store.series(sid, "C", granularity="event")["points"]

        def fault(stage, index):
            if stage == "event" and index >= 3:
                raise sqlite3.OperationalError("database or disk is full [injected]")

        self.store.fault = fault
        with self.assertRaises(sqlite3.OperationalError):
            self.service.run_cycle(sid)
        self.store.fault = None
        failed = self.store.get(sid)
        self.assertEqual(failed["state"], before["state"])
        self.assertEqual(self.store.series(sid, "C", granularity="event")["points"], samples)
        self.assertFalse(any(event["type"] == "trade" for event in self.events(sid)))
        result = self.service.run_cycle(sid)
        self.assertEqual(result["state"]["trade_count"], 1)
        self.assertEqual(len([event for event in self.events(sid) if event["type"] == "trade"]), 1)
        seqs = [event["seq"] for event in self.events(sid)]
        self.assertEqual(seqs, list(range(1, result["last_seq"] + 1)))
        with self.store.lock:
            self.assertEqual(self.store.conn.execute("SELECT count(*) FROM v2_actions WHERE session_id=? AND cycle=2 AND committed=1", (sid,)).fetchone()[0], 5)

    def test_command_and_action_idempotency_payload_conflicts_and_one_actor_action(self):
        sid = self.new(count=2)["id"]
        command = {"command_id": "command-one", "type": "start", "expected_version": 0}
        first = self.store.command(sid, command)
        self.assertEqual(self.store.command(sid, command), first)
        with self.assertRaises(Conflict):
            self.store.command(sid, {**command, "type": "step"})
        action = {"action_id": "action-one", "actor_id": "A", "cycle": 1, "generation": 0,
                  "action": {"action": "pass", "reason": "manual wait"}}
        self.assertEqual(self.service.submit_action(sid, action)["status"], "queued")
        self.assertEqual(self.service.submit_action(sid, action)["status"], "already_recorded")
        with self.assertRaises(Conflict):
            self.service.submit_action(sid, {**action, "action_id": "another-id"})
        self.service.run_cycle(sid)
        self.assertEqual(self.service.submit_action(sid, action)["status"], "already_recorded")
        with self.assertRaises(Conflict):
            self.service.submit_action(sid, {**action, "action": {"action": "pass", "reason": "changed"}})
        with self.assertRaises(Conflict):
            self.service.submit_action(sid, {**action, "action_id": "new-but-stale"})

    def test_cross_process_single_writer_and_reopen_after_close(self):
        code = "from nego_v2.storage_v2 import Store,Conflict\nfrom pathlib import Path\nimport sys\ntry:\n Store(Path(sys.argv[1]))\nexcept Conflict:\n print('database_busy')\nelse:\n raise SystemExit('unexpected writer')"
        result = subprocess.run([sys.executable, "-B", "-c", code, str(self.path)], capture_output=True, text=True,
                                cwd=Path(__file__).resolve().parent.parent, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("database_busy", result.stdout)
        self.service.close()
        self.store.close()
        self.store = Store(self.path, self.paths)
        self.service = SessionService(self.store)

    def test_restart_interrupted_and_deterministic_resume_backup(self):
        sid = self.new(count=2, kind="rule")["id"]
        self.run_cycles(sid, 3)
        before = self.store.get(sid)
        self.store.record_call(sid, {"call_attempt_id": "pending-call", "owner_kind": "negotiation", "owner_id": "A", "result": "requesting", "ended_at": None})
        backup = Path(self.folder.name) / "consistent-backup.db"
        self.store.backup(backup)
        control = self.service.run_cycle(sid)
        with StoreContext(backup, self.paths) as restored:
            interrupted = restored.get(sid)
            self.assertEqual(interrupted["status"], "interrupted")
            self.assertEqual(interrupted["state"]["accounts"], before["state"]["accounts"])
            self.assertEqual(interrupted["state"]["generation"], before["state"]["generation"] + 1)
            self.assertEqual(restored.calls(sid)[0]["result"], "interrupted")
            self.assertIsNone(restored.calls(sid)[0]["amount"])
            service = SessionService(restored)
            try:
                restored.command(sid, {"type": "resume", "command_id": "resume"})
                resumed = service.run_cycle(sid)
                self.assertEqual(resumed["state"]["accounts"], control["state"]["accounts"])
                self.assertEqual(resumed["metrics"]["agents"], control["metrics"]["agents"])
            finally:
                service.close()

    def test_pagination_scanned_cursor_and_bounded_long_history(self):
        sid = self.new(count=2)["id"]
        self.run_cycles(sid, 35)
        page = self.store.events(sid, after=0, limit=7, negotiation_id="unknown-chain")
        self.assertEqual(page["events"], [])
        self.assertEqual(page["next_cursor"], self.store.get(sid)['last_seq'])
        self.assertFalse(page["has_more"])
        self.assertLessEqual(len(self.store.events(sid, limit=9999)["events"]), 500)
        first = self.store.series(sid, "A", limit=5)
        second = self.store.series(sid, "A", after=first["next_cursor"], limit=5)
        self.assertEqual([p["cycle"] for p in first["points"] + second["points"]], list(range(10)))
        tail = self.store.series(sid, "A", tail=4)["points"]
        self.assertEqual([p["cycle"] for p in tail], [32, 33, 34, 35])

    def test_rules_mock_two_five_eight_cross_five_and_late_scripted_trade(self):
        for kind in ("rule", "mock"):
            for count in (2, 5, 8):
                with self.subTest(kind=kind, count=count):
                    sid = self.new(count=count, kind=kind)["id"]
                    result = self.run_cycles(sid, 8)
                    self.assertEqual(result["state"]["cycle"], 8)
                    self.assertEqual(len(result["state"]["accounts"]), count)
                    assert_invariants(result["config"], result["state"])
                    self.assertEqual(self.store.calls(sid), [])
        scripts = {"D": {"7": {"action": "offer", "to_id": "C", "direction": "sell", "qty": 2, "comp": "8"}},
                   "C": {"8": {"action": "accept", "offer_from": "D"}}}
        sid = self.new(scripts=scripts)["id"]
        result = self.run_cycles(sid, 8)
        self.assertEqual(result["state"]["trade_count"], 1)
        self.assertEqual(next(e for e in self.events(sid) if e["type"] == "trade")["cycle"], 8)

    def test_pause_step_resume_stop_and_two_sessions_isolation(self):
        config = preset(count=2)
        config["run"].update(interval_ms=10, cycle_limit=None)
        one, two = self.service.create(config)["id"], self.service.create(config)["id"]
        self.command(one, "start")
        self.command(two, "start")
        self.wait(one, lambda row: row["state"]["cycle"] >= 6)
        self.command(one, "pause")
        paused = self.wait(one, lambda row: row["status"] == "paused")
        for _ in range(3):
            cycle = paused["state"]["cycle"]
            self.command(one, "step")
            paused = self.wait(one, lambda row: row["status"] == "paused" and row["state"]["cycle"] > cycle)
            self.assertEqual(paused["state"]["cycle"], cycle + 1)
        self.command(one, "resume")
        self.wait(one, lambda row: row["state"]["cycle"] > paused["state"]["cycle"])
        self.command(one, "stop")
        stopped = self.store.get(one)
        self.assertEqual(stopped["status"], "cancelled")
        cycle_two = self.store.get(two)["state"]["cycle"]
        self.wait(two, lambda row: row["state"]["cycle"] > cycle_two)
        self.assertEqual(self.store.get(one)["state"]["cycle"], stopped["state"]["cycle"])
        self.command(two, "stop")

    def test_frozen_agent_view_never_contains_other_private_parameters(self):
        snap = self.new()
        view = agent_view(snap["config"], snap["state"], "C")
        self.assertEqual(view["private"]["id"], "C")
        self.assertNotIn("agents", view["public"])
        self.assertNotIn("B", view["public"])  # budget is private, public quotas remain allowed
        self.assertEqual(set(view["public"]["quotas"]), set("ABCDE"))

    def test_model_attempts_survive_commit_failure_and_retry(self):
        with fake_gateway([(200, response(), 0)]) as (settings, requests, _):
            connection = self.service.connect(settings)["connection_id"]
            config = preset(count=2)
            for agent in config["agents"]:
                agent["policy"] = {"kind": "model", "connection_id": connection}
            sid = self.service.create(config)["id"]
            self.sync_start(sid)
            before = self.store.get(sid)["state"]
            self.store.fault = lambda stage, index: (_ for _ in ()).throw(sqlite3.OperationalError("injected full")) if stage == "before_commit" else None
            with self.assertRaises(sqlite3.OperationalError):
                self.service.run_cycle(sid)
            self.store.fault = None
            self.assertEqual(self.store.get(sid)["state"], before)
            calls = self.store.calls(sid)
            self.assertEqual(len(calls), 2)
            self.assertTrue(all(row["result"] == "success" and row["cost_status"] == "unknown" for row in calls))
            self.service.run_cycle(sid)
            self.assertEqual(len(self.store.calls(sid)), 4)
            self.assertEqual(len(requests), 4)
            self.assertEqual(self.store.get(sid)["state"]["cycle"], 1)
            self.assertEqual(summarize_costs(self.store.calls(sid))["unknown_attempts"], 4)

    def test_cancelled_model_cycle_retains_calls_and_discards_late_ledger(self):
        with fake_gateway([(200, response(), 0.25)]) as (settings, requests, arrived):
            connection = self.service.connect(settings)["connection_id"]
            config = preset(count=2)
            config["run"]["concurrency"] = 1
            for agent in config["agents"]:
                agent["policy"] = {"kind": "model", "connection_id": connection}
            initial = self.service.create(config)
            sid = initial["id"]
            self.command(sid, "start")
            self.assertTrue(arrived.wait(2))
            self.command(sid, "stop")
            self.service.close()
            final = self.store.get(sid)
            self.assertEqual(final["state"]["accounts"], initial["state"]["accounts"])
            self.assertEqual(final["state"]["cycle"], 0)
            self.assertEqual(final["status"], "cancelled")
            calls = self.store.calls(sid)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["result"], "cancelled")
            self.assertEqual(len(self.store.series(sid, "A")["points"]), 1)

    def test_legacy_database_migration_backup_and_repeat(self):
        path = Path(self.folder.name) / "legacy.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE runs(id INTEGER PRIMARY KEY, metadata TEXT)")
            conn.execute("INSERT INTO runs VALUES(1,?)", ('{"mode":"rule","comp":0.5}',))
        with StoreContext(path, self.paths) as store:
            self.assertEqual(store.conn.execute("SELECT metadata FROM runs").fetchone()[0], '{"mode":"rule","comp":0.5}')
            self.assertEqual(store.conn.execute("PRAGMA user_version").fetchone()[0], 3)
        backups = list(path.parent.glob("backup-before-v3-*.db"))
        self.assertEqual(len(backups), 1)
        with StoreContext(path, self.paths) as store:
            self.assertEqual(store.conn.execute("SELECT count(*) FROM runs").fetchone()[0], 1)
        self.assertEqual(list(path.parent.glob("backup-before-v3-*.db")), backups)

    def test_failed_newer_schema_open_releases_owner_lock(self):
        path = Path(self.folder.name) / "future-schema.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("PRAGMA user_version=99")
        for _ in range(2):
            with self.assertRaises(Conflict) as caught:
                Store(path, self.paths)
            self.assertIn("database_newer_than_application", str(caught.exception))
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("PRAGMA user_version=0")
        with StoreContext(path, self.paths) as store:
            self.assertEqual(store.conn.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_cost_confirmation_replaces_estimate_without_double_count_and_keeps_source(self):
        sid = self.new(count=2)["id"]
        record = {"call_attempt_id": "fee-revision", "owner_kind": "negotiation", "owner_id": "A", "result": "success",
                  "started_at": "start", "ended_at": "end", "cost_status": "estimated", "amount": "0.02", "currency": "USD",
                  "cost_source": "test-price-v1", "pricing_version": "v1"}
        self.store.record_call(sid, record)
        self.store.record_call(sid, {**record, "cost_status": "confirmed", "amount": "0.018", "cost_source": "invoice-1"})
        calls = self.store.calls(sid)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["cost_history"][0]["cost_source"], "test-price-v1")
        self.assertEqual(summarize_costs(calls)["currencies"]["USD"], {"confirmed": "0.018", "estimated": "0"})
        with self.assertRaises(Conflict):
            self.store.record_call(sid, {**record, "owner_id": "B"})

    def test_stop_generation_in_historical_cursor_and_late_commit_rejection(self):
        from nego_v2.engine_v2 import advance
        sid = self.new(count=2)["id"]
        self.sync_start(sid)
        previous = self.store.get(sid)
        candidate, events = advance(previous["config"], previous["state"], {})
        stopped = self.store.command(sid, {"command_id": "stop", "type": "stop"})
        at_stop = self.store.get(sid, at_seq=stopped["event_seq"])
        self.assertEqual(at_stop["state"]["generation"], 1)
        with self.assertRaises(Conflict):
            self.store.commit_cycle(sid, previous["state"], candidate, events, "late-candidate")
        self.assertEqual(self.store.get(sid)["state"]["cycle"], 0)

    def model_config(self, settings, count=2, **limits):
        connection=self.service.connect(settings)['connection_id']
        config=preset(count=count)
        config['run'].update(interval_ms=0,concurrency=count,**limits)
        for agent in config['agents']:
            agent['policy']={'kind':'model','connection_id':connection}
        return config

    def test_run_call_limit_exact_under_concurrency_and_zero_limit(self):
        with fake_gateway([(200,response(),0.03)]) as (settings,requests,_):
            config=self.model_config(settings,count=8,max_calls=3)
            sid=self.service.create(config)['id']
            self.command(sid,'start')
            stopped=self.wait(sid,lambda r:r['status']=='completed')
            self.assertEqual(stopped['reason'],'max_calls')
            self.assertEqual(len(requests),3)
            self.assertEqual(len(self.store.calls(sid)),3)
            self.assertEqual(stopped['state']['cycle'],0)  # partial decision round never becomes ledger
            self.assertTrue(any(e['type']=='completed' and e['payload']['reason']=='max_calls' for e in self.events(sid)))
            zero=self.model_config(settings,count=2,max_calls=0)
            zero_id=self.service.create(zero)['id']
            self.command(zero_id,'start')
            stopped=self.wait(zero_id,lambda r:r['status']=='completed')
            self.assertEqual(stopped['reason'],'max_calls')
            self.assertEqual(self.store.calls(zero_id),[])
            self.assertEqual(len(requests),3)

    def test_run_retry_reservation_and_complete_cycle_at_exact_call_limit(self):
        with fake_gateway([(429,{'error':'busy'},0),(200,response(),0)]) as (settings,requests,_):
            config=self.model_config({**settings,'retries':2},count=1,max_calls=1)
            sid=self.service.create(config)['id']
            self.command(sid,'start')
            stopped=self.wait(sid,lambda r:r['status']=='completed')
            self.assertEqual(stopped['reason'],'max_calls')
            self.assertEqual(len(requests),1)
            self.assertEqual(self.store.calls(sid)[0]['code'],'rate_limited')
            self.assertEqual(stopped['state']['cycle'],0)
        with fake_gateway([(200,response(),0)]) as (settings,requests,_):
            config=self.model_config(settings,count=2,max_calls=2)
            sid=self.service.create(config)['id']
            self.command(sid,'start')
            stopped=self.wait(sid,lambda r:r['status']=='completed')
            self.assertEqual(stopped['state']['cycle'],1)
            self.assertEqual(stopped['reason'],'max_calls')
            self.assertEqual(len(requests),2)
            self.assertEqual(len(self.store.series(sid,'A')['points']),2)

    def test_reported_cost_limit_unknown_cost_and_currency_are_explicit(self):
        cases=[(response(cost={'amount':'0.02','currency':'USD','source':'fake-invoice'}),'model_cost_limit'),
               (response(usage=False),'model_cost_unknown'),
               (response(cost={'amount':'1','currency':'EUR','source':'fake-invoice'}),'model_cost_unknown')]
        for payload,reason in cases:
            with self.subTest(reason=reason),fake_gateway([(200,payload,0.01)]) as (settings,requests,_):
                config=self.model_config(settings,count=5,model_cost_limit={'amount':'0.01','currency':'USD'})
                sid=self.service.create(config)['id']
                self.command(sid,'start')
                stopped=self.wait(sid,lambda r:r['status']=='completed')
                self.assertEqual(stopped['reason'],reason)
                self.assertEqual(len(requests),1)
                event=next(e for e in self.events(sid) if e['type']=='completed')
                self.assertIn('last_request_may_exceed',event['payload']['budget_semantics'])
                self.assertEqual(event['payload']['cost_coverage'],'partial' if reason=='model_cost_unknown' else 'complete')

    def test_duration_counts_active_time_across_steps_not_paused_time(self):
        config=preset(count=2)
        config['run'].update(interval_ms=0,max_duration_s=1)
        for agent in config['agents']:
            agent['policy']={'kind':'manual'}
        sid=self.service.create(config)['id']
        self.command(sid,'step')
        self.wait(sid,lambda r:r['status']=='paused')
        self.service.close()
        elapsed=self.store.active_seconds(sid)
        time.sleep(0.03)
        self.assertEqual(self.store.active_seconds(sid),elapsed)
        self.service=SessionService(self.store)
        self.store.active_seconds(sid,add=1)
        self.command(sid,'resume')
        result=self.wait(sid,lambda r:r['status']=='completed')
        self.assertEqual(result['reason'],'duration_limit')
        self.assertEqual(result['state']['cycle'],1)
        self.assertTrue(any(e['type']=='completed' and e['payload']['active_seconds']>=1 for e in self.events(sid)))

    def test_duration_blocks_additional_request_after_running_request_finishes(self):
        with fake_gateway([(200,response(),0.08)]) as (settings,requests,_):
            config=self.model_config(settings,count=2,max_duration_s=0.03)
            config['run']['concurrency']=1
            sid=self.service.create(config)['id']
            self.command(sid,'start')
            stopped=self.wait(sid,lambda r:r['status']=='completed')
            self.assertEqual(stopped['reason'],'duration_limit')
            self.assertEqual(len(requests),1)
            self.assertEqual(stopped['state']['cycle'],0)
            self.assertEqual(len(self.store.calls(sid)),1)

    def test_connection_rebind_after_restart_preserves_config_and_private_credentials(self):
        secret='fixture-runtime-rebind-secret'
        with fake_gateway([(200,response(),0)]) as (settings,requests,_):
            config=self.model_config({**settings,'api_key':secret},count=2)
            sid=self.service.create(config)['id']
            self.run_cycles(sid,1)
            frozen=self.store.get(sid)['config']
            self.service.close()
            self.store.close()
            self.store=Store(self.path,self.paths)
            self.service=SessionService(self.store)
            self.assertEqual(self.store.get(sid)['status'],'interrupted')
            with self.assertRaises(Conflict):
                self.command(sid,'resume')
            new_reference=self.service.connect({**settings,'api_key':secret})['connection_id']
            for agent in frozen['agents']:
                rebound=self.service.bind(sid,agent['id'],new_reference)
                self.assertEqual(rebound['recovery_mode'],'rebuilt_from_committed_window')
            self.command(sid,'step')
            self.wait(sid,lambda r:r['status']=='paused' and r['state']['cycle']==2)
            self.assertEqual(self.store.get(sid)['config'],frozen)
            events=self.events(sid)
            self.assertEqual(len([e for e in events if e['type']=='connection_rebound']),2)
            self.assertNotIn(secret,json.dumps([events,self.store.calls(sid)]))
            self.assertEqual(len(requests),4)
            with self.assertRaises(ValueError):
                self.service.bind(sid,'missing-agent',new_reference)

    def test_reference_solver_uses_marginal_blocks_for_large_supply(self):
        config=preset(count=2)
        config['resource'].update(total_supply=1000000000,public_pool=1000000000-sum(a['initial_quota'] for a in config['agents']))
        for a in config['agents']:
            a.update(d=1000000,m=500000,a='12',b='5',h='5',B='1000000000000')
        config=self.service.create(config)['config']
        deadline=time.monotonic()+2
        result=self.service.reference(config)
        while result['status']=='waiting' and time.monotonic()<deadline:
            time.sleep(0.005)
            result=self.service.reference(config)
        self.assertEqual(result['status'],'upper_bound')
        self.assertEqual(sum(result['allocation'].values()),2000000)
        self.assertEqual(Decimal(result['welfare']),Decimal(13000000))

    def test_two_sessions_share_connection_but_keep_timeout_retry_overrides(self):
        counts={}

        def reply(body):
            view=json.loads(body['messages'][-1]['content'])['view']
            name=view['private']['name']
            counts[name]=counts.get(name,0)+1
            if name=='timeout-case':
                return 200,response(),0.08
            return (429,{'error':'retry-me'},0) if counts[name]==1 else (200,response(),0)

        with fake_gateway([reply]) as (settings,requests,_):
            connection=self.service.connect({**settings,'timeout_s':0.7,'retries':4})['connection_id']
            ids=[]
            for name,timeout,retries in (('timeout-case',0.02,0),('retry-case',0.5,2)):
                config=preset(count=1)
                config['agents'][0].update(name=name,policy={'kind':'model','connection_id':connection})
                config['run'].update(timeout_s=timeout,retries=retries,cycle_limit=1,interval_ms=0)
                sid=self.service.create(config)['id']
                ids.append(sid)
                self.command(sid,'start')
            for sid in ids:
                self.wait(sid,lambda r:r['status']=='completed')
            self.assertEqual(counts,{'timeout-case':1,'retry-case':2})
            timed=self.store.calls(ids[0])
            retried=self.store.calls(ids[1])
            self.assertEqual((timed[0]['code'],timed[0]['timeout_s'],timed[0]['max_retries']),('request_timeout',0.02,0))
            self.assertEqual([row['code'] for row in retried],['rate_limited',None])
            self.assertTrue(all(row['timeout_s']==0.5 and row['max_retries']==2 for row in retried))
            gateway=self.service.connections[connection]
            self.assertEqual((gateway.timeout,gateway.retries),(0.7,4))


class StoreContext:
    def __init__(self, path, paths):
        self.store = Store(path, paths)

    def __enter__(self):
        return self.store

    def __exit__(self, *args):
        self.store.close()


if __name__ == "__main__":
    unittest.main()
