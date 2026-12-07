"""运行园区用能配额谈判，保存逐轮日志并导出离线回放。"""

import argparse
import csv
import json
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter

from legacy import db
from legacy.baselines import RuleAgentPool, compute_period_metrics, get_round_orders, solve_full_info_optimum
from legacy.config import ENTERPRISES, SCENARIOS
from legacy.export_replay import export_replay_html
from legacy.market import MarketEnv
from legacy.pi_agents import MODELS, MockAgentPool, PiAgentPool


TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens")
SUMMARY_FIELDS = (
    "initial_welfare", "final_welfare", "delta_welfare", "gap_to_opt", "trade_count",
    "first_deal_round", "utilization", "jain_index", "delta_u_spread", "elapsed_sec",
    "model_calls", *TOKEN_FIELDS, "invalid_actions", "parse_errors", "timeouts", "executed_violations",
)


def period_names(scenario):
    return ("normal_100", "cut_85") if scenario == "two_period" else (scenario,)


def make_plan(args):
    agent_mode = "mock" if args.offline else "pi"
    if args.demo:
        return [
            ("two_period", "rule", False, 0), ("two_period", agent_mode, False, 0),
            ("normal_100", agent_mode, True, 0), ("tight_budget_100", "rule", False, 0),
            ("tight_budget_100", agent_mode, False, 0),
        ]
    if args.batch:
        return [(name, mode, hidden, i % len(ENTERPRISES))
                for name in SCENARIOS for i in range(args.runs_per_scenario)
                for mode, hidden in (("rule", False), (agent_mode, False), (agent_mode, True))]
    mode = agent_mode if args.mode == "pi" else args.mode
    return [(args.scenario, mode, args.hide_reason, args.run_index)]


def run_game(db_path, scenario, mode, hide_reason, run_index, backend, optima):
    names = period_names(scenario)
    env = MarketEnv(names[0])
    orders = get_round_orders(run_index)
    model = MODELS[backend] if mode == "pi" else None
    metadata = dict(scenario=scenario, mode=mode, method="llm" if mode == "pi" else mode,
                    backend=backend if mode == "pi" else None, model=model,
                    hide_reason=hide_reason, run_index=run_index)
    if mode == "pi":
        pool = PiAgentPool(backend=backend, hide_reason=hide_reason)
    elif mode == "mock":
        pool = MockAgentPool(hide_reason=hide_reason)
        metadata["model"] = "mock"
    else:
        pool = RuleAgentPool()

    rows = []
    with closing(pool):
        run_id = db.create_run(db_path, metadata)
        label = (model or mode) + (" 无理由" if hide_reason else "")
        print(f"#{run_id} {scenario} | {label} | 轮转 {run_index}", flush=True)
        for period, name in enumerate(names, start=1):
            start = perf_counter()
            if period > 1:
                settings = SCENARIOS[name]
                env.reset_period(period, settings["total_supply"], settings["initial_quota"])
                if mode != "rule":
                    pool.reset_period()
            initial = env.snapshot()
            trades, actions = [], []
            totals = Counter()
            for order in orders:
                views = {eid: env.get_agent_view(eid, hide_reason=hide_reason) for eid in order}
                decision = pool.decide_round(views)
                errors = {}
                if mode == "rule":
                    submitted = decision
                else:
                    submitted, stats = decision
                    totals.update({k: stats[k] for k in (*TOKEN_FIELDS, "calls", "timeouts", "parse_errors")})
                    errors = stats["errors"]
                if hide_reason:
                    for action in submitted.values():
                        action.pop("reason", None)
                log = env.step(submitted, order)
                for event in log["actions"]:
                    if event["agent_id"] in errors:
                        event["agent_error"] = errors[event["agent_id"]]
                db.save_round(db_path, run_id, log)
                actions.extend(log["actions"])
                trades.extend(log["trades"])

            totals["elapsed_sec"] = perf_counter() - start
            if (mode == "pi" and totals["total_tokens"] == 0
                    and totals["timeouts"] + totals["parse_errors"] == totals["calls"]):
                detail = next((a["agent_error"] for a in actions if a.get("agent_error")), "无模型回复")
                raise RuntimeError(f"#{run_id} 时段 {period} 的模型调用全部失败：{detail}")
            final = env.snapshot()
            final["scenario"] = name
            bound = optima[name]
            metrics = compute_period_metrics(initial, final, trades, actions, bound["optimal_welfare"], totals)
            metrics.update({k: totals[k] for k in (*TOKEN_FIELDS, "parse_errors")})
            metrics["model_calls"] = totals["calls"] if mode == "pi" else 0
            metrics["optimal_solve_sec"] = bound["elapsed_sec"]
            db.save_period_snapshot(db_path, run_id, final, metrics)
            rows.append({**metadata, "run_id": run_id, "period_idx": period, "scenario": name, **metrics})
            print(f"  时段 {period} {name} | W {initial['welfare']} → {final['welfare']} "
                  f"(上界 {bound['optimal_welfare']}) | 成交 {len(trades)} | "
                  f"{metrics['elapsed_sec']:.3f} s | {totals['total_tokens']} token | "
                  f"非法 {metrics['invalid_actions']} 超时 {metrics['timeouts']}", flush=True)
    return run_id, rows


def summarize(periods, optima):
    groups = defaultdict(list)
    for row in periods:
        if row["hide_reason"]:
            column = "ablation"
        else:
            column = "rule" if row["mode"] == "rule" else "llm"
        groups[row["scenario"], column].append(row)

    summary, comparison = [], []
    for name, bound in optima.items():
        # 上界只有一次集中求解，协议率、成交笔数和轮次留空。
        groups[name, "upper_bound"] = [{
            "mode": "upper_bound", "model": None, "initial_welfare": bound["initial_welfare"],
            "final_welfare": bound["optimal_welfare"], "gap_to_opt": 0,
            "delta_welfare": bound["optimal_welfare"] - bound["initial_welfare"],
            "elapsed_sec": bound["elapsed_sec"], "model_calls": 0, **dict.fromkeys(TOKEN_FIELDS, 0),
        }]
        cells = dict(scenario=name, rule=None, llm=None, upper_bound=None, ablation=None)
        for column in ("rule", "llm", "upper_bound", "ablation"):
            samples = groups[name, column]
            if not samples:
                continue
            first = samples[0]
            n = len(samples)
            group = dict(scenario=name, mode=first["mode"], model=first["model"],
                         hide_reason=first.get("hide_reason"), n=n, deal_rate=None)
            if column != "upper_bound":
                group["deal_rate"] = sum(s["has_deal"] for s in samples) / n
            for field in SUMMARY_FIELDS:
                values = [s[field] for s in samples if s.get(field) is not None]
                group[field + "_median"] = median(values) if values else None
                group[field + "_min"] = min(values, default=None)
                group[field + "_max"] = max(values, default=None)
            cells[column] = group["final_welfare_median"]
            if column == "llm":
                cells.update(agent_mode=first["mode"], runs_per_method=n)
            summary.append(group)
        comparison.append(cells)
    return summary, comparison


def print_summary(summary):
    print("\n情景 / 策略 / 场数 / 成交率 / 期末福利中位数 [范围] / 成交笔数中位数 / 秒 / 总 token")
    for row in summary:
        label = row["mode"] + (" 无理由" if row["hide_reason"] else "")
        rate = "—" if row["deal_rate"] is None else f"{row['deal_rate']:.0%}"
        trades = row["trade_count_median"]
        print(f"{row['scenario']} | {label} | {row['n']} | {rate} | {row['final_welfare_median']:g} "
              f"[{row['final_welfare_min']:g}, {row['final_welfare_max']:g}] | "
              f"{trades if trades is not None else '—'} | {row['elapsed_sec_median']:.3f} | "
              f"{row['total_tokens_median']:g}")


def write_batch(folder, periods, optima, summary, comparison):
    json_path, csv_path = folder / "batch_summary.json", folder / "batch_summary.csv"
    report = dict(periods=periods, optima=optima, summary=summary, comparison=comparison)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=summary[0].keys())
        writer.writeheader()
        writer.writerows(summary)
    print(f"批量结果 {json_path}、{csv_path}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument("--demo", action="store_true", help="五场演示，轮转编号固定为 0")
    suite.add_argument("--batch", action="store_true", help="三情景成对比较，并导出 JSON 和 CSV")
    parser.add_argument("--mode", choices=("rule", "mock", "pi"), default="rule", help="单场策略，默认 rule")
    parser.add_argument("--backend", choices=MODELS, default="magpie", help="pi 组的后端，默认 magpie")
    parser.add_argument("--scenario", choices=(*SCENARIOS, "two_period"), default="two_period",
                        help="单场情景，默认 two_period（100 → 85）")
    parser.add_argument("--hide-reason", action="store_true", help="单场隐藏企业理由")
    parser.add_argument("--run-index", type=int, choices=range(len(ENTERPRISES)), default=0, help="单场轮转编号")
    parser.add_argument("--offline", action="store_true", help="用 mock 运行原计划中的 pi 组")
    parser.add_argument("--runs-per-scenario", type=int, default=5, help="批量中每个情景每组的场数，默认 5")
    parser.add_argument("--db", type=Path, default=Path("output/negotiation.db"), help="SQLite 日志路径")
    parser.add_argument("--export-html", type=Path, default=Path("output/replay_demo.html"), help="离线回放路径")
    args = parser.parse_args(argv)
    if args.runs_per_scenario < 1:
        parser.error("--runs-per-scenario 必须为正整数")

    plan = make_plan(args)
    needed = {p for scenario, *_ in plan for p in period_names(scenario)}
    optima = {}
    for name in SCENARIOS:
        if name in needed:
            start = perf_counter()
            optima[name] = solve_full_info_optimum(name)
            optima[name]["elapsed_sec"] = perf_counter() - start

    run_ids, periods = [], []
    for scenario, mode, hidden, index in plan:
        run_id, rows = run_game(args.db, scenario, mode, hidden, index, args.backend, optima)
        run_ids.append(run_id)
        periods.extend(rows)
    comparison = None
    if args.demo or args.batch:
        summary, comparison = summarize(periods, optima)
        print_summary(summary)
    path = export_replay_html(args.db, run_ids, args.export_html, comparison)
    if args.batch:
        write_batch(path.parent, periods, optima, summary, comparison)
    print(f"数据库 {args.db} | 回放 {path}")


if __name__ == "__main__":
    main()
