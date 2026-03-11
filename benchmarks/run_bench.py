"""Measure QueryDoctor on the planted workload. Everything printed is measured by this script.

Needs the compose target+sandbox, seeded: `uv run python scripts/seed.py ...` (see README). Writes
benchmarks/RESULTS.md and benchmarks/results.json.
"""

import argparse
import json
import platform
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import psycopg

from querydoctor.config import Settings
from querydoctor.core import QueryDoctor
from querydoctor.history import History

EXPECT = {  # fragment of the normalized query -> (planted key, expected final status)
    "customer_id = $1": ("missing_index", "verified"),
    "lower(email)": ("function_on_column", "verified"),
    "date(created_at)": ("date_function", "verified"),
    "LIMIT $2": ("unnecessary_sort", "verified"),
    "audit_log WHERE actor_id": ("write_heavy_table", "verified"),
    "total_cents FROM orders WHERE status = $1": ("useless_index", "rejected"),
    "FROM order_items": ("n_plus_one", "advisory"),
    "FROM products": ("healthy_pk_lookup", "none"),
}


def final_status(rows: list[dict]) -> str:
    return rows[0]["status"] if rows else "none"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeats", type=int, default=3)
    a = ap.parse_args()
    s = Settings()
    tmp = Path(tempfile.mkdtemp())
    runs: list[dict[str, Any]] = []
    for r in range(a.repeats):
        qd = QueryDoctor(s.model_copy(update={"history_path": str(tmp / f"h{r}.db")}), history=History(str(tmp / f"h{r}.db")))
        t = time.perf_counter()
        sid = qd.scan()
        t_scan = time.perf_counter() - t
        ranked = qd.history.queries(sid)
        res = {}
        t_an, t_ver = [], []
        for frag, (key, want) in EXPECT.items():
            q = next(x for x in sorted(ranked, key=lambda x: len(x["query"])) if frag in x["query"])
            t = time.perf_counter()
            rows = qd.analyze(str(q["rank"]), sid)
            t_an.append(time.perf_counter() - t)
            if rows and rows[0]["status"] == "pending":
                t = time.perf_counter()
                rows = qd.verify(str(q["rank"]), sid)
                t_ver.append(time.perf_counter() - t)
            v = rows[0]["verdict"] if rows else None
            res[key] = {"expected": want, "got": final_status(rows), "before_ms": v and v["before_ms"],
                        "after_ms": v and v["after_ms"], "speedup": v and v["speedup"],
                        "index_kib": v and sum(v["new_index_bytes"].values()) // 1024}
        runs.append({"scan_s": t_scan, "analyze_s": t_an, "verify_s": t_ver, "results": res})
    with psycopg.connect(s.target_dsn.replace("querydoctor_ro:readonly", "postgres:postgres")) as c:
        sizes = {t: n for t, n in c.execute("SELECT relname, reltuples::bigint FROM pg_class WHERE relkind='r' AND relnamespace='public'::regnamespace")}
    last = runs[-1]["results"]
    correct = sum(v["expected"] == v["got"] for v in last.values())
    ver = [v for v in last.values() if v["got"] == "verified"]
    allv = [x for r in runs for x in r["verify_s"]]
    out = {
        "machine": f"{platform.machine()} {platform.system()} Python {platform.python_version()}, Postgres 17 in Docker",
        "target_rows": sizes, "repeats": a.repeats, "outcomes_correct": f"{correct}/{len(last)}",
        "verified_median_speedup": statistics.median(v["speedup"] for v in ver) if ver else None,
        "verify_latency_s": {"median": statistics.median(allv), "max": max(allv)},
        "scan_s_median": statistics.median(r["scan_s"] for r in runs),
        "analyze_s_median": statistics.median(x for r in runs for x in r["analyze_s"]),
        "per_query": last,
    }
    Path("benchmarks/results.json").write_text(json.dumps(out, indent=2, default=str) + "\n")
    lines = [
        "# Benchmark results", "", f"Measured by `benchmarks/run_bench.py` on {out['machine']}.",
        f"Target table sizes (planner estimates): {sizes}. Sandbox sample = 50% of the target. {a.repeats} repeats, stub model.", "",
        "| planted problem | expected | got | before ms | after ms | speedup | new index KiB |", "|---|---|---|--:|--:|--:|--:|",
    ]
    for k, v in last.items():
        f = lambda x: "-" if x is None else f"{x:.3f}"  # noqa: E731
        lines.append(f"| {k} | {v['expected']} | {v['got']} | {f(v['before_ms'])} | {f(v['after_ms'])} | {f(v['speedup'])} | {v['index_kib'] if v['index_kib'] is not None else '-'} |")
    lines += ["", f"- Outcomes matching the planted ground truth: **{out['outcomes_correct']}**",
              f"- Median speedup of verified fixes (sandbox sample): {out['verified_median_speedup']}x",
              f"- Verification latency (clone DB + apply + 2x EXPLAIN ANALYZE x3): median {out['verify_latency_s']['median']:.2f} s, max {out['verify_latency_s']['max']:.2f} s",
              f"- Scan: {out['scan_s_median']:.3f} s median; analyze (stub model, tool calls included): {out['analyze_s_median']:.3f} s median", "",
              "Caveats: the model here is the deterministic stub, so these numbers show the pipeline (guardrails, sandbox, verifier), "
              "not LLM quality. Timings are on a sampled copy; speedups on production-sized data will differ."]
    Path("benchmarks/RESULTS.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
