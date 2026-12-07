"""Rebuild candidate evidence from the original private decision input only.

An old record without the capsule remains unavailable. It is never reconstructed
from the latest session state or a new policy implementation.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

from nego_v2 import projections
from nego_v2.storage_v2 import digest


SOURCE_NAMES = ('concession.py', 'policies.py', 'scenario.py', 'evaluation.py', 'electricity.py')


def source_identity():
    root = Path(sys.executable).parent / 'audit_source' if getattr(sys,'frozen',False) else Path(__file__).resolve().parent
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in SOURCE_NAMES if (root / name).is_file()}


# The loaded implementation's identity is frozen for the lifetime of this process.
LOADED_SOURCE = source_identity()


def capsule(view, memory, settings):
    result = {'version': 'decision_capsule_v1', 'view_hash': digest(view),
              'memory_before': deepcopy(memory), 'settings': deepcopy(settings),
              'source_files': deepcopy(LOADED_SOURCE)}
    result['input_hash'] = digest({'view': view, 'memory': memory, 'settings': settings})
    return result


def rebuild(event, principal):
    visible = projections.event(event, principal)
    if visible is None:
        raise PermissionError('decision_not_authorized')
    payload = visible.get('payload', {})
    audit = payload.get('candidate_audit') or {}
    base = {'event_seq': event['seq'], 'actor_id': event.get('actor_id'),
            'observed_state_version': payload.get('action', {}).get('observed_state_version'),
            'strategy_version': payload.get('strategy_version'),
            'public_reason': payload.get('action', {}).get('reason'),
            'audit': deepcopy(audit), 'status': 'unavailable', 'reason': 'missing_original_inputs'}
    frozen, view = payload.get('decision_capsule'), payload.get('actual_input')
    if not frozen or not view or not audit.get('candidate_hash'):
        return base
    if not LOADED_SOURCE or frozen.get('source_files') != LOADED_SOURCE or source_identity() != LOADED_SOURCE:
        return {**base, 'reason': 'source_version_mismatch'}
    memory, settings = frozen.get('memory_before'), frozen.get('settings')
    if frozen.get('view_hash') != digest(view) or frozen.get('input_hash') != digest(
            {'view': view, 'memory': memory, 'settings': settings}):
        return {**base, 'reason': 'input_hash_mismatch'}
    from nego_v2.concession import candidates
    bundle = candidates(view, memory, settings)
    if bundle['hash'] != audit['candidate_hash']:
        return {**base, 'reason': 'candidate_hash_mismatch', 'expected_hash': audit['candidate_hash'],
                'actual_hash': bundle['hash']}
    chosen = next((c for c in bundle['candidates'] if c['candidate_id'] == audit.get('candidate_id')), None)
    if chosen is None:
        return {**base,'reason':'selected_candidate_missing'}
    actual=payload.get('action') or {}
    expected=chosen['action']
    if any(actual.get(key)!=value for key,value in expected.items() if key!='reason'):
        return {**base,'reason':'selected_action_mismatch'}
    if audit.get('own_prediction')!=chosen.get('own_prediction') or audit.get('concession')!=chosen.get('concession'):
        return {**base,'reason':'selected_audit_mismatch'}
    return {**base, 'status': 'verified', 'reason': None, 'candidate_hash': bundle['hash'],
            'source_files': frozen['source_files'], 'settings': bundle['settings'],
            'coverage': bundle['coverage'], 'selected_candidate': chosen,
            'candidates': bundle['candidates'],
            'selection_rule': ('混合策略由模型从实际候选中选择，未使用规则替代。'
                               if payload.get('strategy_version') == 'hybrid_choice_v1' else
                               '按接受、还价、拒绝、报价、等待的固定优先级；同类保持伙伴轮转与数量生成顺序，不按收益排序。')}


def for_event(store, sid, seq, principal, cursor=None):
    projections.check_session(principal, sid)
    cursor = seq if cursor is None else cursor
    if seq > cursor:
        raise ValueError('evidence_after_cursor')
    target = store.event(sid, seq)
    if projections.event(target, principal) is None:
        raise PermissionError('event_not_authorized')
    action_ids = {target.get('action_id'), target.get('payload', {}).get('action', {}).get('action_id')}
    offer_id = target.get('offer_id') or target.get('payload', {}).get('offer_id')
    with store.lock:
        if offer_id:
            row = store.conn.execute("SELECT data FROM v2_events WHERE session_id=? AND offer_id=? AND type IN ('offer','counter') AND seq<=? ORDER BY seq DESC LIMIT 1", (sid, offer_id, cursor)).fetchone()
            if row:
                action_ids.add(json.loads(row[0]).get('action_id'))
        action_ids.discard(None)
        rows = store.conn.execute("SELECT data FROM v2_events WHERE session_id=? AND type='reply_received' AND seq<=? AND cycle<=? ORDER BY seq DESC", (sid, cursor, target['cycle']))
        found = []
        for row in rows:
            event = json.loads(row[0])
            if event['seq'] == seq or event['payload'].get('action', {}).get('action_id') in action_ids:
                if projections.event(event, principal) is not None:
                    found.append(rebuild(event, principal))
                if len(found) >= max(1, len(action_ids)):
                    break
    return {'session_id': sid, 'event_seq': seq, 'cursor_seq': cursor,
            'decisions': sorted(found, key=lambda item: item['event_seq']),
            'status': 'available' if found else 'unavailable',
            'scope': '仅当前权限及游标内的原始决策；预测不等于最新账本裁决或成交。'}
