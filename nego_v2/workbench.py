"""Cursor-scoped resource overview and sparse committed transfer matrix."""
from decimal import Decimal
import json

from nego_v2.electricity import active, energy, precise_decimal
from nego_v2 import projections


@precise_decimal
def overview(store, sid, principal, cursor=None):
    projections.check_session(principal, sid)
    with store.lock:
        raw = store.get(sid, cursor)
        end = cursor if cursor is not None else raw['last_seq']
        snap = projections.snapshot(raw, principal)
        cells = {}
        count = total = 0
        for row in store.conn.execute("SELECT data FROM v2_events WHERE session_id=? AND type='trade' AND seq<=? ORDER BY seq", (sid, end)):
            event = projections.event(json.loads(row[0]), principal)
            if event is None:
                continue
            terms = event['payload']
            key = (terms['seller_id'], terms['buyer_id'])
            cell = cells.setdefault(key, dict(seller_id=key[0], buyer_id=key[1], qty=0,
                                             compensation=Decimal(0), trades=0, last_event_seq=0))
            cell['qty'] += terms['qty']
            cell['compensation'] += Decimal(terms['comp'])
            cell['trades'] += 1
            cell['last_event_seq'] = event['seq']
            total += terms['qty']
            count += 1
        config = raw['config']
        for cell in cells.values():
            cell['compensation'] = format(cell['compensation'], 'f')
            cell['quantity'] = energy(config, cell['qty']) if active(config) else str(cell['qty'])
        return {'session_id': sid, 'cursor_seq': end, 'event_seq': end,
                'state_version': raw['state']['state_version'], 'model_version': config['model_version'],
                'metrics_version': snap['metrics']['metrics_version'],
                'resource_id': config['resource']['id'], 'delivery_slot': config['resource']['delivery_slot'],
                'resource': snap['config']['resource'], 'units': snap['metrics']['units'],
                'summary': snap['metrics']['summary'], 'allocations': list(snap['metrics']['agents'].values()),
                'transfers': list(cells.values()), 'visible_trade_count': count,
                'gross_traded_quantity': energy(config, total) if active(config) else str(total),
                'scope': 'all_agents' if principal['role']=='observer' else 'authorized_participating_trades',
                'note': '累计转手量可能重复计入同一资源，不是新增供给；公共池保留且不自动出售。'}
