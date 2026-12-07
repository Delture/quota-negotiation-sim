"""Read-only v1 adapter for the v2 desktop's explicit historical-data entrance.

The source connection uses SQLite URI mode=ro plus query_only and a single read
transaction. No schema migration, recalculation, UPDATE or backup is applied to
the source. Legacy floating-point values remain their original JSON values.
"""
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from nego_v2.runtime_paths import RuntimePaths


TABLES = ('runs', 'actions', 'trades', 'period_snapshots')
COMPATIBILITY = {
    'protocol_version': 'legacy_v1', 'schema_version': 'legacy_four_tables',
    'financial_values': 'original_saved_v1_json_no_recalculation',
    'agent_cost_status': 'unknown', 'agent_cost_reason': 'legacy_aggregate_has_no_verified_attempt_or_agent_attribution',
    'missing_negotiation_links': 'unknown', 'recovery': 'historical_read_only_not_v2_resumable',
}


@contextmanager
def _read(path, paths):
    source = paths.checked(path)
    if not source.is_file():
        raise FileNotFoundError('找不到工作区内的旧数据库')
    # A read-only WAL open without an existing shared-memory file could cause
    # SQLite to create a sidecar. Require a stable copied/snapshotted source in
    # that unusual case; never silently ignore its committed WAL contents.
    wal, shm = Path(str(source) + '-wal'), Path(str(source) + '-shm')
    if wal.exists() and wal.stat().st_size and not shm.exists():
        raise ValueError('旧库存在WAL但缺少SHM；请先用对应版本创建一致性备份再读取，不忽略WAL')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as conn:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('PRAGMA temp_store=MEMORY')
        existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(TABLES) <= existing:
            raise ValueError('不是包含runs/actions/trades/period_snapshots的旧版本数据库')
        conn.execute('BEGIN')
        yield conn, source


def _run(conn, run_id):
    if type(run_id) is not int or run_id < 1:
        raise ValueError('旧运行编号须为正整数')
    run = conn.execute('SELECT id,created_at,metadata FROM runs WHERE id=?', (run_id,)).fetchone()
    if run is None:
        raise KeyError(run_id)
    result = {'run': {'id': run[0], 'created_at': run[1], 'metadata': json.loads(run[2])}}
    for table in ('actions', 'trades'):
        result[table] = [json.loads(row[0]) for row in conn.execute(
            f'SELECT data FROM {table} WHERE run_id=? ORDER BY period_idx,round_idx,seq', (run_id,))]
    result['period_snapshots'] = [json.loads(row[0]) for row in conn.execute(
        'SELECT data FROM period_snapshots WHERE run_id=? ORDER BY period_idx', (run_id,))]
    result['compatibility'] = dict(COMPATIBILITY)
    return result


def inspect(path, paths=None, run_id=None):
    paths = paths or RuntimePaths.create()
    with _read(path, paths) as (conn, source):
        if run_id is not None:
            result = _run(conn, run_id)
            result['source_path'] = str(source)
            return result
        runs = []
        total = conn.execute('SELECT COUNT(*) FROM runs').fetchone()[0]
        for rid, timestamp, metadata in conn.execute('SELECT id,created_at,metadata FROM runs ORDER BY id DESC LIMIT 200'):
            meta = json.loads(metadata)
            last = conn.execute('SELECT data FROM period_snapshots WHERE run_id=? ORDER BY period_idx DESC LIMIT 1', (rid,)).fetchone()
            snapshot = json.loads(last[0]) if last else None
            count = conn.execute('SELECT COUNT(*) FROM trades WHERE run_id=?', (rid,)).fetchone()[0]
            runs.append({'id': rid, 'run_id': rid, 'created_at': timestamp, 'metadata': meta,
                         'trade_count': count, 'last_snapshot': snapshot, 'compatibility': dict(COMPATIBILITY)})
        return {'runs': runs, 'path': str(source), 'total': total, 'limit': 200,
                'truncated': total > 200, 'access': 'sqlite_mode_ro_query_only',
                'compatibility': dict(COMPATIBILITY)}


def html(path, run_ids, paths=None):
    paths = paths or RuntimePaths.create()
    if type(run_ids) is int:
        run_ids = [run_ids]
    if not isinstance(run_ids, list) or not 1 <= len(run_ids) <= 50:
        raise ValueError('请选1—50条旧运行记录')
    if len(set(run_ids)) != len(run_ids):
        raise ValueError('旧运行编号不能重复')
    with _read(path, paths) as (conn, source):
        runs = [_run(conn, rid) for rid in run_ids]
    for run in runs:
        # Only show an upper bound if it was saved. Do not apply today's model
        # or template parameters to invent a bound for unversioned old data.
        run['welfare_bounds'] = {}
        for snapshot in run['period_snapshots']:
            saved = snapshot.get('metrics') or {}
            bound = next((saved[k] for k in ('optimal_welfare', 'w_star', 'upper_bound')
                          if isinstance(saved.get(k), (int, float)) and not isinstance(saved[k], bool)), None)
            run['welfare_bounds'][snapshot['period_idx']] = bound
    payload = {'runs': runs, 'base_fee': 2, 'max_rounds': 5, 'compatibility': dict(COMPATIBILITY),
               'source': {'path': str(source), 'access': 'sqlite_mode_ro_query_only'}}
    root = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent.parent
    template = (root / 'web/replay_template.html').read_text(encoding='utf-8')
    marker = '__REPLAY_DATA_JSON__'
    if template.count(marker) != 1:
        raise ValueError('旧回放模板占位符错误')
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    encoded = encoded.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')
    banner = ('<aside role="note" style="padding:14px 3%;background:#fff5d9;color:#6c511b;font:14px/1.6 sans-serif">'
              '<strong>旧版 legacy_v1 只读回放</strong>：原始浮点金额与历史结果原样保留；未保存的上界、议价链和逐 agent 调用费用为未知。'
              '原粒度模型用量仍在原始记录中，不平均分配为企业费用。此处不是 v2 可续跑场次。</aside>')
    return template.replace(marker, encoded).replace('<body>', '<body>' + banner, 1).encode('utf-8')
