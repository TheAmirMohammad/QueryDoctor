"""Schema summarizer. Output is what the model sees: definitions, index lists and estimates, never row data.

n_distinct comes from pg_stats and is a count, not a value. most_common_vals / histogram_bounds are never read.
"""

from typing import Any

import psycopg

from .normalize import tables_in

Conn = psycopg.Connection[dict[str, Any]]


def summarize(conn: Conn, query: str, activity: dict[str, dict[str, int]] | None = None) -> dict[str, Any]:
    activity = activity or {}
    out: list[dict[str, Any]] = []
    for t in tables_in(query):
        cls = conn.execute(
            "SELECT c.oid, c.reltuples::bigint AS rows, pg_relation_size(c.oid) AS bytes FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relname = %s "
            "AND c.relkind IN ('r','p')", (t,)).fetchone()
        if not cls:
            continue
        cols = conn.execute(
            "SELECT a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type, NOT a.attnotnull AS nullable "
            "FROM pg_attribute a WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum",
            (cls["oid"],)).fetchall()
        idx = conn.execute(
            "SELECT i.indexname AS name, i.indexdef AS definition, COALESCE(s.idx_scan, 0) AS scans, "
            "pg_relation_size(quote_ident(i.indexname)::regclass) AS bytes, x.indisunique AS \"unique\", "
            "x.indisprimary AS pk FROM pg_indexes i JOIN pg_class ic ON ic.relname = i.indexname "
            "JOIN pg_index x ON x.indexrelid = ic.oid LEFT JOIN pg_stat_user_indexes s ON s.indexrelid = ic.oid "
            "WHERE i.schemaname = 'public' AND i.tablename = %s ORDER BY i.indexname", (t,)).fetchall()
        nd = conn.execute("SELECT attname, n_distinct FROM pg_stats WHERE schemaname = 'public' AND tablename = %s",
                          (t,)).fetchall()
        st = conn.execute("SELECT n_live_tup, n_dead_tup FROM pg_stat_user_tables WHERE relid = %s",
                          (cls["oid"],)).fetchone() or {"n_live_tup": 0, "n_dead_tup": 0}
        a = activity.get(t, {"reads": 0, "writes": 0})
        total = a["reads"] + a["writes"]
        out.append({
            "table": t, "row_estimate": max(cls["rows"], 0), "size_bytes": cls["bytes"], "columns": cols,
            "indexes": idx, "n_distinct": {r["attname"]: r["n_distinct"] for r in nd},
            "write_ratio": round(a["writes"] / total, 3) if total else 0.0,
            "dead_tuple_ratio": round(st["n_dead_tup"] / max(st["n_live_tup"] + st["n_dead_tup"], 1), 3),
        })
    return {"tables": out}
