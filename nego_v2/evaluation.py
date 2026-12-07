"""Pure v2 ledger valuation and bilateral feasibility; decimals remain text in IO."""

from copy import deepcopy
from decimal import Decimal, localcontext, ROUND_CEILING, ROUND_FLOOR

from nego_v2.scenario import decimal_text
from nego_v2.electricity import active as is_energy, energy, supply_ticks, pool_ticks, term_units, quantity_ticks, precise_decimal, METRICS_VERSION as ENERGY_METRICS_VERSION


METRICS_VERSION = "quota_metrics_v2.0"


def D(value):
    return Decimal(value)


def number(value, config):
    """Exact ledger results fit declared money precision (integer quota × Decimal)."""
    precision = config["money"]["precision"]
    with localcontext() as ctx:
        ctx.prec = 60
        if is_energy(config):
            return format(D(value), 'f')
        return format(D(value), f".{precision}f")


def initial_state(config):
    return {
        "cycle": 0, "state_version": 0, "generation": 0,
        "accounts": {a["id"]: {"quota": a["initial_quota"], "comp_paid": number(0, config),
                                "comp_received": number(0, config)} for a in config["agents"]},
        "offers": {}, "next_offer": 1, "trade_count": 0,
    }


def _utility(agent, quota, bill):
    with localcontext() as ctx:
        ctx.prec = 60
        return D(agent["a"]) * min(quota, agent["m"]) + D(agent["b"]) * max(quota - agent["m"], 0) \
            - D(agent["h"]) * max(agent["m"] - quota, 0) - bill


def agent_metrics(config, agent, account):
    """All state-valued financial fields. This is the only v2 display formula."""
    quota = account["quota"]
    with localcontext() as ctx:
        ctx.prec = 60
        paid, received = D(account["comp_paid"]), D(account["comp_received"])
        base = D(config["money"]["base_fee"]) * quota
        net = paid - received
        bill = base + net
        utility = _utility(agent, quota, bill)
        baseline = _utility(agent, agent["initial_quota"], D(config["money"]["base_fee"]) * agent["initial_quota"])
        result = {
            "id": agent["id"], "agent_id": agent["id"], "name": agent["name"],
            "resource_id": config["resource"]["id"], "delivery_slot": config["resource"]["delivery_slot"],
            "metrics_version": ENERGY_METRICS_VERSION if is_energy(config) else METRICS_VERSION, "model_version": config["model_version"],
            "quota": quota, "d": agent["d"], "m": agent["m"], "shortage": max(0, agent["m"] - quota),
            "base_charge": number(base, config), "comp_paid": number(paid, config), "comp_received": number(received, config),
            "net_transfer": number(net, config), "bill": number(bill, config), "B": agent["B"],
            "budget_headroom": number(D(agent["B"]) - bill, config), "utility": number(utility, config),
            "baseline_id": "initial:" + config.get("config_hash", config["id"]),
            "baseline_utility": number(baseline, config), "utility_gain": number(utility - baseline, config),
            "resource_unit": config["resource"]["unit"], "money_unit": config["money"]["unit"],
            "utility_unit": config["utility_unit"],
            "demand_satisfaction": None if not agent["d"] else str(D(quota) / D(agent["d"])),
            "demand_satisfaction_reason": "zero_demand" if not agent["d"] else None,
        }
        if is_energy(config):
            result.update(energy_kwh=energy(config, quota), initial_energy=agent['initial_energy'],
                          hard_min_energy=agent['hard_min_energy'], target_energy=agent['target_energy'], max_energy=agent['max_energy'],
                          shortage_kwh=energy(config, max(0, agent['m'] - quota)), hard_min_quota=agent['hard_min_quota'],
                          hard_minimum_met=quota >= agent['hard_min_quota'], quantity_quantum=config['resource']['quantity_quantum'],
                          budget_cny=agent['budget_cny'], budget_basis='net_bill', evaluation_label='方案经济评价',
                          bill_label='预计净收入' if bill < 0 else '预计净账单',
                          base_price_per_kwh=config['money']['base_price_per_kwh'],
                          delivery_start=config['resource']['delivery_start'], delivery_end=config['resource']['delivery_end'],
                          timezone=config['resource']['timezone'])
    return result


def metrics(config, state):
    rows = {a["id"]: agent_metrics(config, a, state["accounts"][a["id"]]) for a in config["agents"]}
    with localcontext() as ctx:
        ctx.prec = 60
        summary = {
            "shortage": sum(a["shortage"] for a in rows.values()),
            "welfare": number(sum((D(a["utility"]) for a in rows.values()), D(0)), config),
            "utility_gain": number(sum((D(a["utility_gain"]) for a in rows.values()), D(0)), config),
            "trade_count": state["trade_count"], "agent_count": len(rows),
            "target_met_count": sum(a["quota"] >= a["m"] for a in rows.values()),
            "allocated_quota": sum(a["quota"] for a in rows.values()),
            "public_pool": pool_ticks(config), "total_supply": supply_ticks(config),
            "net_transfer": number(sum((D(a["net_transfer"]) for a in rows.values()), D(0)), config),
            "demand_satisfaction_valid_count": sum(a["d"] > 0 for a in rows.values()),
        }
        if is_energy(config):
            summary.update(allocated_energy_kwh=energy(config, summary['allocated_quota']),
                           public_pool_kwh=config['resource']['public_pool'], total_supply_kwh=config['resource']['total_supply'],
                           shortage_kwh=energy(config, summary['shortage']),
                           hard_minimum_met_count=sum(a['hard_minimum_met'] for a in rows.values()),
                           public_pool_policy='reserved_not_tradable', model_version=config['model_version'])
    return {"agents": rows, "summary": summary, "metrics_version": ENERGY_METRICS_VERSION if is_energy(config) else METRICS_VERSION,
            "cycle": state["cycle"], "state_version": state["state_version"],
            "committed_state_version": state["state_version"],
            "units": {"resource": config["resource"]["unit"], "money": config["money"]["unit"], "utility": config["utility_unit"]}}


@precise_decimal
def evaluate_trade(config, state, terms):
    """Preview both ledger deltas, all violations, and the feasible compensation range.

    No mutation. Full diagnostic output is for the authorized observer; the HTTP
    projection must remove another enterprise's private numbers for agent users.
    """
    result = {"ok": False, "code": "invalid_format", "before": {}, "after": {},
              "delta_utility": {}, "violations": [], "observed_state_version": state["state_version"],
              "state_version": state["state_version"], "metrics_version": ENERGY_METRICS_VERSION if is_energy(config) else METRICS_VERSION}

    def fail(code, field, message, **details):
        result["violations"].append({"code": code, "field": field, "message": message, **details})
        if len(result["violations"]) == 1:
            result["code"], result["message"] = code, message

    if not isinstance(terms, dict):
        fail("invalid_format", "$", "交易条款须为对象")
        return result
    buyer_id, seller_id, qty = terms.get("buyer_id"), terms.get("seller_id"), terms.get("qty")
    if is_energy(config) and 'quantity_kwh' in terms:
        try:
            converted = quantity_ticks(config, terms['quantity_kwh'])
            if 'qty' in terms and (type(qty) is not int or qty != converted):
                raise ValueError('qty格点数与quantity_kwh电量不一致')
            qty = converted
        except ValueError as exc:
            fail('quantity_off_grid', 'quantity_kwh', str(exc))
            return result
    elif 'quantity_kwh' in terms:
        fail('invalid_unit', 'quantity_kwh', '旧积分模型不接受kWh条款')
        return result
    agents = {a["id"]: a for a in config["agents"]}
    if not isinstance(buyer_id, str) or not isinstance(seller_id, str) or buyer_id not in agents or seller_id not in agents or buyer_id == seller_id:
        fail("invalid_identity", "buyer_id/seller_id", "买卖双方须为两个已注册企业")
        return result
    if type(qty) is not int or qty <= 0 or (is_energy(config) and qty > 1000000):
        fail("invalid_format", "qty", "交易数量须为正整数")
        return result
    try:
        comp_text = decimal_text(terms.get("comp"), config["money"]["precision"])
        comp = D(comp_text)
    except (ValueError, TypeError) as exc:
        fail("invalid_format", "comp", str(exc))
        return result
    if comp < 0 or comp > D(config["money"]["max_comp_per_unit"]) * qty:
        fail("compensation_out_of_range", "comp", "总补偿超出协议上限或为负")
        return result
    result.update(buyer_id=buyer_id, seller_id=seller_id, qty=qty, comp=comp_text,
                  unit_price=str(comp / qty))
    result.update(term_units(config, qty, comp_text))
    before = {aid: agent_metrics(config, agents[aid], state["accounts"][aid]) for aid in (buyer_id, seller_id)}
    accounts = deepcopy({aid: state["accounts"][aid] for aid in (buyer_id, seller_id)})
    accounts[buyer_id]["quota"] += qty
    accounts[seller_id]["quota"] -= qty
    accounts[buyer_id]["comp_paid"] = number(D(accounts[buyer_id]["comp_paid"]) + comp, config)
    accounts[seller_id]["comp_received"] = number(D(accounts[seller_id]["comp_received"]) + comp, config)
    after = {aid: agent_metrics(config, agents[aid], accounts[aid]) for aid in (buyer_id, seller_id)}
    result.update(before=before, after=after, accounts_after=accounts)
    for aid in (buyer_id, seller_id):
        row = after[aid]
        delta = D(row["utility"]) - D(before[aid]["utility"])
        result["delta_utility"][aid] = number(delta, config)
        if row["quota"] < 0:
            fail("insufficient_quota", aid + ".quota", f"{aid} 可出售配额不足", agent_id=aid,
                 actual=row["quota"], limit=0)
        elif is_energy(config) and row['quota'] < agents[aid]['hard_min_quota']:
            fail('hard_minimum_violated', aid + '.energy_kwh', f'{aid} 交易后电量低于硬保底', agent_id=aid,
                 actual=energy(config, row['quota']), limit=agents[aid]['hard_min_energy'])
        elif row["quota"] > row["d"]:
            fail("quota_exceeds_demand", aid + ".quota", f"{aid} 交易后配额超过需求", agent_id=aid,
                 actual=row["quota"], limit=row["d"])
        if D(row["bill"]) > D(row["B"]):
            fail("budget_exceeded", aid + ".bill", f"{aid} 预测模型账单超过预算", agent_id=aid,
                 actual=row["bill"], limit=row["B"], excess=number(D(row["bill"]) - D(row["B"]), config))
        if delta < 0:
            fail("utility_decrease", aid + ".utility", f"{aid} 本笔模型收益下降", agent_id=aid,
                 delta_utility=number(delta, config))
    # Gain at zero compensation makes the IR interval directly auditable.
    buyer_zero_gain = D(after[buyer_id]["utility"]) + comp - D(before[buyer_id]["utility"])
    seller_zero_gain = D(after[seller_id]["utility"]) - comp - D(before[seller_id]["utility"])
    buyer_budget_cap = D(agents[buyer_id]["B"]) - (D(after[buyer_id]["bill"]) - comp)
    seller_budget_floor = (D(after[seller_id]["bill"]) + comp) - D(agents[seller_id]["B"])
    lower = max(D(0), -seller_zero_gain, seller_budget_floor)
    upper = min(D(config["money"]["max_comp_per_unit"]) * qty, buyer_zero_gain, buyer_budget_cap)
    quantity_feasible = all(agents[aid].get('hard_min_quota', 0) <= after[aid]["quota"] <= agents[aid]["d"] for aid in (buyer_id, seller_id))
    result["compensation_interval"] = {"minimum": number(lower, config), "maximum": number(upper, config),
                                       "exists": quantity_feasible and lower <= upper,
                                       "basis": "双方逐笔收益、预算与补偿上限；仅供授权观察者完整诊断"}
    if is_energy(config):
        cents = D('.01')
        grid_low = lower.quantize(cents, rounding=ROUND_CEILING)
        grid_high = upper.quantize(cents, rounding=ROUND_FLOOR)
        result['compensation_interval'].update(grid_minimum=format(grid_low, '.2f'), grid_maximum=format(grid_high, '.2f'),
                                                exists=quantity_feasible and grid_low <= grid_high)
    result["delta_welfare"] = number(sum((D(v) for v in result["delta_utility"].values()), D(0)), config)
    result["shortage_before"] = sum(v["shortage"] for v in before.values())
    result["shortage_after"] = sum(v["shortage"] for v in after.values())
    if not result["violations"]:
        result.update(ok=True, code="ok", message="资源、预算与逐笔个体理性校验通过")
    if is_energy(config):
        result['checks'] = {
            'resource_conservation': sum(accounts[a]['quota'] for a in accounts) == sum(state['accounts'][a]['quota'] for a in accounts),
            'compensation_conservation': sum((D(accounts[a]['comp_paid']) - D(accounts[a]['comp_received']) for a in accounts), D(0)) == sum((D(state['accounts'][a]['comp_paid']) - D(state['accounts'][a]['comp_received']) for a in accounts), D(0)),
            'hard_boundaries': quantity_feasible,
            'net_bill_budgets': all(D(v['bill']) <= D(v['B']) for v in after.values()),
            'individual_rationality': all(D(v) >= 0 for v in result['delta_utility'].values()),
            'reserved_pool_unchanged': True,
        }
    return result


def assert_invariants(config, state):
    """Raise on corrupted candidate ledgers before authoritative persistence."""
    expected = {a["id"] for a in config["agents"]}
    if set(state["accounts"]) != expected:
        raise ValueError("账户集合与已冻结企业集合不一致")
    totals = metrics(config, state)
    if totals["summary"]["allocated_quota"] + pool_ticks(config) != supply_ticks(config):
        raise ValueError("资源不守恒")
    if D(totals["summary"]["net_transfer"]) != 0:
        raise ValueError("场内补偿不守恒")
    for aid, row in totals["agents"].items():
        if type(row["quota"]) is not int or not row.get('hard_min_quota', 0) <= row["quota"] <= row["d"]:
            raise ValueError(f"{aid} 配额非法")
        if D(row["comp_paid"]) < 0 or D(row["comp_received"]) < 0:
            raise ValueError(f"{aid} 累计收支不能为负")
        if D(row["bill"]) > D(row["B"]):
            raise ValueError(f"{aid} 模型账单超预算")
    return True
