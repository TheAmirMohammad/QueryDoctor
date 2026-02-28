"""Sandbox verification: clone a sample dataset, apply the proposal there, compare EXPLAIN ANALYZE before/after.

The clone lives on a disposable Postgres server (a Docker container in docker-compose), never on the target.
"""

import re
import statistics
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

import psycopg
from psycopg import conninfo, sql
from psycopg.rows import dict_row

from . import plan as P
from .analyzer import Proposal
from .config import Settings
from .metrics import VERIFY_SECONDS
from .normalize import bind, literals
from .safety import check_readonly

CAVEAT = ("Measured on a sampled copy. Plans and timings change with data size, so treat this as a hint, "
          "not proof; re-check on production-like data before applying.")


@dataclass
class Verdict:
    status: str  # verified | rejected | unverifiable
    reasons: list[str] = field(default_factory=list)
    before_ms: float | None = None
    after_ms: float | None = None
    speedup: float | None = None
    before_plan: list[str] = field(default_factory=list)
    after_plan: list[str] = field(default_factory=list)
    before_cost: float | None = None
    after_cost: float | None = None
    new_index_bytes: dict[str, int] = field(default_factory=dict)
    sandbox_rows: dict[str, int] = field(default_factory=dict)
    caveat: str = CAVEAT

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _timed(conn: psycopg.Connection[Any], q: str, runs: int = 3) -> tuple[Any, float]:
    """Warm-up run, then median of `runs` EXPLAIN ANALYZE executions. Returns (last plan, median ms)."""
    plan = None
    times = []
    for i in range(runs + 1):
        plan = conn.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {q}").fetchone()["QUERY PLAN"]  # type: ignore[index]
        if i:
            times.append(P.exec_ms(plan))
    return plan, statistics.median(times)


def _digest(conn: psycopg.Connection[Any], q: str) -> str:
    row = conn.execute(f"SELECT md5(string_agg(t::text, ',' ORDER BY t::text)) AS d FROM ({q}) t").fetchone()
    return str(row["d"])  # type: ignore[index]


def verify(p: Proposal, normalized_query: str, example_sql: str | None, s: Settings) -> Verdict:
    if p.change_type == "advisory":
        return Verdict("unverifiable", ["advisory proposal: needs an application change"])
    if not example_sql:
        return Verdict("unverifiable", ["no example parameter values for this query (see --examples); "
                                        "cannot run EXPLAIN ANALYZE"])
    t0 = time.monotonic()
    try:
        return _verify(p, normalized_query, example_sql, s)
    finally:
        VERIFY_SECONDS.observe(time.monotonic() - t0)


def _verify(p: Proposal, normalized_query: str, example_sql: str, s: Settings) -> Verdict:
    base = check_readonly(example_sql, source="sandbox")
    after_sql = base
    if p.rewritten_sql:
        after_sql = check_readonly(bind(p.rewritten_sql, literals(example_sql)), source="sandbox")
    name = f"qd_{uuid.uuid4().hex[:10]}"
    admin = psycopg.connect(s.sandbox_admin_dsn, autocommit=True, row_factory=dict_row)
    try:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
            sql.Identifier(name), sql.Identifier(s.sandbox_template_db)))
        dsn = conninfo.make_conninfo(s.sandbox_admin_dsn, dbname=name)
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row,
                             options=f"-c statement_timeout={s.sandbox_timeout_ms}") as c:
            c.execute("ANALYZE")
            v = Verdict("rejected")
            for t in p.tables or []:
                row = c.execute("SELECT reltuples::bigint AS n FROM pg_class WHERE relname = %s", (t,)).fetchone()
                if row:
                    v.sandbox_rows[t] = row["n"]
            before, v.before_ms = _timed(c, base)
            v.before_plan, v.before_cost = P.node_types(before), P.total_cost(before)
            digest_before = _digest(c, base) if p.rewritten_sql else None
            for st in p.statements:
                c.execute(st)  # CREATE INDEX CONCURRENTLY, validated by safety.check_index_statement
            c.execute("ANALYZE")
            after, v.after_ms = _timed(c, after_sql)
            v.after_plan, v.after_cost = P.node_types(after), P.total_cost(after)
            for st in p.statements:
                if m := re.search(r"INDEX CONCURRENTLY IF NOT EXISTS (\w+)", st):
                    r = c.execute("SELECT pg_relation_size(%s::regclass) AS b", (m[1],)).fetchone()
                    v.new_index_bytes[m[1]] = r["b"]  # type: ignore[index]
            v.speedup = round(v.before_ms / v.after_ms, 2) if v.after_ms else None
            _decide(v, p, before, after, s)
            if digest_before is not None and v.status == "verified" and _digest(c, after_sql) != digest_before:
                v.status, v.reasons = "rejected", ["rewritten query returns different results"]
            return v
    finally:
        try:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        finally:
            admin.close()


def _decide(v: Verdict, p: Proposal, before: Any, after: Any, s: Settings) -> None:
    assert v.before_ms is not None and v.after_ms is not None and v.speedup is not None
    new_idx = {m[1] for st in p.statements if (m := re.search(r"INDEX CONCURRENTLY IF NOT EXISTS (\w+)", st))}
    if v.after_ms > v.before_ms * 1.05 or P.total_cost(after) > P.total_cost(before) * 1.05:
        v.status = "rejected"
        v.reasons.append(f"plan got worse: {v.before_ms:.3f} ms -> {v.after_ms:.3f} ms "
                         f"(cost {v.before_cost:.0f} -> {v.after_cost:.0f})")
    elif new_idx and not (new_idx & P.used_indexes(after)):
        v.status = "rejected"
        v.reasons.append("the planner ignored the proposed index (plan unchanged); "
                         f"{v.before_ms:.3f} ms -> {v.after_ms:.3f} ms")
    elif v.speedup < s.min_speedup:
        v.status = "rejected"
        v.reasons.append(f"speedup {v.speedup}x is below the {s.min_speedup}x threshold")
    else:
        v.status = "verified"
        v.reasons.append(f"{v.before_ms:.3f} ms -> {v.after_ms:.3f} ms ({v.speedup}x)")
