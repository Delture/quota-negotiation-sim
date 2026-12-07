"""Observer-only offline diagnostics. Never import this from an online policy.

The caller enforces observer authorization. Every result identifies the frozen
state, finite search coverage, money grid, objective and its interpretation.
"""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext

from nego_v2.evaluation import agent_metrics, evaluate_trade, metrics, number
from nego_v2.electricity import term_units, precise_decimal


REFERENCE_VERSION = 'bilateral_discrete_nash_v1'
OPPORTUNITY_VERSION = 'bilateral_strict_opportunities_v1'
DISCLAIMER = '全信息离线离散参考；不交易时的当前账户是分歧点，不是未来继续价值；不构成纳什均衡证明'
WELFARE_SCOPE = ('全信息福利松弛上界：忽略预算、初始产权、逐笔个体理性及交易可达性；'
                 '允许重新分配当前公共池并闲置部分供给。不是在原协议下保证可达的成交方案。')


def _pair_state(config, state, first, second):
    agents = {a['id']: a for a in config['agents']}
    if first == second or first not in agents or second not in agents:
        raise ValueError('reference_requires_two_registered_agents')
    rows = {aid: agent_metrics(config, agents[aid], state['accounts'][aid]) for aid in (first, second)}
    return agents, rows


def _terms(config, state, agents, rows, buyer, seller, qty):
    """Exact full-information scalar interval, deliberately outside policies."""
    base = Decimal(config['money']['base_fee'])
    b, s = rows[buyer], rows[seller]
    ab, ass = dict(state['accounts'][buyer]), dict(state['accounts'][seller])
    ab['quota'] += qty
    ass['quota'] -= qty
    after_b = agent_metrics(config, agents[buyer], ab)
    after_s = agent_metrics(config, agents[seller], ass)
    gain = Decimal(after_b['utility']) - Decimal(b['utility'])
    loss = Decimal(s['utility']) - Decimal(after_s['utility'])
    lower = max(Decimal(0), loss, Decimal(s['bill']) - base * qty - Decimal(s['B']))
    upper = min(gain, Decimal(b['B']) - Decimal(b['bill']) - base * qty,
                Decimal(config['money']['max_comp_per_unit']) * qty)
    eta = Decimal(1).scaleb(-config['money']['precision'])
    lo = lower.quantize(eta, rounding=ROUND_CEILING)
    hi = upper.quantize(eta, rounding=ROUND_FLOOR)
    return gain, loss, lower, upper, lo, hi, eta


def bilateral_nash(config, state, first, second, max_quantities=10000, max_ties=100):
    """Enumerate positive integer quantities in both directions and optimal grids.

    A finite max_quantities bounds work, not a claim of exactness. `complete` is
    false when truncated. For each q a concave quadratic only needs the feasible
    grid neighbors of clip((g+l)/2, L, H). Ties use welfare then lexical terms;
    the secondary rule is explicit, never an epsilon alteration of the product.
    """
    if type(max_quantities) is not int or max_quantities < 1 or type(max_ties) is not int or not 1 <= max_ties <= 1000:
        raise ValueError('invalid_reference_bound')
    with localcontext() as ctx:
        ctx.prec = 60
        agents, rows = _pair_state(config, state, first, second)
        no_trade = {'action': 'no_trade', 'buyer_id': None, 'seller_id': None, 'qty': 0,
                    'comp': number(0, config), 'nash_product': '0', 'delta_utility': {first: number(0, config), second: number(0, config)},
                    'delta_welfare': number(0, config)}
        best_product, best_welfare = Decimal(0), Decimal(0)
        best, ties, tie_count = no_trade, [no_trade], 1
        scanned, total, feasible = 0, 0, 0
        strict, one_sided = 0, 0
        direction_ranges = []
        for buyer, seller in ((first, second), (second, first)):
            limit = min(agents[buyer]['d'] - state['accounts'][buyer]['quota'], state['accounts'][seller]['quota'] - agents[seller].get('hard_min_quota', 0))
            total += max(0, limit)
            available = min(max(0, limit), max(0, max_quantities - scanned))
            direction_ranges.append({'buyer_id': buyer, 'seller_id': seller, 'quantity_from': 1 if available else None,
                                     'quantity_to': available or None, 'possible_quantities': max(0, limit),
                                     'scanned_quantities': available})
            for qty in range(1, available + 1):
                scanned += 1
                gain, loss, lower, upper, lo, hi, eta = _terms(config, state, agents, rows, buyer, seller, qty)
                if lo > hi:
                    continue
                feasible += 1
                welfare = gain - loss
                if welfare > 0:
                    strict += 1
                optimum = min(hi, max(lo, (gain + loss) / 2))
                prices = sorted({max(lo, min(hi, optimum.quantize(eta, rounding=rounding)))
                                 for rounding in (ROUND_FLOOR, ROUND_CEILING)})
                if welfare > 0 and all((gain - p) * (p - loss) == 0 for p in prices):
                    one_sided += 1
                for price in prices:
                    terms = {'buyer_id': buyer, 'seller_id': seller, 'qty': qty, 'comp': number(price, config)}
                    check = evaluate_trade(config, state, terms)
                    if not check['ok']:
                        raise AssertionError('reference_interval_failed_engine_check')
                    product = (gain - price) * (price - loss)
                    row = {'action': 'trade', **terms, 'nash_product': str(product),
                           'delta_utility': check['delta_utility'], 'delta_welfare': check['delta_welfare'],
                           'interval': {'minimum': str(lower), 'maximum': str(upper),
                                        'grid_minimum': str(lo), 'grid_maximum': str(hi)},
                           'buyer_zero_compensation_gain': str(gain), 'seller_zero_compensation_loss': str(loss)}
                    row.update(term_units(config, qty, price))
                    if product > best_product:
                        best_product, best_welfare = product, welfare
                        best, ties, tie_count = row, [row], 1
                    elif product == best_product:
                        tie_count += 1
                        if len(ties) < max_ties:
                            ties.append(row)
                        lexical = lambda item: (item['buyer_id'] or '', item['seller_id'] or '', item['qty'], Decimal(item['comp']))
                        if welfare > best_welfare or (welfare == best_welfare and lexical(row) < lexical(best)):
                            best, best_welfare = row, welfare
        complete = scanned == total
        status = ('optimal' if feasible else 'infeasible_positive_trade') if complete else 'partial'
        return {'reference_version': REFERENCE_VERSION, 'status': status, 'complete': complete,
                'first_id': first, 'second_id': second, 'state_version': state['state_version'], 'cycle': state['cycle'],
                'config_hash': config.get('config_hash'), 'disagreement_utilities': {aid: rows[aid]['utility'] for aid in (first, second)},
                'objective': 'equal_weight_delta_U_b_times_delta_U_s', 'money_grid': str(Decimal(1).scaleb(-config['money']['precision'])),
                'max_product': str(best_product), 'best': best, 'ties': ties, 'tie_count': tie_count,
                'ties_truncated': tie_count > len(ties), 'tie_break': 'maximum_welfare_then_buyer_seller_quantity_price_lexical',
                'degenerate': best_product == 0, 'has_strict_welfare_improvement': strict > 0,
                'has_only_one_side_strict_case': one_sided > 0, 'feasible_quantities': feasible,
                'strict_improving_quantities': strict, 'coverage': {'scanned_quantities': scanned, 'total_quantities': total,
                'fraction': str(Decimal(scanned) / total) if total else '1', 'directions': direction_ranges},
                'scope': DISCLAIMER, 'authority': 'observer_only_full_information_offline'}


@precise_decimal
def remaining_opportunities(config, state, max_pairs=100, start_pair=0, max_quantities_per_pair=10000):
    """A bounded page of pairs; zero on a partial page never means stability."""
    if type(max_pairs) is not int or not 1 <= max_pairs <= 10000 or type(start_pair) is not int or start_pair < 0:
        raise ValueError('invalid_pair_scan_bound')
    ids = sorted(a['id'] for a in config['agents'])
    pairs = [(first, second) for index, first in enumerate(ids) for second in ids[index + 1:]]
    selected = pairs[start_pair:start_pair + max_pairs]
    results = [bilateral_nash(config, state, first, second, max_quantities=max_quantities_per_pair, max_ties=1)
               for first, second in selected]
    improving = [r for r in results if r['has_strict_welfare_improvement']]
    complete = start_pair == 0 and len(selected) == len(pairs) and all(r['complete'] for r in results)
    m = metrics(config, state)
    return {'reference_version': OPPORTUNITY_VERSION, 'state_version': state['state_version'], 'cycle': state['cycle'],
            'config_hash': config.get('config_hash'), 'complete': complete,
            'status': 'opportunities_found' if improving else 'no_bilateral_strict_improvement' if complete else 'none_found_in_partial_scan',
            'definition': 'both_delta_U_nonnegative_and_sum_strictly_positive',
            'improving_pair_count': len(improving), 'strict_improving_quantity_count': sum(r['strict_improving_quantities'] for r in results),
            'coverage': {'pair_start': start_pair, 'pair_end_exclusive': start_pair + len(selected),
                         'scanned_pairs': len(selected), 'total_pairs': len(pairs),
                         'fraction': str(Decimal(len(selected)) / len(pairs)) if pairs else '1',
                         'all_scanned_quantities_complete': all(r['complete'] for r in results)},
            'next_pair': start_pair + len(selected), 'has_more': start_pair + len(selected) < len(pairs),
            'pairs': results, 'actual_welfare': m['summary']['welfare'], 'initial_welfare': number(
                sum(Decimal(a['baseline_utility']) for a in m['agents'].values()), config),
            'welfare_gain': m['summary']['utility_gain'], 'shortage': m['summary']['shortage'],
            'scope': DISCLAIMER, 'authority': 'observer_only_full_information_offline'}
