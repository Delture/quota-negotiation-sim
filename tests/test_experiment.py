import csv
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from statistics import median
from unittest.mock import patch

from legacy import db
from legacy.baselines import get_round_orders, solve_full_info_optimum
from legacy.config import SCENARIOS
from legacy.pi_agents import MockAgentPool
from legacy.run_experiment import main, summarize


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.db = self.folder / "data.db"
        self.html = self.folder / "pages" / "replay.html"

    def run_cli(self, *args):
        with redirect_stdout(io.StringIO()):
            main([*args, "--db", str(self.db), "--export-html", str(self.html)])
        html = self.html.read_text(encoding="utf-8")
        self.assertNotIn("__REPLAY_DATA_JSON__", html)
        match = re.search(r"window\.__REPLAY_DATA__ = (.*?);\s*</script>", html, re.S)
        return json.loads(match[1])

    def test_demo_exports_only_current_runs_and_maps_each_period(self):
        old = db.create_run(self.db, {"mode": "rule"})
        page = self.run_cli("--demo", "--offline")
        runs = page["runs"]
        self.assertEqual(len(runs), 5)
        self.assertNotIn(old, [r["run"]["id"] for r in runs])
        self.assertEqual([len(r["period_snapshots"]) for r in runs], [2, 2, 1, 1, 1])
        self.assertEqual([r["run"]["metadata"]["mode"] for r in runs], ["rule", "mock", "mock", "rule", "mock"])
        self.assertTrue(all(r["run"]["metadata"]["run_index"] == 0 for r in runs))
        self.assertTrue(runs[2]["run"]["metadata"]["hide_reason"])
        self.assertTrue(all("reason" not in a["submitted"] for a in runs[2]["actions"]))
        self.assertTrue(any(a["submitted"].get("reason") for a in runs[1]["actions"]))
        rows = {row["scenario"]: row for row in page["comparison"]}
        self.assertEqual(set(rows), set(SCENARIOS))
        for run in runs:
            meta = run["run"]["metadata"]
            column = "ablation" if meta["hide_reason"] else ("rule" if meta["mode"] == "rule" else "llm")
            for snap in run["period_snapshots"]:
                cells = rows[snap["scenario"]]
                self.assertEqual(cells[column], snap["metrics"]["final_welfare"])
                self.assertEqual(cells["upper_bound"], snap["metrics"]["optimal_welfare"])
                self.assertEqual(cells["agent_mode"], "mock")
        self.assertIsNone(rows["cut_85"]["ablation"])
        self.assertIsNone(rows["tight_budget_100"]["ablation"])

    def test_pi_period_reset_rotation_and_cached_token_accounting(self):
        pool = MockAgentPool(hide_reason=True)
        decide = pool.decide_round
        starts = []

        def counted(views):
            view = views["A"]
            if view["public"]["round_idx"] == 1:
                starts.append(view)
            actions, stats = decide(views)
            stats.update(input_tokens=12, output_tokens=7, cache_read_tokens=9, cache_write_tokens=1,
                         total_tokens=29)
            return actions, stats

        with patch("legacy.run_experiment.PiAgentPool", return_value=pool) as factory, \
                patch.object(pool, "decide_round", side_effect=counted), \
                patch.object(pool, "reset_period") as reset, patch.object(pool, "close") as close:
            page = self.run_cli("--mode", "pi", "--backend", "deepseek", "--run-index", "4", "--hide-reason")
        factory.assert_called_once_with(backend="deepseek", hide_reason=True)
        reset.assert_called_once()
        close.assert_called_once()
        self.assertEqual([v["private"]["quota"] for v in starts], [20, 17])
        self.assertTrue(starts[1]["public"]["trades"])
        self.assertTrue(all(t["period_idx"] == 1 for t in starts[1]["public"]["trades"]))
        self.assertEqual(starts[1]["inbox"], [])
        run, = page["runs"]
        self.assertEqual(run["run"]["metadata"]["model"], "deepseek-flash")
        orders = get_round_orders(4)
        for snap in run["period_snapshots"]:
            metrics = snap["metrics"]
            self.assertEqual((metrics["model_calls"], metrics["total_tokens"]), (25, 145))
            self.assertEqual((metrics["input_tokens"], metrics["output_tokens"],
                              metrics["cache_read_tokens"], metrics["cache_write_tokens"]), (60, 35, 45, 5))
            self.assertGreater(metrics["elapsed_sec"], 0)
            for idx, order in enumerate(orders, start=1):
                actions = [a for a in run["actions"] if (a["period_idx"], a["round_idx"]) == (snap["period_idx"], idx)]
                self.assertEqual([a["agent_id"] for a in sorted(actions, key=lambda a: a["order_idx"])], order)

    def test_batch_pairs_indices_solves_each_bound_once_and_exports_medians(self):
        with patch("legacy.run_experiment.solve_full_info_optimum", wraps=solve_full_info_optimum) as solve:
            page = self.run_cli("--batch", "--offline", "--runs-per-scenario", "2")
        self.assertEqual(solve.call_count, 3)
        report = json.loads((self.html.parent / "batch_summary.json").read_text(encoding="utf-8"))
        with (self.html.parent / "batch_summary.csv").open(encoding="utf-8-sig", newline="") as stream:
            csv_rows = list(csv.DictReader(stream))
        self.assertEqual(report["comparison"], page["comparison"])
        self.assertEqual(len(report["periods"]), len(page["runs"]))
        self.assertEqual(len(page["runs"]), 18)
        self.assertEqual(len(csv_rows), len(report["summary"]))
        self.assertEqual(len(csv_rows), 12)
        for group, csv_row in zip(report["summary"], csv_rows):
            name, mode = group["scenario"], group["mode"]
            self.assertEqual(float(csv_row["final_welfare_median"]), group["final_welfare_median"])
            if mode == "upper_bound":
                self.assertEqual(group["n"], 1)
                self.assertIsNone(group["deal_rate"])
                self.assertEqual(csv_row["trade_count_median"], "")
                self.assertEqual(group["final_welfare_median"], report["optima"][name]["optimal_welfare"])
                continue
            samples = [r for r in report["periods"] if (r["scenario"], r["mode"], r["hide_reason"])
                       == (name, mode, group["hide_reason"])]
            self.assertEqual([r["run_index"] for r in samples], [0, 1])
            values = [r["final_welfare"] for r in samples]
            self.assertEqual([group["final_welfare_" + suffix] for suffix in ("min", "median", "max")],
                             [min(values), median(values), max(values)])

    def test_no_deal_counts_toward_rate_but_has_no_first_round(self):
        shared = dict(scenario="cut_85", mode="pi", model="test", hide_reason=False)
        periods = [{**shared, "has_deal": False, "trade_count": 0, "final_welfare": 463, "first_deal_round": None},
                   {**shared, "has_deal": True, "trade_count": 1, "final_welfare": 483, "first_deal_round": 4}]
        bound = dict(initial_welfare=463, optimal_welfare=647, elapsed_sec=0.01)
        summary, comparison = summarize(periods, {"cut_85": bound})
        group = summary[0]
        self.assertEqual((group["deal_rate"], group["trade_count_median"], group["first_deal_round_median"]),
                         (0.5, 0.5, 4))
        self.assertEqual(comparison[0]["llm"], 473)


if __name__ == "__main__":
    unittest.main()
