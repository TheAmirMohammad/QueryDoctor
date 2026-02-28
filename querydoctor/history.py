"""History in SQLite (stdlib): scans, per-scan query stats and proposals, so recurring problems show up."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .collector import QueryStat

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, sort TEXT NOT NULL,
  activity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS queries (scan_id INTEGER NOT NULL, fingerprint TEXT NOT NULL, rank INTEGER NOT NULL,
  query TEXT NOT NULL, calls INTEGER NOT NULL, total_ms REAL NOT NULL, mean_ms REAL NOT NULL, rows INTEGER NOT NULL,
  example_sql TEXT, PRIMARY KEY (scan_id, fingerprint));
CREATE TABLE IF NOT EXISTS proposals (id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL, fingerprint TEXT NOT NULL,
  created TEXT NOT NULL, status TEXT NOT NULL, proposal TEXT NOT NULL, verdict TEXT);
"""


class History:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._mem = sqlite3.connect(":memory:", check_same_thread=False) if path == ":memory:" else None
        with self._c() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _c(self) -> Iterator[sqlite3.Connection]:
        c = self._mem or sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            if not self._mem:
                c.close()

    def add_scan(self, sort: str, stats: list[QueryStat], activity: dict[str, Any],
                 examples: dict[str, str]) -> int:
        with self._c() as c:
            sid = c.execute("INSERT INTO scans (ts, sort, activity) VALUES (?, ?, ?)",
                            (datetime.now(UTC).isoformat(timespec="seconds"), sort, json.dumps(activity))).lastrowid
            assert sid is not None
            c.executemany(
                "INSERT INTO queries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(sid, s.fingerprint, s.rank, s.query, s.calls, s.total_ms, s.mean_ms, s.rows,
                  examples.get(s.fingerprint)) for s in stats])
            return sid

    def latest_scan(self) -> int | None:
        with self._c() as c:
            r = c.execute("SELECT max(id) AS i FROM scans").fetchone()
            return r["i"]

    def scan_activity(self, scan_id: int) -> dict[str, dict[str, int]]:
        with self._c() as c:
            return json.loads(c.execute("SELECT activity FROM scans WHERE id = ?", (scan_id,)).fetchone()["activity"])

    def queries(self, scan_id: int) -> list[dict[str, Any]]:
        with self._c() as c:
            return [dict(r) for r in c.execute(
                "SELECT q.*, (SELECT count(*) FROM queries x WHERE x.fingerprint = q.fingerprint) AS seen_in_scans "
                "FROM queries q WHERE scan_id = ? ORDER BY rank", (scan_id,))]

    def resolve(self, ident: str, scan_id: int) -> dict[str, Any] | None:
        """ident: rank number or fingerprint prefix within the scan."""
        qs = self.queries(scan_id)
        if ident.isdigit() and len(ident) <= 3:
            return next((q for q in qs if q["rank"] == int(ident)), None)
        hits = [q for q in qs if q["fingerprint"].startswith(ident)]
        return hits[0] if len(hits) == 1 else None

    def replace_proposals(self, scan_id: int, fp: str, items: list[tuple[str, dict[str, Any]]]) -> None:
        with self._c() as c:
            c.execute("DELETE FROM proposals WHERE scan_id = ? AND fingerprint = ?", (scan_id, fp))
            c.executemany(
                "INSERT INTO proposals (scan_id, fingerprint, created, status, proposal) VALUES (?, ?, ?, ?, ?)",
                [(scan_id, fp, datetime.now(UTC).isoformat(timespec="seconds"), st, json.dumps(p))
                 for st, p in items])

    def proposals(self, scan_id: int, fp: str | None = None) -> list[dict[str, Any]]:
        with self._c() as c:
            rows = c.execute("SELECT * FROM proposals WHERE scan_id = ?" + (" AND fingerprint = ?" if fp else "")
                             + " ORDER BY id", (scan_id, fp) if fp else (scan_id,)).fetchall()
        return [{**dict(r), "proposal": json.loads(r["proposal"]),
                 "verdict": json.loads(r["verdict"]) if r["verdict"] else None} for r in rows]

    def set_verdict(self, proposal_id: int, status: str, verdict: dict[str, Any]) -> None:
        with self._c() as c:
            c.execute("UPDATE proposals SET status = ?, verdict = ? WHERE id = ?",
                      (status, json.dumps(verdict), proposal_id))
