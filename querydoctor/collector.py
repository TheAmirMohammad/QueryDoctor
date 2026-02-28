"""Read-only collection from the target. All connections use the read-only role + READ ONLY transactions."""

import re
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .normalize import fingerprint, tables_in
from .safety import check_readonly

_SYSTEM = re.compile(r"\bpg_\w+|information_schema|\bpg_stat_statements\b")
_WRITE = re.compile(r"^\s*(?:insert\s+into|update|delete\s+from)\s+(?:only\s+)?([a-z_][\w.]*)", re.I)


@dataclass
class QueryStat:
    fingerprint: str
    query: str  # a representative pg_stat_statements text ($n placeholders)
    calls: int = 0
    total_ms: float = 0.0
    rows: int = 0
    rank: int = 0
    flags: list[str] = field(default_factory=list)

    @property
    def mean_ms(self) -> float:
        return self.total_ms / self.calls if self.calls else 0.0


def connect_ro(dsn: str, timeout_ms: int) -> psycopg.Connection[dict[str, Any]]:
    return psycopg.connect(
        dsn, autocommit=True, row_factory=dict_row,
        options=f"-c statement_timeout={timeout_ms} -c default_transaction_read_only=on "
                "-c application_name=querydoctor",
    )


def fetch_statements(conn: psycopg.Connection[dict[str, Any]]) -> tuple[list[QueryStat], dict[str, dict[str, int]]]:
    """Return (merged SELECT stats, per-table {reads, writes} call counts from pg_stat_statements)."""
    rows = conn.execute(
        "SELECT query, calls, total_exec_time, rows FROM pg_stat_statements "
        "WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())"
    ).fetchall()
    merged: dict[str, QueryStat] = {}
    activity: dict[str, dict[str, int]] = {}
    for r in rows:
        q = r["query"]
        if _SYSTEM.search(q):
            continue
        if (m := _WRITE.match(q)):
            t = m[1].removeprefix("public.").lower()
            activity.setdefault(t, {"reads": 0, "writes": 0})["writes"] += r["calls"]
            continue
        if not q.lstrip().lower().startswith("select"):
            continue
        for t in tables_in(q):
            activity.setdefault(t, {"reads": 0, "writes": 0})["reads"] += r["calls"]
        fp = fingerprint(q)
        s = merged.setdefault(fp, QueryStat(fp, q.strip()))
        s.calls += r["calls"]
        s.total_ms += r["total_exec_time"]
        s.rows += r["rows"]
    return list(merged.values()), activity


def rank(stats: list[QueryStat], sort: str = "total", top: int = 10) -> list[QueryStat]:
    key = {"total": lambda s: s.total_ms, "mean": lambda s: s.mean_ms, "calls": lambda s: s.calls}[sort]
    out = sorted(stats, key=key, reverse=True)[:top]
    for i, s in enumerate(out, 1):
        s.rank = i
    return out


def explain_plan(conn: psycopg.Connection[dict[str, Any]], select_sql: str) -> Any:
    """Plan only, never ANALYZE. Parameterized text uses GENERIC_PLAN so no constants are needed."""
    check_readonly(select_sql, source="collector")
    opts = "GENERIC_PLAN, FORMAT JSON" if re.search(r"\$\d+", select_sql) else "FORMAT JSON"
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        row = conn.execute(f"EXPLAIN ({opts}) {select_sql}").fetchone()
    assert row is not None
    return row["QUERY PLAN"]
