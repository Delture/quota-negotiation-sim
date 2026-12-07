import tempfile
import unittest
from pathlib import Path

from legacy.db import create_run, load_run_for_replay, save_period_snapshot, save_round
from legacy.market import MarketEnv


ORDER = list("ABCDE")


def offer(to_id, qty=4, comp=24, direction="sell", **fields):
    return {"action": "offer", "to_id": to_id, "direction": direction, "qty": qty,
            "comp": comp, "valid_until_round": 5, **fields}


def accept(offer_id):
    return {"action": "accept", "offer_id": offer_id}


def event(log, agent_id):
    return next(row for row in log["actions"] if row["agent_id"] == agent_id)


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.env = MarketEnv()

    def test_initial_welfare_and_scenarios(self):
        self.assertEqual(self.env.welfare, 575)
        self.assertEqual(MarketEnv("cut_85").welfare, 463)
        tight = MarketEnv("tight_budget_100")
        self.assertEqual(tight.welfare, 575)
        self.assertEqual(tight.get_agent_view("B")["private"]["B"], 48)
        self.assertEqual(self.env.get_agent_view("B")["private"]["B"], 96)
        for i in "ACDE":
            self.assertEqual(tight.get_agent_view(i), self.env.get_agent_view(i))

    def test_documented_sale(self):
        first = self.env.step({"E": offer("A")}, ORDER)
        self.assertEqual(event(first, "E")["status"], "registered")
        second = self.env.step({"A": accept(event(first, "E")["offer_id"])}, ORDER)
        trade, = second["trades"]
        self.assertEqual(event(second, "A")["status"], "accepted")
        self.assertEqual((trade["buyer_id"], trade["seller_id"]), ("A", "E"))
        self.assertEqual(trade["before"]["A"], dict(quota=20, net_transfer=0, bill=40, utility=180))
        self.assertEqual(trade["after"]["A"], dict(quota=24, net_transfer=24, bill=72, utility=216))
        self.assertEqual(trade["before"]["E"], dict(quota=20, net_transfer=0, bill=40, utility=40))
        self.assertEqual(trade["after"]["E"], dict(quota=16, net_transfer=-24, bill=8, utility=64))
        self.assertEqual(trade["delta_utility"], {"A": 36, "E": 24})
        self.assertEqual((trade["welfare_before"], trade["welfare_after"], trade["delta_welfare"]),
                         (575, 635, 60))
        self.assertEqual(sum(row["quota"] for row in self.env.balances.values()), 100)
        self.assertEqual(sum(row["net_transfer"] for row in self.env.balances.values()), 0)

    def test_over_budget(self):
        env = MarketEnv("tight_budget_100")
        first = env.step({"E": offer("B", qty=2, comp=8)}, ORDER)
        before = env.snapshot()
        second = env.step({"B": accept(event(first, "E")["offer_id"])}, ORDER)
        self.assertEqual(event(second, "B")["status"], "rejected")
        self.assertIn("预算", event(second, "B")["reason"])  # 账单将是 52，预算为 48
        self.assertEqual(second["trades"], [])
        self.assertEqual(env.snapshot(), before)

    def test_duplicate_accept(self):
        first = self.env.step({"E": offer("A")}, ORDER)
        actions = {"A": accept(event(first, "E")["offer_id"])}
        self.env.step(actions, ORDER)
        before = self.env.snapshot()
        repeated = self.env.step(actions, ORDER)
        self.assertEqual(event(repeated, "A")["status"], "rejected")
        self.assertEqual(repeated["trades"], [])
        self.assertEqual(self.env.snapshot(), before)

    def test_conflicting_accepts_follow_round_order(self):
        # A 补齐 4 单位后，继续以同价买 4 单位会亏损。两份报价单独看都能成交。
        for order, winner, loser in ((ORDER, "D", "E"), (list("EABCD"), "E", "D")):
            with self.subTest(order=order):
                env = MarketEnv()
                first = env.step({"A": offer("D", direction="buy")}, ORDER)
                second = env.step({"A": offer("E", direction="buy")}, ORDER)
                log = env.step({"D": accept(event(first, "A")["offer_id"]),
                                "E": accept(event(second, "A")["offer_id"])}, order)
                self.assertEqual([e["agent_id"] for e in log["actions"][:2]], [winner, loser])
                trade, = log["trades"]
                self.assertEqual(trade["seller_id"], winner)
                self.assertEqual(event(log, winner)["status"], "accepted")
                self.assertEqual(event(log, loser)["status"], "rejected")
                self.assertIn("收益", event(log, loser)["reason"])
                self.assertEqual(env.balances["A"]["quota"], 24)
                self.assertEqual(env.balances[loser]["quota"], 20)

    def test_period_switch_resets_ledger_and_invalidates_old_ids(self):
        first = self.env.step({"E": offer("A"), "D": offer("B", qty=1, comp=3)}, ORDER)
        old_id = event(first, "D")["offer_id"]
        self.env.step({"A": accept(event(first, "E")["offer_id"])}, ORDER)
        self.env.reset_period(2, 85, 17)
        view = self.env.get_agent_view("B")
        self.assertEqual((self.env.round_idx, self.env.welfare), (1, 463))
        self.assertEqual(view["inbox"], [])
        self.assertEqual(view["public"]["trades"][0]["period_idx"], 1)
        for row in self.env.balances.values():
            self.assertEqual((row["quota"], row["net_transfer"], row["bill"]), (17, 0, 34))
        fresh = self.env.step({"D": offer("B", qty=1, comp=3)}, ORDER)
        fresh_id = event(fresh, "D")["offer_id"]
        self.assertNotEqual(fresh_id, old_id)
        bad = self.env.step({"B": accept(old_id)}, ORDER)
        self.assertEqual(event(bad, "B")["status"], "rejected")
        self.assertEqual(self.env.welfare, 463)
        good = self.env.step({"B": accept(fresh_id)}, ORDER)
        self.assertEqual(event(good, "B")["status"], "accepted")
        self.env.reset_period(3, 100, 20, keep_public_history=False)
        self.assertEqual(self.env.get_agent_view("A")["public"]["trades"], [])

    def test_private_views_and_hidden_reason(self):
        first = self.env.step({"E": offer("A", reason="这批充电可以延期")}, ORDER)
        a = self.env.get_agent_view("A")
        self.assertEqual(a["inbox"][0]["reason"], "这批充电可以延期")
        self.assertEqual(self.env.get_agent_view("E")["outbox"], a["inbox"])
        self.assertNotIn("reason", self.env.get_agent_view("A", hide_reason=True)["inbox"][0])
        self.assertNotIn("reason", self.env.get_agent_view("E", hide_reason=True)["outbox"][0])
        c = self.env.get_agent_view("C")
        self.assertEqual((c["inbox"], c["outbox"], c["private"]["id"]), ([], [], "C"))
        a["private"]["B"] = 0
        a["inbox"][0]["comp"] = 999
        log = self.env.step({"A": accept(event(first, "E")["offer_id"])}, ORDER)
        self.assertEqual(log["trades"][0]["comp"], 24)
        public = self.env.get_agent_view("C")["public"]
        self.assertEqual(set(public), {"rules", "period_idx", "round_idx", "total_supply", "quotas", "trades"})
        self.assertEqual(set(public["trades"][0]),
                         {"period_idx", "round_idx", "offer_id", "buyer_id", "seller_id", "qty", "comp"})

    def test_counter_replaces_only_after_valid_response(self):
        first = self.env.step({"E": offer("A")}, ORDER)
        old_id = event(first, "E")["offer_id"]
        counter = {"action": "counter", "offer_id": old_id, "direction": "buy", "qty": 3, "comp": 15}
        bad = self.env.step({"A": {**counter, "qty": 0}, "C": accept(old_id),
                             "D": {**accept(old_id), "from_id": "A"}}, ORDER)
        for i in "ACD":
            self.assertEqual(event(bad, i)["status"], "rejected")
        self.assertIn(old_id, self.env.pending_offers)
        revised = self.env.step({"A": counter}, ORDER)
        registration = event(revised, "A")
        new_id = registration["offer_id"]
        self.assertEqual(registration["submitted"]["offer_id"], old_id)
        self.assertEqual(registration["offer"]["to_id"], "E")
        self.assertEqual(registration["offer"]["valid_until_round"], 4)
        self.assertNotEqual(new_id, old_id)
        self.assertNotIn(old_id, self.env.pending_offers)
        self.assertEqual(self.env.get_agent_view("E")["inbox"][0]["from_id"], "A")
        last = self.env.step({"A": accept(old_id), "E": accept(new_id)}, ORDER)
        self.assertEqual(event(last, "A")["status"], "rejected")
        trade, = last["trades"]
        self.assertEqual((trade["buyer_id"], trade["seller_id"], trade["qty"], trade["comp"]), ("A", "E", 3, 15))

    def test_first_last_rounds_and_expiry(self):
        first = self.env.step({"E": offer("A", valid_until_round=2), "B": accept("P1-1"),
                               "D": offer("B", qty=1, comp=3)}, ORDER)
        self.assertIn("首轮", event(first, "B")["reason"])
        self.env.step({}, ORDER)
        late = self.env.step({"A": accept(event(first, "E")["offer_id"])}, ORDER)
        self.assertEqual(event(late, "A")["status"], "rejected")
        fourth = self.env.step({"C": offer("A", qty=1, comp=4)}, ORDER)
        counter = {"action": "counter", "offer_id": event(fourth, "C")["offer_id"],
                   "direction": "buy", "qty": 1, "comp": 5}
        last = self.env.step({"A": counter, "B": accept(event(first, "D")["offer_id"]), "E": offer("A")}, ORDER)
        self.assertEqual(event(last, "B")["status"], "accepted")
        for i in "AE":
            self.assertIn("末轮", event(last, i)["reason"])
        self.assertEqual(self.env.pending_offers, {})
        with self.assertRaises(ValueError):
            self.env.step({}, ORDER)

    def test_compensation_quantity_quota_and_seller_utility(self):
        bad = self.env.step({"A": offer("B", qty=1.5), "B": offer("A", qty=True),
                             "C": offer("A", qty=1, comp=21), "D": offer("A", comp=-1),
                             "E": offer("A", qty=0)}, ORDER)
        self.assertTrue(all(e["status"] == "rejected" for e in bad["actions"]))
        self.assertEqual(self.env.pending_offers, {})
        offers = self.env.step({"D": offer("A", qty=2, comp=0), "E": offer("C", qty=14, comp=0)}, ORDER)
        refused = self.env.step({"A": accept(event(offers, "D")["offer_id"]),
                                 "C": accept(event(offers, "E")["offer_id"])}, ORDER)
        self.assertIn("D 的收益", event(refused, "A")["reason"])
        self.assertIn("C 的配额", event(refused, "C")["reason"])
        self.assertEqual(refused["trades"], [])
        self.assertEqual(self.env.welfare, 575)

    def test_voluntary_rejection_zero_gain_and_fractional_comp(self):
        first = self.env.step({"E": offer("A", qty=1, comp=0), "D": offer("B", qty=1, comp=1.5),
                               "C": offer("E", qty=1, comp=3)}, ORDER)
        declined_id = event(first, "C")["offer_id"]
        log = self.env.step({"A": accept(event(first, "E")["offer_id"]),
                             "B": accept(event(first, "D")["offer_id"]),
                             "E": {"action": "reject", "offer_id": declined_id}}, ORDER)
        self.assertEqual(log["trades"][0]["delta_utility"]["E"], 0)
        self.assertEqual(log["trades"][1]["delta_utility"]["D"], 0.5)
        self.assertEqual(event(log, "E")["status"], "rejected")
        self.assertNotIn(declined_id, self.env.pending_offers)


class ReplayTests(unittest.TestCase):
    def test_sqlite_round_trip(self):
        env = MarketEnv()
        first = env.step({"E": offer("A", reason="可移峰")}, ORDER)
        second = env.step({"A": accept(event(first, "E")["offer_id"])}, ORDER)
        metrics = {"first_trade_round": 2, "welfare_gain": 60}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "market.db"
            run_id = create_run(path, {"scenario": "normal_100", "method": "规则"})
            other_run = create_run(path, {"scenario": "cut_85"})
            save_round(path, run_id, second)
            save_round(path, run_id, first)
            save_round(path, run_id, second)
            save_period_snapshot(path, run_id, env.snapshot(), metrics)
            replay = load_run_for_replay(path, run_id)
            self.assertEqual(replay["run"]["metadata"]["method"], "规则")
            self.assertEqual(replay["actions"], first["actions"] + second["actions"])
            self.assertEqual(replay["trades"], second["trades"])
            self.assertEqual(replay["period_snapshots"], [{**env.snapshot(), "metrics": metrics}])
            self.assertEqual(load_run_for_replay(path, other_run)["actions"], [])


if __name__ == "__main__":
    unittest.main()
