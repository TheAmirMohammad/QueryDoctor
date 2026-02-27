"""Guardrails. Every statement the model can influence goes through here.

Layers (see docs/decisions/0001): read-only DB role -> READ ONLY transaction -> this allowlist.
This module is the last line and the only one a unit test can exercise without a database.
"""

import re

from .metrics import BLOCKED


class Blocked(Exception):
    pass


_STRIP = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", re.S)
_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|call|merge|vacuum|reindex"
    r"|cluster|refresh|lock|into|set|reset|execute|prepare|do)\b|\bfor\s+(update|share|no\s+key|key\s+share)\b"
)
_BAD_FUNCS = re.compile(
    r"\b(pg_sleep\w*|pg_terminate_backend|pg_cancel_backend|set_config|nextval|setval|lo_\w+|dblink\w*"
    r"|pg_read_\w+|pg_ls_\w+|pg_reload_conf|pg_rotate\w+|pg_stat_statements_reset|pg_advisory\w*"
    r"|pg_switch_wal|pg_create_\w+|pg_drop_\w+)\s*\("
)
_EXPLAIN = re.compile(r"explain\s*(?:\((?P<opts>[^)]*)\)|(?P<kw>(?:analy[sz]e|verbose)\s*)*)\s*(?P<inner>.+)", re.S | re.I)
_INDEX = re.compile(
    r"^create\s+(?P<uniq>unique\s+)?index\s+(?:concurrently\s+)?(?:if\s+not\s+exists\s+)?(?P<name>[a-z_]\w{0,62})"
    r"\s+on\s+(?P<table>[a-z_]\w*(?:\.[a-z_]\w*)?)\s*(?P<using>using\s+(?:btree|hash|gin|gist|brin)\s*)?"
    r"\((?P<cols>[^;]+)\)\s*(?P<include>include\s*\([^)]*\)\s*)?(?P<where>where\s+[^;]+)?$",
    re.I | re.S,
)


def _clean(sql: str) -> str:
    return _STRIP.sub(" ", sql).strip().rstrip(";").strip()


def check_readonly(sql: str, *, source: str = "tool") -> str:
    """Return the inner SELECT of a SELECT/EXPLAIN statement, or raise Blocked.

    EXPLAIN ANALYZE is refused (it executes the statement). Only the first, single statement is allowed.
    """
    try:
        return _check_readonly(sql)
    except Blocked:
        BLOCKED.labels(source).inc()
        raise


def _check_readonly(sql: str) -> str:
    c = _clean(sql)
    low = c.lower()
    if not low:
        raise Blocked("empty statement")
    if ";" in c:
        raise Blocked("multiple statements are not allowed")
    inner = sql.strip().rstrip(";").strip()
    if low.startswith("explain"):
        m = _EXPLAIN.match(inner)
        if not m:
            raise Blocked("malformed EXPLAIN")
        if re.search(r"analy[sz]e", (m["opts"] or "") + (m["kw"] or ""), re.I):
            raise Blocked("EXPLAIN ANALYZE executes the statement; not allowed on the target")
        inner = m["inner"].strip()
        low = _clean(inner).lower()
    if not low.startswith("select"):
        raise Blocked(f"only SELECT or EXPLAIN is allowed, got: {low.split(None, 1)[0]!r}")
    if _FORBIDDEN.search(low):
        raise Blocked(f"forbidden keyword: {_FORBIDDEN.search(low).group(0)!r}")  # type: ignore[union-attr]
    if _BAD_FUNCS.search(low):
        raise Blocked(f"forbidden function: {_BAD_FUNCS.search(low).group(1)!r}")  # type: ignore[union-attr]
    return inner


def check_index_statement(stmt: str) -> tuple[str, str, str]:
    """Validate a proposed index. Returns (CREATE ... CONCURRENTLY statement, rollback statement, table).

    The concurrent form is always emitted, whatever the model asked for (lock risk trap).
    """
    try:
        c = _clean(stmt)
        m = _INDEX.match(c)
        if not m:
            raise Blocked("only CREATE [UNIQUE] INDEX statements are accepted as proposals")
        body = (m["cols"] or "") + " " + (m["where"] or "")
        if _BAD_FUNCS.search(body.lower()) or re.search(r"\b(select|insert|update|delete)\b", body.lower()):
            raise Blocked("index expression contains a forbidden construct")
        name, table = m["name"], m["table"]
        out = (
            f"CREATE {'UNIQUE ' if m['uniq'] else ''}INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} "
            f"{(m['using'] or '').strip()} ({m['cols'].strip()})"
            f"{' ' + m['include'].strip() if m['include'] else ''}"
            f"{' ' + m['where'].strip() if m['where'] else ''}"
        )
        return re.sub(r"\s+", " ", out).replace("  ", " "), f"DROP INDEX CONCURRENTLY IF EXISTS {name}", table
    except Blocked:
        BLOCKED.labels("proposal").inc()
        raise
