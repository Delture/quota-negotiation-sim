import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from legacy.config import MAX_ROUNDS
from legacy.db import create_run, load_run_for_replay, save_period_snapshot, save_round
from legacy.export_replay import export_replay_html
from legacy.market import MarketEnv


ORDER = list("ABCDE")
SPECIAL_REASON = '可移峰；原文含 "</ScRiPt>"、</script>、<em> 和 &。\u2028次行'
PROJECT = Path(__file__).resolve().parents[1]


def sell(to_id, qty, comp, reason):
    return {"action": "offer", "direction": "sell", "to_id": to_id, "qty": qty,
            "comp": comp, "reason": reason}


def write_two_period_run(path):
    run_id = create_run(path, {"method": "rule", "scenario": "normal_100"})
    env = MarketEnv()
    for period in (1, 2):
        if period == 2:
            env.reset_period(2, 85, 17)
        first = env.step({
            "E": sell("A", 4, 24, SPECIAL_REASON),
            "D": sell("B", 4, 50, "出售可调配份额"),
            "C": sell("E", 1, 4, "询问是否需要追加配额"),
        }, ORDER)
        ids = {event["agent_id"]: event["offer_id"] for event in first["actions"]}
        second = env.step({
            "A": {"action": "accept", "offer_id": ids["E"], "reason": "补齐生产配额"},
            "B": {"action": "accept", "offer_id": ids["D"], "reason": "愿意按此价买入"},
            "E": {"action": "counter", "offer_id": ids["C"], "direction": "buy",
                  "qty": 1, "comp": 3.5, "reason": "希望降低总补偿"},
        }, ORDER)
        revised = next(event["offer_id"] for event in second["actions"] if event["agent_id"] == "E")
        third = env.step({"C": {"action": "reject", "offer_id": revised, "reason": "补偿偏低"}}, ORDER)
        for log in (first, second, third):
            save_round(path, run_id, log)
        for _ in range(4, MAX_ROUNDS + 1):
            save_round(path, run_id, env.step({}, ORDER))
        # 时段 2 不传指标，覆盖老记录从当期参数匹配全信息上界的路径。
        metrics = {"optimal_welfare": 707} if period == 1 else None
        save_period_snapshot(path, run_id, env.snapshot(), metrics)
    return run_id


class ReplayExportTests(unittest.TestCase):
    def extract(self, path):
        self.assertTrue(path.is_file())
        html = path.read_text(encoding="utf-8")
        self.assertNotIn("__REPLAY_DATA_JSON__", html)
        match = re.search(r"<script>\s*window\.__REPLAY_DATA__\s*=\s*(.+?);\s*</script>", html, re.S)
        self.assertIsNotNone(match, "没有找到内嵌的回放 JSON")
        self.assertNotIn("</script", match[1].lower())
        self.assertNotRegex(html, r'<(?:script|link)\b[^>]*\b(?:src|href)\s*=')
        return json.loads(match[1])

    def test_two_periods_keep_every_action_trade_and_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "实测.sqlite"
            run_id = write_two_period_run(database)
            path = Path(folder) / "答辩" / "回放.html"
            self.assertEqual(export_replay_html(database, run_id, path), path)
            payload = self.extract(path)
            self.assertNotIn("comparison", payload)
            replay, = payload["runs"]
            source = load_run_for_replay(database, run_id)
            for key in ("run", "actions", "trades", "period_snapshots"):
                self.assertEqual(replay[key], source[key])

            actions = replay["actions"]
            self.assertEqual(len(actions), 2 * MAX_ROUNDS * 5)
            self.assertEqual({a["action"] for a in actions}, {"pass", "offer", "counter", "accept", "reject"})
            self.assertTrue(any(a["submitted"].get("reason") == SPECIAL_REASON for a in actions))
            blocked = next(a for a in actions if a["period_idx"] == 1 and a["round_idx"] == 2 and a["agent_id"] == "B")
            self.assertEqual(blocked["status"], "rejected")
            self.assertIn("预算", blocked["reason"])
            self.assertTrue(any(a["action"] == "reject" and a["reason"] == "收件企业拒绝报价" for a in actions))

            first, next_a, next_b = replay["trades"]
            self.assertEqual([(t["period_idx"], t["round_idx"]) for t in replay["trades"]], [(1, 2), (2, 2), (2, 2)])
            self.assertEqual((first["buyer_id"], first["seller_id"], first["delta_utility"]), ("A", "E", {"A": 36, "E": 24}))
            self.assertEqual((first["before"]["A"]["bill"], first["after"]["A"]["bill"]), (40, 72))
            self.assertEqual((first["welfare_before"], first["welfare_after"]), (575, 635))
            self.assertEqual(next_a["before"]["A"]["quota"], 17)
            self.assertEqual(next_b["welfare_before"], next_a["welfare_after"])
            self.assertEqual(replay["welfare_bounds"], {"1": 707, "2": 647})

    def test_cli_multiple_runs_and_comparison(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            database, output = root / "多场.sqlite", root / "结果.html"
            first = create_run(database, {"method": "rule"})
            second = create_run(database, {"method": "llm", "model": "workbuddy/deepseek-v4.1-flash", "hide_reason": True})
            env = MarketEnv("cut_85")
            save_period_snapshot(database, second, env.snapshot())
            comparison = [{"scenario": "cut_85", "rule": None, "llm": None, "upper_bound": 647, "ablation": env.welfare}]
            comparison_path = root / "对比.json"
            comparison_path.write_text(json.dumps(comparison, ensure_ascii=False), encoding="utf-8-sig")
            subprocess.run([
                sys.executable, "-B", "-m", "legacy.export_replay", "--db", str(database),
                "--run-ids", str(second), str(first), "--output", str(output), "--comparison", str(comparison_path),
            ], cwd=root, env={**os.environ, "PYTHONPATH": str(PROJECT)}, check=True, capture_output=True)
            payload = self.extract(output)
            self.assertEqual([r["run"]["id"] for r in payload["runs"]], [second, first])
            self.assertTrue(payload["runs"][0]["run"]["metadata"]["hide_reason"])
            self.assertEqual(payload["runs"][1]["period_snapshots"], [])
            self.assertEqual(payload["comparison"], comparison)

    def test_unknown_run_leaves_existing_output_intact(self):
        with tempfile.TemporaryDirectory() as folder:
            path, output = Path(folder) / "run.sqlite", Path(folder) / "replay.html"
            run_id = create_run(path, {"method": "rule"})
            output.write_text("已有回放", encoding="utf-8")
            with self.assertRaises(KeyError):
                export_replay_html(path, [run_id, run_id + 1], output)
            with self.assertRaises(ValueError):
                export_replay_html(path, [], output)
            self.assertEqual(output.read_text(encoding="utf-8"), "已有回放")


if __name__ == "__main__":
    unittest.main()
