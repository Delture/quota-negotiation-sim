"""五家企业共用的交易控制器。每轮先收齐动作，再按给定顺序结算。"""

from copy import deepcopy

from legacy.config import BASE_FEE, ENTERPRISES, MAX_COMP_PER_UNIT, MAX_ROUNDS, SCENARIOS
from legacy.config import calc_bill, calc_utility


def _balance(ent, quota, net_transfer):
    return {
        "quota": quota,
        "net_transfer": net_transfer,
        "bill": calc_bill(quota, net_transfer),
        "utility": calc_utility(ent, quota, net_transfer),
    }


def _check_terms(qty, comp):
    if type(qty) is not int or qty <= 0:
        raise ValueError("数量必须是正整数")
    if type(comp) not in (int, float) or not 0 <= comp <= MAX_COMP_PER_UNIT * qty:
        raise ValueError("总补偿超出允许范围")


class MarketEnv:
    def __init__(self, scenario="normal_100"):
        settings = SCENARIOS[scenario]
        self.enterprises = deepcopy(ENTERPRISES)
        for agent_id, budget in settings["budget_overrides"].items():
            self.enterprises[agent_id]["B"] = budget
        self.public_trades = []
        self._next_offer_id = 1
        self.reset_period(1, settings["total_supply"], settings["initial_quota"])

    @property
    def welfare(self):
        # 内部补偿在求和时相抵，用零补偿计算可避免小数相加的舍入误差。
        return sum(calc_utility(self.enterprises[i], row["quota"], 0)
                   for i, row in self.balances.items())

    def reset_period(self, period_idx, total_supply, initial_quota, keep_public_history=True):
        """initial_quota 是每家的整数初始配额。下一时段从第 1 轮、零净支出开始。"""
        if type(initial_quota) is not int or initial_quota < 0:
            raise ValueError("每家初始配额必须是非负整数")
        if type(total_supply) is not int or initial_quota * len(self.enterprises) > total_supply:
            raise ValueError("总供给不足或不是整数")
        for ent in self.enterprises.values():
            if initial_quota > ent["d"] or calc_bill(initial_quota, 0) > ent["B"]:
                raise ValueError("初始配额超出企业需求或预算")

        self.period_idx = period_idx
        self.round_idx = 1  # 下一次 step 将处理的轮次
        self.total_supply = total_supply
        self.initial_quota = initial_quota
        self.balances = {i: _balance(ent, initial_quota, 0) for i, ent in self.enterprises.items()}
        self.initial_welfare = self.welfare
        self.pending_offers = {}
        if not keep_public_history:
            self.public_trades.clear()

    def get_agent_view(self, agent_id, hide_reason=False):
        """企业只收到公开信息、自己的账本和自己参与的报价。"""
        private = {"id": agent_id, **self.enterprises[agent_id], **self.balances[agent_id]}
        public = {
            "period_idx": self.period_idx,
            "round_idx": self.round_idx,
            "total_supply": self.total_supply,
            "quotas": {i: row["quota"] for i, row in self.balances.items()},
            "trades": [row.copy() for row in self.public_trades],
            "rules": {
                "base_fee": BASE_FEE, "max_comp_per_unit": MAX_COMP_PER_UNIT, "max_rounds": MAX_ROUNDS,
                "settlement": "买方支付总补偿。成交须满足双方配额和预算限制，且双方收益均不下降。",
                "timing": "每轮每家一个动作。新报价下轮生效，截止轮仍有效。末轮仅接受、拒绝或跳过。",
            },
        }
        inbox, outbox = [], []
        for offer in self.pending_offers.values():
            if agent_id in (offer["from_id"], offer["to_id"]):
                message = offer.copy()
                if hide_reason:
                    message.pop("reason")
                if offer["to_id"] == agent_id:
                    inbox.append(message)
                else:
                    outbox.append(message)
        return {"public": public, "private": private, "inbox": inbox, "outbox": outbox}

    def snapshot(self):
        """供评估和回放使用的完整当期账本。"""
        return {
            "period_idx": self.period_idx, "total_supply": self.total_supply,
            "initial_quota": self.initial_quota, "initial_welfare": self.initial_welfare,
            "welfare": self.welfare,
            "enterprises": {
                i: {**ent, **self.balances[i], "initial_utility": calc_utility(ent, self.initial_quota, 0)}
                for i, ent in self.enterprises.items()
            },
        }

    def _register(self, actor, peer, action):
        if not isinstance(peer, str) or peer not in self.enterprises or peer == actor:
            raise ValueError("报价对象须是另一家园区企业")
        direction = action.get("direction")
        if direction not in ("buy", "sell"):
            raise ValueError("报价方向须为 buy 或 sell")
        qty, comp = action.get("qty"), action.get("comp")
        _check_terms(qty, comp)
        deadline = action.get("valid_until_round", self.round_idx + 1)
        if type(deadline) is not int or not self.round_idx < deadline <= MAX_ROUNDS:
            raise ValueError("有效期须在下一轮至末轮之间")

        offer_id = f"P{self.period_idx}-{self._next_offer_id}"
        self._next_offer_id += 1
        self.pending_offers[offer_id] = {
            "offer_id": offer_id, "from_id": actor, "to_id": peer, "direction": direction,
            "qty": qty, "comp": comp, "created_round": self.round_idx,
            "valid_until_round": deadline, "reason": action.get("reason", ""),
        }
        return offer_id

    def _settle(self, offer):
        buyer, seller = offer["from_id"], offer["to_id"]
        if offer["direction"] == "sell":
            buyer, seller = seller, buyer
        qty, comp = offer["qty"], offer["comp"]
        _check_terms(qty, comp)

        before = {buyer: self.balances[buyer], seller: self.balances[seller]}
        after = {}
        gains = {}
        for agent_id, units, payment in ((buyer, qty, comp), (seller, -qty, -comp)):
            ent = self.enterprises[agent_id]
            old_quota = before[agent_id]["quota"]
            quota = old_quota + units
            if not 0 <= quota <= ent["d"]:
                raise ValueError(f"{agent_id} 的配额超出范围")
            row = _balance(ent, quota, before[agent_id]["net_transfer"] + payment)
            if row["bill"] > ent["B"]:
                raise ValueError(f"{agent_id} 的账单超出预算")
            # 历史净支出在前后收益之差中相抵，只扣本笔的付款。
            gains[agent_id] = calc_utility(ent, quota, 0) - calc_utility(ent, old_quota, 0) - payment
            if gains[agent_id] < 0:
                raise ValueError(f"{agent_id} 的收益会下降")
            after[agent_id] = row

        # 双方都通过后才更新账本；下一笔接受将读到这次结算的结果。
        welfare_before = self.welfare
        self.balances.update(after)
        summary = {
            "period_idx": self.period_idx, "round_idx": self.round_idx,
            "offer_id": offer["offer_id"], "buyer_id": buyer, "seller_id": seller,
            "qty": qty, "comp": comp,
        }
        self.public_trades.append(summary)
        welfare_after = self.welfare
        return {
            **summary, "before": before, "after": after, "delta_utility": gains,
            "welfare_before": welfare_before, "welfare_after": welfare_after,
            "delta_welfare": welfare_after - welfare_before,
        }

    def _apply_action(self, actor, action, trades):
        if actor not in self.enterprises:
            raise ValueError("未知企业")
        if not isinstance(action, dict):
            raise ValueError("动作须为字典")
        if action.get("from_id", actor) != actor:
            raise ValueError("发送方身份不符")
        if not isinstance(action.get("reason", ""), str):
            raise ValueError("报价理由须为文本")
        kind = action.get("action")
        if kind == "pass":
            return "passed", None, "跳过本轮"
        if kind not in ("offer", "counter", "accept", "reject"):
            raise ValueError("未知动作")
        if self.round_idx == 1 and kind == "accept":
            raise ValueError("首轮不能接受报价")
        if self.round_idx == MAX_ROUNDS and kind in ("offer", "counter"):
            raise ValueError("末轮不能登记新报价")
        if kind == "offer":
            new_id = self._register(actor, action.get("to_id"), action)
            return "registered", new_id, "已登记报价"

        offer_id = action.get("offer_id")
        offer = self.pending_offers.get(offer_id) if isinstance(offer_id, str) else None
        if offer is None or not offer["created_round"] < self.round_idx <= offer["valid_until_round"]:
            raise ValueError("报价不存在或不在有效轮次内")
        if actor != offer["to_id"] or action.get("to_id", offer["from_id"]) != offer["from_id"]:
            raise ValueError("仅原报价的收件企业可向发件企业回应")
        if kind == "counter":
            new_id = self._register(actor, offer["from_id"], action)
            del self.pending_offers[offer_id]
            return "registered", new_id, "反报价已替换原报价"
        if kind == "accept":
            trades.append(self._settle(offer))
            del self.pending_offers[offer_id]
            return "accepted", offer_id, "双方校验通过，已成交"
        del self.pending_offers[offer_id]
        return "rejected", offer_id, "收件企业拒绝报价"

    def step(self, actions_by_agent, round_order):
        """按五家企业的完整 round_order 裁决，缺席视为 pass。

        offer 的编号由环境分配，有效期默认到下一轮。counter、accept、reject
        引用旧 offer_id。登记结果的 offer 字段是完整的新报价，submitted 保留原动作。
        """
        if self.round_idx > MAX_ROUNDS:
            raise ValueError("本时段已结束")
        order = list(round_order)
        if len(order) != len(self.enterprises) or set(order) != set(self.enterprises):
            raise ValueError("轮转顺序必须恰好包含每家企业一次")
        events, trades = [], []
        actors = order + [i for i in actions_by_agent if i not in self.enterprises]
        for position, actor in enumerate(actors):
            submitted = actions_by_agent.get(actor)
            if submitted is None:
                submitted = {"action": "pass", "reason": "未提交动作"}
            fields = submitted if isinstance(submitted, dict) else {}
            events.append({
                "period_idx": self.period_idx, "round_idx": self.round_idx, "order_idx": position,
                "agent_id": actor, "action": fields.get("action"), "submitted": submitted,
                "offer_id": fields.get("offer_id"),
            })

        # 稳定排序只将接受动作提前，同一组内仍按预设轮转顺序裁决。
        events.sort(key=lambda event: event["action"] != "accept")
        for event in events:
            try:
                status, offer_id, reason = self._apply_action(event["agent_id"], event["submitted"], trades)
                event.update(status=status, offer_id=offer_id, reason=reason)
                if status == "registered":
                    event["offer"] = self.pending_offers[offer_id]
            except ValueError as exc:
                event.update(status="rejected", reason=str(exc))

        result = {"period_idx": self.period_idx, "round_idx": self.round_idx,
                  "round_order": order, "actions": events, "trades": trades}
        self.round_idx += 1
        self.pending_offers = {key: offer for key, offer in self.pending_offers.items()
                               if offer["valid_until_round"] >= self.round_idx}
        return deepcopy(result)
