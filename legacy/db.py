"""每次运行保存元信息、逐轮裁决、成交明细和时段快照。"""

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


@contextmanager
def _connect(db_path):
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn


def init_db(db_path):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with _connect(db_path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                metadata TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS actions (
                run_id INTEGER NOT NULL REFERENCES runs(id),
                period_idx INTEGER NOT NULL, round_idx INTEGER NOT NULL, seq INTEGER NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY (run_id, period_idx, round_idx, seq)
            );
            CREATE TABLE IF NOT EXISTS trades (
                run_id INTEGER NOT NULL REFERENCES runs(id),
                period_idx INTEGER NOT NULL, round_idx INTEGER NOT NULL, seq INTEGER NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY (run_id, period_idx, round_idx, seq)
            );
            CREATE TABLE IF NOT EXISTS period_snapshots (
                run_id INTEGER NOT NULL REFERENCES runs(id),
                period_idx INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY (run_id, period_idx)
            );
        """)


def create_run(db_path, metadata):
    """自动建表，返回本次运行的整数 run_id。metadata 可放场景、策略、模型等。"""
    init_db(db_path)
    with _connect(db_path) as conn:
        cursor = conn.execute("INSERT INTO runs(metadata) VALUES (?)",
                              (json.dumps(metadata, ensure_ascii=False),))
        return cursor.lastrowid


def save_round(db_path, run_id, round_log):
    """一起保存 step 返回的动作和成交；再次写入同一轮时整体替换。"""
    key = (run_id, round_log["period_idx"], round_log["round_idx"])
    with _connect(db_path) as conn:
        for table in ("actions", "trades"):
            conn.execute(f"DELETE FROM {table} WHERE run_id=? AND period_idx=? AND round_idx=?", key)
            rows = [(*key, seq, json.dumps(row, ensure_ascii=False))
                    for seq, row in enumerate(round_log[table])]
            conn.executemany(
                f"INSERT INTO {table}(run_id, period_idx, round_idx, seq, data) VALUES (?, ?, ?, ?, ?)",
                rows,
            )


def save_period_snapshot(db_path, run_id, snapshot, metrics=None):
    """snapshot 取自 env.snapshot()。metrics 可保存本时段的统计指标。"""
    data = {**snapshot, "metrics": {} if metrics is None else metrics}
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO period_snapshots(run_id, period_idx, data) VALUES (?, ?, ?)",
            (run_id, snapshot["period_idx"], json.dumps(data, ensure_ascii=False)),
        )


def load_run_for_replay(db_path, run_id):
    """返回 run、actions、trades、period_snapshots；各列表已按时段和发生顺序排列。"""
    if not Path(db_path).is_file():
        raise FileNotFoundError(db_path)
    with _connect(db_path) as conn:
        conn.execute("BEGIN")
        run = conn.execute("SELECT id, created_at, metadata FROM runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise KeyError(f"找不到运行 {run_id}")
        result = {"run": {"id": run[0], "created_at": run[1], "metadata": json.loads(run[2])}}
        for table in ("actions", "trades"):
            rows = conn.execute(
                f"SELECT data FROM {table} WHERE run_id=? ORDER BY period_idx, round_idx, seq", (run_id,)
            )
            result[table] = [json.loads(row[0]) for row in rows]
        rows = conn.execute("SELECT data FROM period_snapshots WHERE run_id=? ORDER BY period_idx", (run_id,))
        result["period_snapshots"] = [json.loads(row[0]) for row in rows]
        return result
