"""规则谈判、全信息配额优化和时段评价指标。"""

from collections import Counter, defaultdict

from legacy.config import ENTERPRISES, MAX_COMP_PER_UNIT, MAX_ROUNDS, calc_bill, calc_utility
from legacy.market import MarketEnv


def get_round_orders(run_index: int, max_rounds: int = MAX_ROUNDS) -> list[list[str]]:
    """场次从 0 编号。两种策略传入相同编号即可得到逐轮相同的裁决顺序。"""
    ids = list(ENTERPRISES)
    orders = []
    for round_offset in range(max_rounds):
        start = (run_index + round_offset) % len(ids)
        orders.append(ids[start:] + ids[:start])
    return orders


def _rule_action(view):
    me, public = view["private"], view["public"]
    rules, round_idx = public["rules"], public["round_idx"]
    x, m = me["quota"], me["m"]
    live_offers = [offer for offer in view["inbox"]
                   if offer["created_round"] < round_idx <= offer["valid_until_round"]]
    best_offer, best_gain = None, 0
    for offer in live_offers:
        # 发件人卖出时，本企业增加配额并付出补偿。
        sign = 1 if offer["direction"] == "sell" else -1
        next_x = x + sign * offer["qty"]
        payment = sign * offer["comp"]
        if not 0 <= next_x <= me["d"] or calc_bill(next_x, me["net_transfer"] + payment) > me["B"]:
            continue
        gain = calc_utility(me, next_x, 0) - calc_utility(me, x, 0) - payment
        if gain > best_gain:
            best_offer, best_gain = offer, gain

    if best_offer is not None:
        return {"action": "accept", "offer_id": best_offer["offer_id"],
                "reason": "这份来价在预算内，给本企业带来的收益增量最大。"}
    if round_idx == rules["max_rounds"]:
        if live_offers:
            return {"action": "reject", "offer_id": live_offers[0]["offer_id"],
                    "reason": "末轮来价未能在预算内提高本企业收益。"}
        return {"action": "pass", "reason": "末轮没有待处理的来价。"}

    # 只按公开企业编号逐轮换对象，每笔最多谈 4 单位。
    ids = sorted(public["quotas"])
    offset = 1 + (round_idx - 1) % (len(ids) - 1)
    peer = ids[(ids.index(me["id"]) + offset) % len(ids)]
    fee = rules["base_fee"]
    extra_margin = me["b"] - fee
    if x < m or (x < me["d"] and extra_margin >= 3):
        direction = "buy"
        target = m if x < m else me["d"]
        margin = calc_utility(me, x + 1, 0) - calc_utility(me, x, 0)
        cash = me["B"] - me["bill"]
        # 从一半边际净收益起价，每轮加 1，保留至少 1 积分收益。
        price = min(margin // 2 + round_idx - 1, margin - 1,
                    rules["max_comp_per_unit"], int(cash) - fee)
        if price < 0:
            return {"action": "pass", "reason": "预算或边际收益不足以再买一单位。"}
        affordable = int(cash // (fee + price))
        qty = min(4, target - x, affordable, public["quotas"][peer])
        reason = "补足关键生产配额。" if x < m else "增加配额仍有较高的边际收益。"
    elif x > m and extra_margin < 3:
        direction = "sell"
        qty = min(4, x - m)
        # 卖价包含放弃的边际净收益，随轮次把加价从 4 逐步降至 1。
        price = min(rules["max_comp_per_unit"], extra_margin + rules["max_rounds"] - round_idx)
        reason = "可在保留关键生产配额的前提下出售余量。"
    else:
        return {"action": "pass", "reason": "当前配额下没有合适的买卖空间。"}

    if qty == 0:
        return {"action": "pass", "reason": "本轮可交易数量为零。"}
    return {"action": "offer", "to_id": peer, "direction": direction, "qty": qty,
            "comp": qty * price, "valid_until_round": round_idx + 1, "reason": reason}


class RuleAgentPool:
    def decide_round(self, views: dict[str, dict]) -> dict[str, dict]:
        return {eid: _rule_action(view) for eid, view in views.items()}

    def close(self) -> None:
        pass


def solve_full_info_optimum(scenario_name: str) -> dict:
    """整数动态规划。在每个已用总量下，同时比较福利与可支付的净补偿上限。"""
    initial = MarketEnv(scenario_name).snapshot()
    enterprises, supply = initial["enterprises"], initial["total_supply"]
    terms = {}
    # 同一已用总量可以对应多种 (福利, 补偿上限之和, 各家配额)。
    states = {0: [(0, 0, ())]}
    for eid, ent in enterprises.items():
        options = []
        for x in range(min(ent["d"], supply) + 1):
            value = calc_utility(ent, x, 0)
            # 预算和个体理性各给出一个 t_i 上限，负值表示该企业必须收款。
            limit = min(ent["B"] - calc_bill(x, 0), value - ent["utility"])
            options.append((value, limit))
        terms[eid] = options

        candidates = defaultdict(list)
        for used, rows in states.items():
            for x, (value, limit) in enumerate(options[:supply - used + 1]):
                group = candidates[used + x]
                for welfare, total_limit, quotas in rows:
                    group.append((welfare + value, total_limit + limit, quotas + (x,)))
        states = {}
        for used, rows in candidates.items():
            # 先按福利、再按补偿上限降序。两项都不优的方案无需留给下一家。
            kept = []
            for row in sorted(rows, reverse=True):
                if not kept or row[1] > kept[-1][1]:
                    kept.append(row)
            states[used] = kept

    # 各家只有净支出上限，因此上限之和非负时恰好能安排零和转移。
    optimum, _, allocation = max(row for rows in states.values() for row in rows if row[1] >= 0)
    quotas = dict(zip(enterprises, allocation))
    limits = {eid: terms[eid][x][1] for eid, x in quotas.items()}
    transfers = {eid: min(0, limit) for eid, limit in limits.items()}
    needed = -sum(transfers.values())
    for eid, limit in limits.items():
        payment = min(needed, max(0, limit))
        transfers[eid] += payment
        needed -= payment

    return {
        "scenario": scenario_name, "initial_welfare": initial["welfare"], "optimal_welfare": optimum,
        "quotas": quotas, "transfers": transfers,
        "bills": {eid: calc_bill(x, transfers[eid]) for eid, x in quotas.items()},
        "utilities": {eid: calc_utility(enterprises[eid], x, transfers[eid]) for eid, x in quotas.items()},
        "initial_utilities": {eid: ent["utility"] for eid, ent in enterprises.items()},
    }


def _count_executed_violations(enterprises, trades):
    """按实际成交顺序复核数量、补偿、双方预算和收益，每笔最多计一次。"""
    balances = {eid: (ent["quota"], ent["net_transfer"]) for eid, ent in enterprises.items()}
    count = 0
    for trade in trades:
        buyer, seller = trade["buyer_id"], trade["seller_id"]
        qty, comp = trade["qty"], trade["comp"]
        recorded = trade.get("after", {})
        valid = buyer != seller and type(qty) is int and qty > 0 and 0 <= comp <= MAX_COMP_PER_UNIT * qty
        for eid, sign in ((buyer, 1), (seller, -1)):
            ent = enterprises[eid]
            x, paid = balances[eid]
            next_x, next_paid = x + sign * qty, paid + sign * comp
            if eid in recorded:
                # 完整日志还记录了实际入账结果，可以直接查出与成交条款不符的配额或转移。
                row = recorded[eid]
                if ((row["quota"], row["net_transfer"]) != (next_x, next_paid)
                        or row["bill"] > ent["B"] or trade["delta_utility"][eid] < 0):
                    valid = False
                next_x, next_paid = row["quota"], row["net_transfer"]
            gain = calc_utility(ent, next_x, 0) - calc_utility(ent, x, 0) - sign * comp
            if not 0 <= next_x <= ent["d"] or calc_bill(next_x, next_paid) > ent["B"] or gain < 0:
                valid = False
            balances[eid] = (next_x, next_paid)
        if not valid:
            count += 1
    return count


def compute_period_metrics(initial_snapshot, final_snapshot, trades, actions, optimal_welfare, extra_stats=None) -> dict:
    """按时段汇总 step 或 SQLite 回放记录。extra_stats 可传本时段的调用统计。"""
    period = final_snapshot["period_idx"]
    trades = [t for t in trades if t["period_idx"] == period]
    actions = [a for a in actions if a["period_idx"] == period]
    stats = extra_stats or {}
    initial, final = initial_snapshot["enterprises"], final_snapshot["enterprises"]
    utilities = {eid: row["utility"] for eid, row in final.items()}
    gains = {eid: value - initial[eid]["utility"] for eid, value in utilities.items()}
    ratios = [row["quota"] / row["d"] for row in final.values()]
    squares = sum(ratio ** 2 for ratio in ratios)
    allocated = sum(row["quota"] for row in final.values())
    supply = final_snapshot["total_supply"]
    first_welfare, last_welfare = initial_snapshot["welfare"], final_snapshot["welfare"]
    # 控制器也把正常的主动拒价记作 rejected；只有校验失败才是非法动作。
    invalid = sum(a["status"] == "rejected" and a["reason"] != "收件企业拒绝报价" for a in actions)
    # 适配器把超时和解析失败转成 pass。优先取调用统计，也可从已保存的动作还原。
    passes = Counter(a["submitted"].get("reason") for a in actions if a["status"] == "passed")
    invalid += stats.get("invalid_actions", stats.get("parse_errors", passes["parse_error"]))
    return {
        "has_deal": bool(trades), "trade_count": len(trades),
        "first_deal_round": min((t["round_idx"] for t in trades), default=None),
        "utilization": allocated / supply if supply else 0.0,
        "initial_welfare": first_welfare, "final_welfare": last_welfare,
        "delta_welfare": last_welfare - first_welfare, "optimal_welfare": optimal_welfare,
        "gap_to_opt": optimal_welfare - last_welfare,
        "final_utilities": utilities, "delta_utilities": gains,
        "jain_index": sum(ratios) ** 2 / (len(ratios) * squares) if squares else 0.0,
        "delta_u_spread": max(gains.values()) - min(gains.values()),
        "input_tokens": stats.get("input_tokens", 0), "output_tokens": stats.get("output_tokens", 0),
        "elapsed_sec": stats.get("elapsed_sec", stats.get("elapsed_seconds", 0.0)),
        "invalid_actions": invalid, "timeouts": stats.get("timeouts", passes["timeout"]),
        "executed_violations": _count_executed_violations(initial, trades),
    }
