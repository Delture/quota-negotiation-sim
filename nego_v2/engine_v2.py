"""Deterministic continuous candidate engine. Storage allocates authoritative seqs."""

from copy import deepcopy

from nego_v2.evaluation import D, assert_invariants, evaluate_trade, metrics, number
from nego_v2.scenario import decimal_text
from nego_v2.policies import agent_view, own_effect
from nego_v2.electricity import active as is_energy, action_ticks, term_units, precise_decimal


@precise_decimal
def advance(config, state, actions, order=None):
    """Resolve one complete frozen-view cycle on a detached candidate.

    Acceptance is ordered first, then other actions in the supplied order. New
    offers only respond from the following cycle; the deadline is inclusive.
    Nothing returned is authoritative until the caller atomically persists it.
    """
    ids = [a["id"] for a in config["agents"]]
    if not ids:
        raise ValueError("空企业草稿不能运行")
    if not isinstance(actions, dict):
        raise ValueError("动作集合须为企业 ID 到动作的映射")
    if order is None:
        offset = (state["cycle"] + (config['run'].get('order_offset',0) if config['protocol_version']=='continuous_v2.1' else 0)) % len(ids)
        order = ids[offset:] + ids[:offset]
    else:
        order = list(order)
    if len(order) != len(ids) or set(order) != set(ids):
        raise ValueError("裁决顺序须恰好包含每家企业一次")
    assert_invariants(config, state)
    candidate = deepcopy(state)
    cycle = state["cycle"] + 1
    candidate["cycle"] = cycle
    candidate["state_version"] = state["state_version"] + 1
    events = []

    def emit(kind, actor=None, action_id=None, offer_id=None, payload=None, visibility=None):
        event = {"type": kind, "cycle": cycle, "actor_id": actor, "action_id": action_id,
                 "offer_id": offer_id, "state_version": candidate["state_version"],
                 "generation": candidate["generation"], "payload": payload or {},
                 "visibility": "public" if visibility is None else visibility}
        events.append(event)
        return event

    def failure(actor, action_id, action, code, message, offer=None, **extra):
        audience = [actor]
        if offer:
            audience = [offer["from_id"], offer["to_id"]]
        payload = {"code": code, "message": message, "action": action.get("action") if isinstance(action, dict) else None, **extra}
        if offer:
            payload.update(negotiation_id=offer["negotiation_id"], parent_offer_id=offer.get("parent_offer_id"),
                           from_id=offer["from_id"], to_id=offer["to_id"], buyer_id=offer["buyer_id"], seller_id=offer["seller_id"])
        emit("blocked", actor, action_id, action.get("offer_id") if isinstance(action, dict) else None, payload, audience)

    def register(actor, peer, action, action_id, parent=None):
        if not isinstance(peer, str) or peer not in ids or peer == actor:
            return None, ("invalid_identity", "报价对象须为另一家已注册企业")
        direction = action.get("direction")
        if direction not in ("buy", "sell"):
            return None, ("invalid_format", "报价方向须为 buy 或 sell")
        if is_energy(config):
            try:
                action = action_ticks(config, action)
            except ValueError as exc:
                return None, ('quantity_off_grid', str(exc))
        elif 'quantity_kwh' in action:
            return None, ('invalid_unit', '旧积分场景不能使用kWh数量；请新建明确的电量模型')
        outstanding=sum(o['from_id']==actor for o in candidate['offers'].values())
        if outstanding >= config['run'].get('max_pending_per_agent',64) and parent is None:
            return None, ('offer_capacity', '待回应报价达到上限，请等待既有报价裁决或过期')
        qty = action.get("qty")
        if type(qty) is not int or qty <= 0:
            return None, ("invalid_format", "数量须为正整数")
        try:
            comp = decimal_text(action.get("comp"), config["money"]["precision"])
        except (ValueError, TypeError) as exc:
            return None, ("invalid_format", str(exc))
        if D(comp) < 0 or D(comp) > D(config["money"]["max_comp_per_unit"]) * qty:
            return None, ("compensation_out_of_range", "总补偿超出协议允许范围")
        ttl = action.get("ttl_cycles", config["run"]["offer_ttl"])
        deadline = action.get("valid_until_cycle", cycle + ttl if type(ttl) is int else None)
        if type(ttl) is not int or not 1 <= ttl <= 10000 or type(deadline) is not int or not cycle < deadline <= cycle + 10000:
            return None, ("invalid_format", "报价有效期至少包含下一可响应周期，至多延长10000周期")
        oid = f"O{candidate['next_offer']}"
        buyer, seller = (actor, peer) if direction == "buy" else (peer, actor)
        if config['protocol_version'] == 'continuous_v2.1' and parent:
            if (buyer,seller) != (parent['buyer_id'],parent['seller_id']):
                return None, ('counter_direction_reversal','反报价不能反转原链买卖身份；请拒绝原报价后另开协商')
            if parent.get('message_count',1) >= config['run'].get('max_chain_messages',8):
                return None, ('chain_message_limit','该链已达到报价上限；仍可接受、拒绝或等待过期')
        if config['protocol_version'] == 'continuous_v2.1':
            view = agent_view(config,state,actor)
            feasible,_ = own_effect(view,direction,qty,comp)
            if not feasible or (direction=='buy' and qty>view['public']['quotas'][peer]):
                return None, ('own_constraint','按本人可见配额、预算或方案价值检查未通过；原条款未修正，账本未变化')
        offer = {
            "offer_id": oid, "negotiation_id": parent["negotiation_id"] if parent else "N" + str(candidate["next_offer"]),
            "parent_offer_id": parent["offer_id"] if parent else None,
            "from_id": actor, "to_id": peer, "buyer_id": buyer, "seller_id": seller,
            "direction": direction, "qty": qty, "comp": comp, "created_cycle": cycle,
            "valid_until_cycle": deadline, "reason": action.get("reason", ""), "action_id": action_id,
            "observed_state_version": action.get("observed_state_version", state["state_version"]),
        }
        offer.update(term_units(config, qty, comp))
        if config['protocol_version'] == 'continuous_v2.1':
            offer['message_count'] = parent.get('message_count',1)+1 if parent else 1
        candidate["next_offer"] += 1
        candidate["offers"][oid] = offer
        return offer, None

    actors = order + sorted((aid for aid in actions if aid not in ids), key=str)
    actors.sort(key=lambda aid: not (isinstance(actions.get(aid), dict) and actions[aid].get("action") == "accept"))
    for position, actor in enumerate(actors):
        action = deepcopy(actions.get(actor, {"action": "pass", "reason": "本周期未提交动作"}))
        action_id = action.get("action_id") if isinstance(action, dict) else None
        action_id = action_id or f"c{cycle}:g{state['generation']}:{actor}"
        input_payload = {"submitted": action, "order_index": position, "observed_state_version": state["state_version"]}
        offer_id = action.get("offer_id") if isinstance(action, dict) else None
        offer = candidate["offers"].get(offer_id) if isinstance(offer_id, str) else None
        audience = [actor]
        if offer and actor in (offer["from_id"], offer["to_id"]):
            audience = [offer["from_id"], offer["to_id"]]
            input_payload.update(negotiation_id=offer["negotiation_id"], offer_id=offer_id)
        emit("action", actor, action_id, offer_id, input_payload, audience)
        if actor not in ids:
            failure(actor, action_id, action, "invalid_identity", "未知企业身份")
            continue
        if not isinstance(action, dict):
            failure(actor, action_id, action, "invalid_format", "动作须为对象")
            continue
        if action.get("from_id", actor) != actor:
            failure(actor, action_id, action, "invalid_identity", "发送主体与认证企业身份不符")
            continue
        if "generation" in action and (type(action["generation"]) is not int or action["generation"] != state["generation"]):
            failure(actor, action_id, action, "stale_generation", "已取消或旧代次回复不能进入本周期")
            continue
        if not isinstance(action.get("reason", ""), str) or len(action.get("reason", "")) > 16000:
            failure(actor, action_id, action, "invalid_format", "公开理由须为不超过16000字的文本")
            continue
        kind = action.get("action")
        if kind == "pass":
            code = action.get("code", "passed")
            emit("passed", actor, action_id, payload={"code": code, "message": action.get("reason", "跳过本周期")}, visibility=[actor])
            continue
        if kind not in ("offer", "counter", "accept", "reject"):
            failure(actor, action_id, action, "invalid_format", "未知动作类型")
            continue
        if kind == "offer":
            new_offer, problem = register(actor, action.get("to_id"), action, action_id)
            if problem:
                failure(actor, action_id, action, *problem)
            else:
                emit("offer", actor, action_id, new_offer["offer_id"], deepcopy(new_offer), [actor, new_offer["to_id"]])
            continue
        if offer is None:
            failure(actor, action_id, action, "offer_expired", "报价不存在、已完成、被替代或已过期")
            continue
        if not offer["created_cycle"] < cycle <= offer["valid_until_cycle"]:
            failure(actor, action_id, action, "offer_expired", "报价不在可响应有效期内", offer)
            continue
        if actor != offer["to_id"] or action.get("to_id", offer["from_id"]) != offer["from_id"]:
            # Do not leak the original offer participants to an unrelated actor.
            failure(actor, action_id, action, "invalid_identity", "仅指定收件企业可回应报价")
            continue
        if kind == "counter":
            revised, problem = register(actor, offer["from_id"], action, action_id, offer)
            if problem:
                failure(actor, action_id, action, *problem, offer=offer)
            else:
                del candidate["offers"][offer_id]
                if config['protocol_version'] == 'continuous_v2.1':
                    emit('superseded',actor,action_id,offer_id,{**deepcopy(offer),'replacement_offer_id':revised['offer_id'],'message':'已由反报价替代；尚未接受或成交'},[actor,offer['from_id']])
                emit("counter", actor, action_id, revised["offer_id"], deepcopy(revised), [actor, revised["to_id"]])
            continue
        if kind == "reject":
            del candidate["offers"][offer_id]
            emit("rejected", actor, action_id, offer_id,
                 {**deepcopy(offer), "code": "counterparty_declined", "message": "收件企业主动拒绝", "response_reason": action.get("reason", "")}, audience)
            continue
        # 'accepted' is a submitted intent. Only the following trade event changes
        # the ledger. A failed evaluation must remain an accepted-but-blocked chain.
        emit("accepted", actor, action_id, offer_id,
             {**deepcopy(offer), "code": "awaiting_adjudication", "message": "对方接受，等待协议复核", "response_reason": action.get("reason", "")}, audience)
        result = evaluate_trade(config, candidate, offer)
        if not result["ok"]:
            failure(actor, action_id, action, result["code"], result["message"], offer, evaluation=result)
            continue
        welfare_before = metrics(config, candidate)["summary"]["welfare"]
        candidate["accounts"].update(deepcopy(result["accounts_after"]))
        candidate["trade_count"] += 1
        del candidate["offers"][offer_id]
        payload = {**deepcopy(offer), **result, "trade_index": candidate["trade_count"],
                   "welfare_before": welfare_before,
                   "welfare_after": number(D(welfare_before) + D(result["delta_welfare"]), config),
                   "settlement_order": position, "code": "settled", "message": "双方校验通过，成交已进入候选周期"}
        payload.pop("accounts_after", None)
        payload['summary'] = metrics(config, candidate)['summary']
        # Detailed financial values are private to these participants and observers.
        # Public projections may derive a separate terms-only view in the API.
        emit("trade", actor, action_id, offer_id, payload, [offer["buyer_id"], offer["seller_id"]])
    for oid, offer in list(candidate["offers"].items()):
        if offer["valid_until_cycle"] <= cycle:
            del candidate["offers"][oid]
            emit("expired", offer["from_id"], offer.get("action_id"), oid,
                 {**deepcopy(offer), "code": "offer_expired", "message": "包含末周期的有效期已结束"}, [offer["from_id"], offer["to_id"]])
    assert_invariants(config, candidate)
    emit("cycle_end", payload={"cycle": cycle, "state_version": candidate["state_version"], "order": order,
                               "trade_count": candidate["trade_count"], "message": "完整周期提交边界"})
    return candidate, events
