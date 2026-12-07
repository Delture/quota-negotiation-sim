"""Versioned bounded candidates built exclusively from an actor's authorized view.

This module never accepts a scenario, opponent accounts, or an offline reference.
Returned audits and memory are private to the actor and authorized observers.
"""
from copy import deepcopy
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
import hashlib
import json

from nego_v2.policies import own_effect
from nego_v2.electricity import precise_decimal


VERSION = 'rule_concession_v1'
CANDIDATE_VERSION = 'own_candidates_v1'
HYBRID_VERSION = 'hybrid_choice_v1'
MEMORY_LAYOUT_VERSION = 'active_chain_memory_v1'
BETAS = ('0.5', '1', '2')
DEFAULTS = {'plan_length': 4, 'anchor_ratio': '0.25', 'max_partners': 4,
            'max_candidates': 64, 'complete_quantity_limit': 12,
            'max_quantity_points': 8, 'max_memory_chains': 64, 'beta': '1'}


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _settings(settings):
    result = {**DEFAULTS, **(settings or {})}
    if set(result) - set(DEFAULTS):
        raise ValueError('unknown_concession_setting')
    for key in ('plan_length', 'max_partners', 'max_candidates', 'complete_quantity_limit',
                'max_quantity_points', 'max_memory_chains'):
        if type(result[key]) is not int or not 1 <= result[key] <= 10000:
            raise ValueError('invalid_concession_setting:' + key)
    if result['max_partners'] > 4 or not 4 <= result['max_candidates'] <= 64:
        raise ValueError('candidate_bound_exceeded')
    if result['max_quantity_points'] > 8 or result['max_memory_chains'] > 64 or result['complete_quantity_limit'] > 12:
        raise ValueError('candidate_bound_exceeded')
    if str(result['beta']) not in BETAS:
        raise ValueError('invalid_beta')
    result['beta'] = str(result['beta'])
    anchor = Decimal(result['anchor_ratio'])
    if not anchor.is_finite() or not 0 <= anchor <= 1:
        raise ValueError('invalid_anchor_ratio')
    result['anchor_ratio'] = str(anchor)
    return result


def _grid(value, precision, rounding):
    eta = Decimal(1).scaleb(-precision)
    return value.quantize(eta, rounding=rounding)


def _amount(value, precision):
    return format(value, f'.{precision}f')


@precise_decimal
def own_interval(view, direction, qty, peer_id=None):
    """Own IR/budget interval, with only publicly known seller quota checks."""
    p, public = view['private'], view['public']
    if direction not in ('buy', 'sell') or type(qty) is not int or qty <= 0:
        return None
    if direction == 'buy':
        if p['quota'] + qty > p['d']:
            return None
        if peer_id is not None and public['quotas'].get(peer_id, 0) < qty:
            return None
    elif qty > p['quota'] - p.get('hard_min_quota', 0):
        return None
    _, zero = own_effect(view, direction, qty, '0')
    gain = Decimal(zero['utility']) - Decimal(p['utility'])
    cap = Decimal(public['money']['max_comp_per_unit']) * qty
    if direction == 'buy':
        lower, upper = Decimal(0), min(gain, Decimal(p['B']) - Decimal(zero['bill']), cap)
    else:
        lower, upper = max(Decimal(0), -gain, Decimal(zero['bill']) - Decimal(p['B'])), cap
    precision = public['money']['precision']
    lower = _grid(lower, precision, ROUND_CEILING)
    upper = _grid(upper, precision, ROUND_FLOOR)
    if lower > upper:
        return None
    return {'minimum': _amount(lower, precision), 'maximum': _amount(upper, precision),
            'zero_compensation_gain': format(gain, 'f') if public.get('model_version') == 'electricity_single_slot_v1' else _amount(gain, precision), 'quantity': qty,
            'direction': direction, 'basis': 'own_parameters_and_public_seller_quota_only'}


def concession_price(interval, k, beta='1', plan_length=4, anchor_ratio='0.25', previous_z='0', precision=2):
    """Directional rounding stays within own interval; no binary floating point."""
    if str(beta) not in BETAS or type(k) is not int or k < 0 or type(plan_length) is not int or plan_length < 1:
        raise ValueError('invalid_concession_clock')
    with localcontext() as ctx:
        ctx.prec = 60
        t = min(Decimal(k) / plan_length, Decimal(1))
        z = t * t if str(beta) == '0.5' else t if str(beta) == '1' else t.sqrt()
        z = max(Decimal(previous_z), z)
        lower, upper = Decimal(interval['minimum']), Decimal(interval['maximum'])
        ratio = Decimal(anchor_ratio)
        if interval['direction'] == 'buy':
            anchor = lower + (upper - lower) * ratio
            price = anchor + (upper - anchor) * z
            price = _grid(price, precision, ROUND_FLOOR)
        else:
            anchor = lower + (upper - lower) * (1 - ratio)
            price = lower + (anchor - lower) * (1 - z)
            price = _grid(price, precision, ROUND_CEILING)
        price = min(upper, max(lower, price))
        return {'comp': _amount(price, precision), 'z': str(z), 'k': k, 'beta': str(beta),
                'K': plan_length, 'anchor': str(anchor), 'rounding': 'floor_buy_ceil_sell'}


def _quantities(view, direction, peer, settings, current=None):
    p = view['private']
    limit = min(p['d'] - p['quota'], view['public']['quotas'][peer]) if direction == 'buy' else p['quota'] - p.get('hard_min_quota', 0)
    if limit <= 0:
        return [], True
    if limit <= settings['complete_quantity_limit']:
        return list(range(1, limit + 1)), True
    turning = p['m'] - p['quota'] if direction == 'buy' else p['quota'] - p['m']
    points = sorted({q for q in (1, 2, limit, turning, turning - 1, turning + 1, current)
                     if type(q) is int and 1 <= q <= limit})
    return points[:settings['max_quantity_points']], False


def _memory(view, memory, settings):
    source = memory or {'version': CANDIDATE_VERSION, 'chains': {}, 'pending': []}
    if source.get('version') != CANDIDATE_VERSION:
        raise ValueError('unsupported_candidate_memory_version')
    active = {offer['negotiation_id'] for offer in view.get('inbox', []) + view.get('outbox', [])}
    # Negotiation IDs never resume after settlement, rejection or expiry.
    # Project before copying: closed history belongs in immutable event audit,
    # not in every candidate's transactional decision state.
    result = {'version': CANDIDATE_VERSION, 'layout_version': MEMORY_LAYOUT_VERSION,
              'chains': {key: deepcopy(value) for key, value in source.get('chains', {}).items() if key in active},
              'pending': deepcopy(source.get('pending', []))}
    aid, cycle = view['private']['id'], view['public']['cycle']
    # A new offer receives its engine-assigned negotiation ID only after commit.
    # Bind its private opening clock when the next authorized view supplies that ID.
    for offer in sorted(view.get('inbox', []) + view.get('outbox', []), key=lambda o: (o['from_id'] != aid, o['offer_id'])):
        key = offer['negotiation_id']
        for opening in list(result['pending']):
            own_opening = offer['from_id'] == aid and offer['created_cycle'] == opening['cycle']
            later_counter = offer.get('parent_offer_id') and offer['created_cycle'] > opening['cycle']
            if (offer['buyer_id'], offer['seller_id']) == (opening['buyer_id'], opening['seller_id']) and (own_opening or later_counter):
                result['chains'].setdefault(key, opening['clock'])
                result['pending'].remove(opening)
                break
    result['pending'] = [x for x in result['pending'] if cycle <= x['cycle'] + view['public'].get('offer_ttl', 1) + 2]
    keys = sorted(result['chains'], key=lambda key: (-result['chains'][key].get('last_cycle', 0), key))
    result['chains'] = {key: result['chains'][key] for key in keys[:settings['max_memory_chains']]}
    return result


@precise_decimal
def candidates(view, memory=None, settings=None):
    """Return bounded private choices; only the selected choice advances memory.

    top-level next_memory is the no-selection state. memory_by_candidate is for
    the trusted runtime, and must not be copied into a public message.
    """
    settings = _settings(settings)
    mem = _memory(view, memory, settings)
    p, public = view['private'], view['public']
    cycle, aid, precision = public['cycle'], p['id'], public['money']['precision']
    state_hash = _hash({key: p[key] for key in ('quota', 'bill', 'comp_paid', 'comp_received')})
    choices, memory_by_candidate, attempted = [], {}, 0
    coverage = {'partner_limit': settings['max_partners'], 'candidate_limit': settings['max_candidates'],
                'quantity_complete': True, 'candidate_truncated': False, 'partners_considered': [],
                'meaning': 'omitted_candidates_are_not_a_proof_of_no_feasible_trade'}

    def add(action, beta=None, prediction=None, clock=None, chain=None, peer=None):
        nonlocal attempted
        attempted += 1
        # Always reserve one slot for an explicit pass.
        if len(choices) >= settings['max_candidates'] - 1 and action['action'] != 'pass':
            coverage['candidate_truncated'] = True
            return
        record = {'action': action, 'beta': beta, 'own_prediction': prediction, 'concession': clock}
        cid = 'C-' + _hash(record)[:20]
        if cid in memory_by_candidate:
            return
        record['candidate_id'] = cid
        choices.append(record)
        nxt = deepcopy(mem)
        if chain or peer:
            prior = deepcopy(nxt['chains'].get(chain, {})) if chain else {}
            same_state = prior.get('state_hash') == state_hash
            z_by_qty = prior.get('z_by_qty', {}) if same_state else {}
            if clock:
                z_by_qty[str(action.get('qty', clock.get('qty')))] = clock['z']
            updated = {'k': prior.get('k', 0) + 1, 'state_hash': state_hash,
                       'z_by_qty': z_by_qty, 'last_cycle': cycle,
                       'recalculation': 'same_own_account' if same_state else 'own_account_changed_or_new_chain'}
            if chain:
                nxt['chains'][chain] = updated
            else:
                buyer, seller = (aid, peer) if action['direction'] == 'buy' else (peer, aid)
                nxt['pending'].append({'buyer_id': buyer, 'seller_id': seller, 'cycle': cycle, 'clock': updated})
        ordered = sorted(nxt['chains'], key=lambda key: (-nxt['chains'][key].get('last_cycle', 0), key))
        nxt['chains'] = {key: nxt['chains'][key] for key in ordered[:settings['max_memory_chains']]}
        memory_by_candidate[cid] = nxt

    def planned(direction, qty, peer, chain, beta):
        interval = own_interval(view, direction, qty, peer)
        if interval is None:
            return None
        previous = mem['chains'].get(chain, {}) if chain else {}
        same_state = previous.get('state_hash') == state_hash
        clock = concession_price(interval, previous.get('k', 0), beta, settings['plan_length'],
                                 settings['anchor_ratio'], previous.get('z_by_qty', {}).get(str(qty), '0') if same_state else '0', precision)
        clock.update(qty=qty, interval=interval, own_state_hash=state_hash,
                     recalculation='same_own_account' if same_state else 'own_account_changed_or_new_chain')
        ok, after = own_effect(view, direction, qty, clock['comp'])
        if not ok:
            raise AssertionError('candidate_violates_own_interval')
        prediction = {key: after[key] for key in ('quota', 'bill', 'utility', 'comp_paid', 'comp_received')}
        prediction['delta_utility'] = format(Decimal(after['utility']) - Decimal(p['utility']), 'f') if public.get('model_version') == 'electricity_single_slot_v1' else _amount(Decimal(after['utility']) - Decimal(p['utility']), precision)
        return clock, prediction

    inbox = sorted((o for o in view.get('inbox', []) if o['created_cycle'] < cycle <= o['valid_until_cycle']),
                   key=lambda o: (o['valid_until_cycle'], o['offer_id']))
    for offer in inbox:
        chain, peer = offer['negotiation_id'], offer['from_id']
        direction = 'buy' if offer['buyer_id'] == aid else 'sell'
        for beta in BETAS:
            result = planned(direction, offer['qty'], peer, chain, beta)
            ok, after = own_effect(view, direction, offer['qty'], offer['comp'])
            if result and ok:
                clock, _ = result
                price = Decimal(offer['comp'])
                threshold = Decimal(clock['comp'])
                if (direction == 'buy' and price <= threshold) or (direction == 'sell' and price >= threshold):
                    prediction = {key: after[key] for key in ('quota', 'bill', 'utility', 'comp_paid', 'comp_received')}
                    prediction['delta_utility'] = format(Decimal(after['utility']) - Decimal(p['utility']), 'f') if public.get('model_version') == 'electricity_single_slot_v1' else _amount(Decimal(after['utility']) - Decimal(p['utility']), precision)
                    add({'action': 'accept', 'offer_id': offer['offer_id'], 'reason': '来价满足本人预算、收益要求及本次计划阈值'}, beta, prediction, clock, chain)
        quantities, complete = _quantities(view, direction, peer, settings, offer['qty'])
        if offer.get('message_count', 1) >= public.get('max_chain_messages', 8):
            quantities = []
        coverage['quantity_complete'] &= complete
        # Current quantity first makes parent/child price changes easy to audit.
        quantities.sort(key=lambda q: (q != offer['qty'], -q))
        for qty in quantities:
            for beta in BETAS:
                result = planned(direction, qty, peer, chain, beta)
                if result:
                    clock, prediction = result
                    add({'action': 'counter', 'offer_id': offer['offer_id'], 'direction': direction, 'qty': qty,
                         'comp': clock['comp'], 'reason': '依据本人可行区间和链内让步计划修订条款'}, beta, prediction, clock, chain)
        add({'action': 'reject', 'offer_id': offer['offer_id'], 'reason': '拒绝本次来价；不表示对手真实底价已知'}, chain=chain)

    if not inbox and not view.get('outbox'):
        direction = 'sell' if p['quota'] > p['m'] else 'buy'
        peers = [key for key in sorted(public['quotas']) if key != aid]
        peers.sort(key=lambda peer: (public['quotas'][peer] if direction == 'sell' else -public['quotas'][peer], peer))
        if peers:
            offset = (cycle - 1 + sorted(public['quotas']).index(aid)) % len(peers)
            peers = peers[offset:] + peers[:offset]
        coverage['partner_total'] = len(peers)
        peers = peers[:settings['max_partners']]
        coverage['partners_considered'] = peers
        for peer in peers:
            quantities, complete = _quantities(view, direction, peer, settings)
            coverage['quantity_complete'] &= complete
            for qty in sorted(quantities, reverse=True):
                for beta in BETAS:
                    result = planned(direction, qty, peer, None, beta)
                    if result:
                        clock, prediction = result
                        add({'action': 'offer', 'to_id': peer, 'direction': direction, 'qty': qty,
                             'comp': clock['comp'], 'reason': '依据公开配额和本人可行区间提出条款'}, beta, prediction, clock, peer=peer)
    add({'action': 'pass', 'reason': '等待当前报价回应' if view.get('outbox') and not inbox else '本周期选择等待；不等同于无改善机会'})
    coverage.update(generated=len(choices), attempted=attempted, partner_truncated=coverage.get('partner_total', 0) > len(coverage['partners_considered']))
    content = {'version': CANDIDATE_VERSION, 'settings': settings, 'view_hash': _hash(view), 'candidates': choices, 'coverage': coverage}
    return {**content, 'hash': _hash(content), 'next_memory': mem, 'memory_by_candidate': memory_by_candidate}


def _select(bundle, selected, reason=None, strategy=VERSION):
    action = deepcopy(selected['action'])
    if reason is not None:
        if not isinstance(reason, str) or len(reason) > 16000:
            raise ValueError('invalid_public_reason')
        action['reason'] = reason
    audit = {'strategy_version': strategy, 'candidate_version': bundle['version'], 'candidate_hash': bundle['hash'],
             'view_hash': bundle['view_hash'], 'coverage': bundle['coverage'], 'candidate_id': selected['candidate_id'],
             'selected_beta': selected['beta'], 'own_prediction': selected['own_prediction'],
             'concession': selected['concession'], 'candidates': deepcopy(bundle['candidates']),
             'public_reason': action.get('reason', ''), 'fallback': False}
    return action, deepcopy(bundle['memory_by_candidate'][selected['candidate_id']]), audit


def rule_decide(view, memory=None, settings=None):
    bundle = candidates(view, memory, settings)
    beta = bundle['settings']['beta']
    allowed = [c for c in bundle['candidates'] if c['beta'] in (None, beta)]
    # Preserve expiry/ID and partner/quantity generation priority; do not use
    # opponent truth or rank by predicted counterparty benefit.
    rank = {'accept': 0, 'counter': 1, 'reject': 2, 'offer': 3, 'pass': 4}
    selected = min(enumerate(allowed), key=lambda row: (rank[row[1]['action']['action']], row[0]))[1]
    return _select(bundle, selected)


def hybrid_context(bundle):
    # Repeating private clocks/intervals could overflow the request context.
    # The saved audit retains them; the model gets exact terms and own effects.
    rows = []
    for candidate in bundle['candidates']:
        prediction = candidate['own_prediction']
        rows.append({'candidate_id': candidate['candidate_id'],
                     'action': {key: deepcopy(value) for key, value in candidate['action'].items() if key != 'reason'},
                     'beta': candidate['beta'],
                     'own_prediction': {key: prediction[key] for key in ('quota', 'bill', 'utility', 'delta_utility')} if prediction else None})
    return {'version': bundle['version'], 'hash': bundle['hash'], 'candidates': rows,
            'transmitted_count': len(rows), 'transmitted_hash': _hash(rows),
            'coverage': {key: deepcopy(bundle['coverage'][key]) for key in
                         ('quantity_complete', 'candidate_truncated', 'partner_truncated', 'generated')},
            'disclosure': 'full_selected_terms_and_own_effects; detailed_clocks_remain_in_private_audit'}


def hybrid_decide(text, bundle):
    from nego_v2.model_gateway import parse_json
    value = parse_json(text) if isinstance(text, str) else deepcopy(text)
    if not isinstance(value, dict) or set(value) - {'candidate_id', 'beta', 'reason'}:
        raise ValueError('invalid_candidate_selection_fields')
    selected = next((c for c in bundle['candidates'] if c['candidate_id'] == value.get('candidate_id')), None)
    if selected is None:
        raise ValueError('unknown_candidate_id')
    if 'beta' in value and (str(value['beta']) not in BETAS or str(value['beta']) != selected['beta']):
        raise ValueError('candidate_beta_mismatch')
    return _select(bundle, selected, value.get('reason'), HYBRID_VERSION)


HYBRID_SYSTEM_PROMPT = '''你是企业协商助手。只使用本企业授权视图及本次候选表。
选择一个candidate_id，可附该候选已有的beta档位（0.5、1、2）和简短公开reason。
只输出JSON对象，不能改写数量、金额、伙伴或动作，不能创造候选或调用工具。
候选只保证本人可行，对手是否接受仍未知。不要把候选表、本人底价或私有效用复制进公开reason。
公开理由是策略声明，不是系统核验事实。方案价值U不是实际利润。不声称达成纳什均衡。'''
