import tempfile
import unittest
from pathlib import Path

from legacy.baselines import RuleAgentPool, compute_period_metrics, get_round_orders, solve_full_info_optimum
from legacy.config import SCENARIOS, calc_bill, calc_utility
from legacy.db import create_run, load_run_for_replay, save_period_snapshot, save_round
from legacy.market import MarketEnv


class BaselineTests(unittest.TestCase):
    def test_paired_rotations(self):
        ids = list("ABCDE")
        rotations = [ids[i:] + ids[:i] for i in range(5)]
        for run in range(5):
            self.assertEqual(get_round_orders(run), rotations[run:] + rotations[:run])
            self.assertEqual(get_round_orders(run, 2), get_round_orders(run)[:2])
        self.assertEqual(get_round_orders(5), get_round_orders(0))

    def test_three_optima_and_transfers(self):
        for scenario, start, optimum in (("normal_100", 575, 707), ("cut_85", 463, 647),
                                         ("tight_budget_100", 575, 707)):
            with self.subTest(scenario=scenario):
                initial = MarketEnv(scenario).snapshot()
                result = solve_full_info_optimum(scenario)
                self.assertEqual(result["scenario"], scenario)
                self.assertEqual((result["initial_welfare"], result["optimal_welfare"]), (start, optimum))
                self.assertEqual(sum(result["initial_utilities"].values()), start)
                self.assertEqual(sum(result["utilities"].values()), optimum)
                self.assertEqual(sum(result["quotas"].values()), initial["total_supply"])
                self.assertEqual(sum(result["transfers"].values()), 0)
                for eid, ent in initial["enterprises"].items():
                    x, t = result["quotas"][eid], result["transfers"][eid]
                    self.assertIs(type(x), int)
                    self.assertTrue(0 <= x <= ent["d"])
                    self.assertEqual(result["bills"][eid], calc_bill(x, t))
                    self.assertLessEqual(result["bills"][eid], ent["B"])
                    self.assertEqual(result["initial_utilities"][eid], ent["utility"])
                    self.assertEqual(result["utilities"][eid], calc_utility(ent, x, t))
                    self.assertGreaterEqual(result["utilities"][eid], ent["utility"])
                if scenario == "tight_budget_100":
                    self.assertEqual(initial["enterprises"]["B"]["B"], 48)
                    self.assertLessEqual(result["bills"]["B"], 48)

    def test_private_rule_offers_and_price_steps(self):
        env, pool = MarketEnv(), RuleAgentPool()
        self.addCleanup(pool.close)
        views = {eid: env.get_agent_view(eid) for eid in "ABCDE"}
        first = pool.decide_round(views)
        for eid, view in views.items():
            self.assertEqual(pool.decide_round({eid: view})[eid], first[eid])
            self.assertNotEqual(first[eid]["to_id"], eid)
        self.assertEqual([first[i]["direction"] for i in "ABCDE"], ["buy", "buy", "buy", "sell", "sell"])
        self.assertEqual((first["A"]["qty"], first["B"]["qty"]), (4, 3))

        env.step({}, get_round_orders(0)[0])
        second = pool.decide_round({eid: env.get_agent_view(eid) for eid in "ABCDE"})
        for eid, change in (("A", 1), ("D", -1)):
            old_price = first[eid]["comp"] / first[eid]["qty"]
            new_price = second[eid]["comp"] / second[eid]["qty"]
            self.assertEqual(new_price - old_price, change)

    def test_rule_accepts_best_affordable_offer_and_handles_last_round(self):
        env, pool = MarketEnv("tight_budget_100"), RuleAgentPool()
        self.addCleanup(pool.close)
        orders = get_round_orders(0)
        offers = {
            "A": dict(to_id="E", direction="buy", qty=1, comp=0),   # E 的增益为零
            "C": dict(to_id="B", direction="sell", qty=1, comp=2),  # B 增益 12
            "D": dict(to_id="B", direction="sell", qty=2, comp=5),  # B 增益 23，但账单 49
            "E": dict(to_id="B", direction="sell", qty=1, comp=3),  # B 增益 11
        }
        log = env.step({eid: {"action": "offer", "valid_until_round": 5, **offer}
                        for eid, offer in offers.items()}, orders[0])
        offer_ids = {a["agent_id"]: a["offer_id"] for a in log["actions"]}
        second = pool.decide_round({eid: env.get_agent_view(eid) for eid in ("B", "E")})
        self.assertEqual((second["B"]["action"], second["B"]["offer_id"]), ("accept", offer_ids["C"]))
        self.assertNotEqual(second["E"]["action"], "accept")

        for order in orders[1:4]:
            env.step({}, order)
        last = pool.decide_round({eid: env.get_agent_view(eid) for eid in "ABCDE"})
        self.assertEqual([last[i]["action"] for i in "ABCDE"], ["pass", "accept", "pass", "pass", "reject"])
        self.assertEqual(last["B"]["offer_id"], offer_ids["C"])
        self.assertEqual(last["E"]["offer_id"], offer_ids["A"])

    def test_metrics_distinguish_refusal_invalid_action_and_timeout(self):
        env = MarketEnv()
        initial, orders = env.snapshot(), get_round_orders(0)
        first = env.step({"E": {"action": "offer", "direction": "sell", "to_id": "A", "qty": 4, "comp": 24},
                          "C": {"action": "pass", "reason": "timeout"}}, orders[0])
        offer_id = next(a["offer_id"] for a in first["actions"] if a["agent_id"] == "E")
        second = env.step({"A": {"action": "reject", "offer_id": offer_id},
                           "B": {"action": "reject", "offer_id": "missing"},
                           "D": {"action": "pass", "reason": "parse_error"}}, orders[1])
        actions = first["actions"] + second["actions"]
        stats = {"input_tokens": 90, "output_tokens": 12, "elapsed_seconds": 0.25, "parse_errors": 1, "timeouts": 1}
        metrics = compute_period_metrics(initial, env.snapshot(), [], actions, 707, stats)
        self.assertFalse(metrics["has_deal"])
        self.assertEqual(metrics["trade_count"], 0)
        self.assertIsNone(metrics["first_deal_round"])
        self.assertEqual((metrics["delta_welfare"], metrics["gap_to_opt"], metrics["delta_u_spread"]), (0, 132, 0))
        self.assertEqual((metrics["input_tokens"], metrics["output_tokens"], metrics["elapsed_sec"]), (90, 12, 0.25))
        self.assertEqual((metrics["invalid_actions"], metrics["timeouts"], metrics["executed_violations"]), (2, 1, 0))
        from_log = compute_period_metrics(initial, env.snapshot(), [], actions, 707)
        self.assertEqual((from_log["invalid_actions"], from_log["timeouts"]), (2, 1))

    def test_metrics_detect_an_infeasible_execution(self):
        # 若一条原应被挡下的成交出现在日志中，B 的账单会达到 50，超出 48 的预算。
        initial = MarketEnv("tight_budget_100").snapshot()
        trade = {"period_idx": 1, "round_idx": 2, "buyer_id": "B", "seller_id": "E", "qty": 2, "comp": 6}
        metrics = compute_period_metrics(initial, initial, [trade], [], 707)
        self.assertEqual(metrics["executed_violations"], 1)

        env, orders = MarketEnv(), get_round_orders(0)
        start = env.snapshot()
        first = env.step({"E": {"action": "offer", "direction": "sell", "to_id": "B", "qty": 2, "comp": 6}},
                         orders[0])
        offer_id = next(a["offer_id"] for a in first["actions"] if a["agent_id"] == "E")
        log = env.step({"B": {"action": "accept", "offer_id": offer_id}}, orders[1])
        # 同一笔交易在常规预算下合法，但如果卖方账本少扣了一单位，复核也应发现。
        log["trades"][0]["after"]["E"]["quota"] += 1
        metrics = compute_period_metrics(start, env.snapshot(), log["trades"], log["actions"], 707)
        self.assertEqual(metrics["executed_violations"], 1)

    def test_two_period_rule_run_and_sqlite_replay(self):
        env, pool = MarketEnv(), RuleAgentPool()
        self.addCleanup(pool.close)
        orders = get_round_orders(0)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rule.db"
            run_id = create_run(path, {"method": "rule", "run_index": 0})
            starts, saved = [], []
            for period, scenario in enumerate(("normal_100", "cut_85"), start=1):
                settings = SCENARIOS[scenario]
                if period == 2:
                    env.reset_period(period, settings["total_supply"], settings["initial_quota"])
                start = env.snapshot()
                starts.append(start)
                trades, actions = [], []
                for order in orders:
                    views = {eid: env.get_agent_view(eid) for eid in order}
                    log = env.step(pool.decide_round(views), order)
                    save_round(path, run_id, log)
                    trades.extend(log["trades"])
                    actions.extend(log["actions"])

                end = env.snapshot()
                optimum = solve_full_info_optimum(scenario)["optimal_welfare"]
                metrics = compute_period_metrics(start, end, trades, actions, optimum)
                self.assertTrue(metrics["has_deal"])
                self.assertEqual(metrics["trade_count"], len(trades))
                self.assertEqual(metrics["first_deal_round"], 2)
                self.assertEqual(metrics["utilization"], 1)
                self.assertEqual(metrics["initial_welfare"], start["welfare"])
                self.assertEqual(metrics["final_welfare"], end["welfare"])
                gain = sum(t["delta_welfare"] for t in trades)
                self.assertEqual(metrics["delta_welfare"], gain)
                self.assertGreater(gain, 0)
                self.assertEqual(metrics["gap_to_opt"], optimum - end["welfare"])
                self.assertGreaterEqual(metrics["gap_to_opt"], 0)
                improvements, ratios = [], []
                for eid, ent in end["enterprises"].items():
                    improvement = ent["utility"] - start["enterprises"][eid]["utility"]
                    self.assertEqual(metrics["final_utilities"][eid], ent["utility"])
                    self.assertEqual(metrics["delta_utilities"][eid], improvement)
                    improvements.append(improvement)
                    ratios.append(ent["quota"] / ent["d"])
                self.assertEqual(sum(improvements), gain)
                self.assertEqual(metrics["delta_u_spread"], max(improvements) - min(improvements))
                self.assertAlmostEqual(metrics["jain_index"], sum(ratios) ** 2 / (5 * sum(r * r for r in ratios)))
                self.assertEqual((metrics["input_tokens"], metrics["output_tokens"], metrics["timeouts"]), (0, 0, 0))
                self.assertEqual(metrics["executed_violations"], 0)
                save_period_snapshot(path, run_id, end, metrics)
                saved.append({**end, "metrics": metrics})

            replay = load_run_for_replay(path, run_id)
            self.assertEqual(len(replay["actions"]), 50)
            self.assertEqual(replay["period_snapshots"], saved)
            self.assertEqual(len(replay["trades"]), sum(s["metrics"]["trade_count"] for s in saved))
            for start, end in zip(starts, replay["period_snapshots"]):
                metrics = end["metrics"]
                recomputed = compute_period_metrics(start, end, replay["trades"], replay["actions"],
                                                    metrics["optimal_welfare"])
                self.assertEqual(recomputed, metrics)


if __name__ == "__main__":
    unittest.main()
