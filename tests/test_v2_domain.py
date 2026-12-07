"""Pure-domain acceptance fixtures. No network, temp files, database, or processes."""

from copy import deepcopy
from decimal import Decimal
import json
import unittest

from nego_v2.engine_v2 import advance
from nego_v2.evaluation import assert_invariants, evaluate_trade, initial_state, metrics
from nego_v2.scenario import ValidationError, decimal_text, import_csv, normalize, preset, preview


def offers(events):
    return {e["actor_id"]: e["offer_id"] for e in events if e["type"] in ("offer", "counter")}


def sell(peer, qty, comp, **extras):
    return {"action": "offer", "to_id": peer, "direction": "sell", "qty": qty, "comp": comp, **extras}


class ScenarioTests(unittest.TestCase):
    def test_legacy_parameters_and_dynamic_counts(self):
        for name, welfare, gap in (("normal_100", "575.00", 7), ("cut_85", "463.00", 15),
                                    ("tight_budget_100", "575.00", 7)):
            c = preset(name)
            m = metrics(c, initial_state(c))
            self.assertEqual((m["summary"]["welfare"], m["summary"]["shortage"]), (welfare, gap))
            self.assertEqual(len(c["config_hash"]), 64)
            self.assertEqual(normalize(c), c)
        for count in (1, 2, 5, 8, 100):
            c = preset("synthetic", count)
            self.assertEqual(len(c["agents"]), count)
            self.assertTrue(assert_invariants(c, initial_state(c)))

    def test_empty_draft_and_zero_demand_are_not_fabricated_zero_ratios(self):
        c = preset("synthetic", 1)
        c["agents"] = []
        c["resource"].update(total_supply=0, public_pool=0)
        self.assertEqual(normalize(c, draft=True)["agents"], [])
        with self.assertRaises(ValidationError) as bad:
            normalize(c)
        self.assertEqual(bad.exception.errors[0]["path"], "agents")
        c = preset("synthetic", 1)
        c["agents"][0].update(d=0, m=0, initial_quota=0)
        c["resource"].update(total_supply=0)
        c = normalize(c)
        state, events = advance(c, initial_state(c), {})
        m = metrics(c, state)
        self.assertIsNone(m["agents"]["A"]["demand_satisfaction"])
        self.assertEqual(m["summary"]["demand_satisfaction_valid_count"], 0)
        self.assertEqual(state["trade_count"], 0)

    def test_field_errors_and_immutable_invalid_input(self):
        original = preset()
        cases = [
            (lambda c: c["agents"][1].update(id="A"), "duplicate_id"),
            (lambda c: c["agents"][0].update(name=""), "invalid_format"),
            (lambda c: c["agents"][0].update(a="NaN"), "invalid_number"),
            (lambda c: c["agents"][0].update(a="Infinity"), "invalid_number"),
            (lambda c: c["agents"][0].update(B="0"), "initial_budget_exceeded"),
            (lambda c: c["agents"][0].update(initial_quota=True), "invalid_format"),
            (lambda c: c["agents"][0].update(B="90.001"), "invalid_number"),
            (lambda c: c["resource"].update(total_supply=84), "supply_mismatch"),
        ]
        for change, code in cases:
            c = deepcopy(original)
            change(c)
            before = deepcopy(c)
            with self.subTest(code=code), self.assertRaises(ValidationError) as bad:
                normalize(c)
            self.assertEqual(c, before)
            self.assertIn(code, [e["code"] for e in bad.exception.errors])
            for e in bad.exception.errors:
                self.assertTrue({"path", "value", "code", "message", "suggestion", "line"} <= e.keys())

    def test_soft_target_above_supply_is_valid(self):
        c = preset("cut_85")
        p = preview(c)
        self.assertEqual((p["soft_target_total"], p["total_supply"], p["physical_shortage_lower_bound"]), (90, 85, 5))

    def test_decimal_strings_and_explicit_half_even(self):
        self.assertEqual(decimal_text("0.5"), "0.50")
        self.assertEqual(decimal_text("1.225", quantize=True), "1.22")
        self.assertEqual(decimal_text("1.235", quantize=True), "1.24")
        for value in (0.5, True, "nan", "inf", "1.230"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                decimal_text(value)

    def test_normalization_hash_and_csv_rows(self):
        c = preset("synthetic", 2)
        reversed_c = deepcopy(c)
        reversed_c["agents"].reverse()
        self.assertEqual(normalize(reversed_c)["config_hash"], c["config_hash"])
        header = "id,name,d,m,a,b,h,B,initial_quota\n"
        text = header + "A,生产企业,20,14,12,5,5,100,10\nB,弹性企业,20,6,6,2,0,60,10\n"
        imported = import_csv(text, c)
        self.assertEqual([a["id"] for a in imported["agents"]], ["A", "B"])
        self.assertEqual(imported["sources"][-1]["row_count"], 2)
        with self.assertRaises(ValidationError) as bad:
            import_csv(text.replace("60,10", "NaN,10"), c)
        self.assertEqual(next(e["line"] for e in bad.exception.errors if e["path"] == "agents[1].B"), 3)
        self.assertEqual(c, preset("synthetic", 2))

    def test_published_guide_schema_is_supported(self):
        compact = preset("synthetic", 2)
        published = {"schema_version": "2.0", "scenario_id": "published", "model_version": "piecewise_linear_v1",
                     "resource": {"id": "quota", "unit": "allocation_unit", "delivery_slot": "slot_1"},
                     "money": {"unit": "points", "decimal_places": 2}, "total_supply": 20, "public_pool": 0,
                     "rules": {"base_fee": "2.00", "max_compensation_per_unit": "20.00",
                               "protocol": "synchronous_bilateral_v2", "offer_lifetime_cycles": 1},
                     "agents": [{"id": a["id"], "name": a["name"], "initial_quota": a["initial_quota"],
                                 "private_parameters": {k: a[k] for k in ("d", "m", "a", "b", "h", "B")},
                                 "policy": a["policy"]} for a in compact["agents"]]}
        c = normalize(published)
        self.assertEqual(c["agents"], compact["agents"])
        self.assertEqual(c["resource"]["total_supply"], 20)


class EvaluationTests(unittest.TestCase):
    def test_documented_c_d_trade_and_pure_preview(self):
        c, terms = preset("cut_85"), {"buyer_id": "C", "seller_id": "D", "qty": 2, "comp": "8"}
        state = initial_state(c)
        original = deepcopy(state)
        e = evaluate_trade(c, state, terms)
        self.assertTrue(e["ok"])
        self.assertEqual(state, original)
        for aid, old_quota, new_quota, old_u, new_u, bill in (("C", 17, 19, "115.00", "125.00", "46.00"),
                                                           ("D", 17, 15, "73.00", "79.00", "22.00")):
            self.assertEqual(e["before"][aid]["quota"], old_quota)
            self.assertEqual(e["after"][aid]["quota"], new_quota)
            self.assertEqual(e["before"][aid]["utility"], old_u)
            self.assertEqual(e["after"][aid]["utility"], new_u)
            self.assertEqual(e["after"][aid]["bill"], bill)
        self.assertEqual(e["delta_utility"], {"C": "10.00", "D": "6.00"})
        self.assertEqual(e["delta_welfare"], "16.00")
        self.assertEqual(e["shortage_before"] - e["shortage_after"], 2)
        self.assertEqual(e["after"]["C"]["comp_paid"], "8.00")
        self.assertEqual(e["after"]["D"]["comp_received"], "8.00")

    def test_budget_48_to_56_and_unchanged_candidate(self):
        c = preset("tight_budget_100")
        state = initial_state(c)
        # A prior legitimate E→B trade (qty=2, comp=4) raises B's bill to 48.
        first = evaluate_trade(c, state, {"buyer_id": "B", "seller_id": "E", "qty": 2, "comp": "4"})
        self.assertTrue(first["ok"])
        state["accounts"].update(first["accounts_after"])
        before = deepcopy(state)
        blocked = evaluate_trade(c, state, {"buyer_id": "B", "seller_id": "D", "qty": 1, "comp": "6"})
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "budget_exceeded")
        self.assertEqual(blocked["before"]["B"]["bill"], "48.00")
        self.assertEqual(blocked["after"]["B"]["bill"], "56.00")
        self.assertEqual(blocked["violations"][0]["excess"], "8.00")
        self.assertEqual(state, before)

    def test_fractional_compensation_zero_gain_and_negative_bill(self):
        c = preset("normal_100")
        state = initial_state(c)
        half = evaluate_trade(c, state, {"buyer_id": "A", "seller_id": "E", "qty": 1, "comp": "0.5"})
        self.assertEqual(half["delta_utility"], {"A": "14.50", "E": "0.50"})
        zero = evaluate_trade(c, state, {"buyer_id": "A", "seller_id": "E", "qty": 1, "comp": "0"})
        self.assertTrue(zero["ok"])
        self.assertEqual(zero["delta_utility"]["E"], "0.00")
        negative = evaluate_trade(c, state, {"buyer_id": "A", "seller_id": "E", "qty": 4, "comp": "40"})
        self.assertTrue(negative["ok"])
        self.assertEqual(negative["after"]["E"]["bill"], "-8.00")

    def test_separate_paid_and_received(self):
        # C buys 2 from E for 8, then sells 1 to A for 5. Both trades satisfy IR.
        c, state = preset("normal_100"), None
        state = initial_state(c)
        one = evaluate_trade(c, state, {"buyer_id": "C", "seller_id": "E", "qty": 2, "comp": "8"})
        self.assertTrue(one["ok"])
        state["accounts"].update(one["accounts_after"])
        two = evaluate_trade(c, state, {"buyer_id": "A", "seller_id": "C", "qty": 1, "comp": "5"})
        self.assertTrue(two["ok"])
        state["accounts"].update(two["accounts_after"])
        m = metrics(c, state)
        self.assertEqual([m["agents"]["C"][k] for k in ("comp_paid", "comp_received", "net_transfer")], ["8.00", "5.00", "3.00"])
        self.assertEqual(m["summary"]["net_transfer"], "0.00")
        assert_invariants(c, state)

    def test_malformed_terms_and_feasibility_interval(self):
        c = preset("normal_100")
        state = initial_state(c)
        for values in ({"qty": True}, {"qty": 0}, {"comp": 0.5}, {"comp": "NaN"}, {"comp": "0.001"},
                       {"comp": "21"}, {"seller_id": "unknown"}):
            terms = {"buyer_id": "A", "seller_id": "E", "qty": 1, "comp": "0.50", **values}
            with self.subTest(values=values):
                self.assertFalse(evaluate_trade(c, state, terms)["ok"])
        e = evaluate_trade(c, state, {"buyer_id": "C", "seller_id": "D", "qty": 1, "comp": "0"})
        self.assertEqual(e["code"], "utility_decrease")
        self.assertEqual(e["compensation_interval"]["minimum"], "1.00")
        self.assertEqual(e["compensation_interval"]["maximum"], "4.00")


class ContinuousProtocolTests(unittest.TestCase):
    def test_late_trade_and_three_idle_cycles(self):
        c = preset("normal_100")
        state = initial_state(c)
        initial = metrics(c, state)
        for _ in range(6):
            state, events = advance(c, state, {})
            self.assertEqual(metrics(c, state)["agents"], initial["agents"])
        state, events = advance(c, state, {"E": sell("A", 1, "0.5")})
        oid = offers(events)["E"]
        state, events = advance(c, state, {"A": {"action": "accept", "offer_id": oid}})
        self.assertEqual(state["cycle"], 8)
        self.assertEqual(len([e for e in events if e["type"] == "trade"]), 1)
        after = metrics(c, state)["agents"]
        for _ in range(3):
            state, _ = advance(c, state, {})
            self.assertEqual(metrics(c, state)["agents"], after)

    def test_two_trades_per_cycle_reconstruct_guide_values(self):
        c, state = preset("cut_85"), None
        state = initial_state(c)
        state, events = advance(c, state, {"D": sell("C", 2, "8"), "E": sell("A", 4, "24")}, list("ABCDE"))
        ids = offers(events)
        prior = deepcopy(state)
        state, events = advance(c, state, {"C": {"action": "accept", "offer_id": ids["D"]},
                                          "A": {"action": "accept", "offer_id": ids["E"]}}, list("CDEAB"))
        trades = [e["payload"] for e in events if e["type"] == "trade"]
        self.assertEqual(len(trades), 2)
        self.assertEqual(trades[0]["welfare_before"], "463.00")
        self.assertEqual(trades[0]["welfare_after"], "479.00")
        self.assertEqual(trades[1]["welfare_before"], "479.00")
        self.assertEqual(trades[1]["welfare_after"], "539.00")
        summary = metrics(c, state)["summary"]
        self.assertEqual((summary["shortage"], summary["utility_gain"], summary["trade_count"]), (9, "76.00", 2))
        self.assertEqual(prior["accounts"]["C"]["quota"], 17)
        self.assertEqual(prior["trade_count"], 0)
        for aid in prior["accounts"]:
            self.assertGreaterEqual(Decimal(metrics(c, state)["agents"][aid]["utility"]),
                                    Decimal(metrics(c, prior)["agents"][aid]["utility"]))

    def test_counter_identity_chain_failure_and_expiry(self):
        c = preset("normal_100")
        c["run"]["offer_ttl"] = 3
        state, events = advance(c, initial_state(c), {"E": sell("A", 2, "8")})
        oid = offers(events)["E"]
        state, events = advance(c, state, {"A": {"action": "counter", "offer_id": oid, "direction": "buy", "qty": 0, "comp": "5"},
                                          "C": {"action": "accept", "offer_id": oid}})
        self.assertIn(oid, state["offers"])
        self.assertEqual({e["payload"]["code"] for e in events if e["type"] == "blocked"}, {"invalid_identity", "invalid_format"})
        state, events = advance(c, state, {"A": {"action": "counter", "offer_id": oid, "direction": "buy", "qty": 1, "comp": "5"}})
        revised = next(e["payload"] for e in events if e["type"] == "counter")
        self.assertEqual(revised["parent_offer_id"], oid)
        self.assertEqual(revised["negotiation_id"], "N1")
        self.assertEqual((revised["from_id"], revised["to_id"], revised["buyer_id"], revised["seller_id"]), ("A", "E", "A", "E"))
        self.assertNotIn(oid, state["offers"])
        state, events = advance(c, state, {"E": {"action": "reject", "offer_id": revised["offer_id"]}})
        self.assertTrue(any(e["type"] == "rejected" and e["payload"]["code"] == "counterparty_declined" for e in events))
        state, events = advance(c, state, {"E": sell("A", 1, "0", ttl_cycles=1)})
        expiring = offers(events)["E"]
        state, events = advance(c, state, {})
        self.assertNotIn(expiring, state["offers"])
        self.assertTrue(any(e["type"] == "expired" and e["offer_id"] == expiring for e in events))

    def test_conflicting_accepts_use_latest_candidate_and_accepted_is_not_trade(self):
        c = preset("normal_100")
        state, events = advance(c, initial_state(c), {"D": sell("A", 4, "24"), "E": sell("A", 4, "24")})
        # One action per actor requires A to originate two buy offers in prior cycles;
        # use a longer lifetime and let D/E accept in the same cycle.
        c["run"]["offer_ttl"] = 3
        state, e1 = advance(c, initial_state(c), {"A": {"action": "offer", "to_id": "D", "direction": "buy", "qty": 4, "comp": "24"}})
        state, e2 = advance(c, state, {"A": {"action": "offer", "to_id": "E", "direction": "buy", "qty": 4, "comp": "24"}})
        before = deepcopy(state)
        state, events = advance(c, state, {"D": {"action": "accept", "offer_id": offers(e1)["A"]},
                                          "E": {"action": "accept", "offer_id": offers(e2)["A"]}}, list("ABCDE"))
        self.assertEqual(len([e for e in events if e["type"] == "accepted"]), 2)
        self.assertEqual(len([e for e in events if e["type"] == "trade"]), 1)
        self.assertEqual(next(e["payload"]["code"] for e in events if e["type"] == "blocked"), "utility_decrease")
        self.assertEqual(state["accounts"]["E"], before["accounts"]["E"])

    def test_inclusive_deadline_stale_generation_and_same_cycle_response(self):
        c = preset("normal_100")
        state, events = advance(c, initial_state(c), {"E": sell("A", 1, "0.5"),
                                                     "A": {"action": "accept", "offer_id": "O1"}})
        self.assertEqual(state["trade_count"], 0)
        oid = offers(events)["E"]
        candidate, events = advance(c, state, {"A": {"action": "accept", "offer_id": oid, "generation": 99}})
        self.assertEqual(candidate["trade_count"], 0)
        self.assertTrue(any(e["payload"].get("code") == "stale_generation" for e in events))
        candidate, events = advance(c, state, {"A": {"action": "accept", "offer_id": oid, "observed_state_version": 0}})
        self.assertEqual(candidate["trade_count"], 1)
        self.assertEqual(state["trade_count"], 0)
        candidate, events = advance(c, candidate, {"A": {"action": "accept", "offer_id": oid}})
        self.assertEqual(candidate["trade_count"], 1)
        self.assertTrue(any(e["payload"].get("code") == "offer_expired" for e in events))

    def test_serializable_inputs_outputs_and_non_mutating_failure(self):
        c = preset("synthetic", 8)
        state = initial_state(c)
        actions = {"B": sell("A", 2, "8")}
        old_c, old_s, old_a = deepcopy(c), deepcopy(state), deepcopy(actions)
        candidate, events = advance(c, state, actions)
        self.assertEqual((c, state, actions), (old_c, old_s, old_a))
        self.assertEqual(json.loads(json.dumps(candidate)), candidate)
        self.assertEqual(json.loads(json.dumps(events)), events)
        with self.assertRaises(ValueError):
            advance(c, state, {}, order=["A"])
        self.assertEqual(state, old_s)


if __name__ == "__main__":
    unittest.main()
