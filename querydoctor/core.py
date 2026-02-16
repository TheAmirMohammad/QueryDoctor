"""Core library shared by the CLI and the FastAPI service."""

from pathlib import Path
from typing import Any

from . import collector, schema
from .analyzer import Proposal, Toolbox, analyze_query, detect_n_plus_one, validate
from .config import Settings
from .history import History
from .llm import LLM, make_llm
from .logging import log
from .metrics import PROPOSALS, SCANS
from .normalize import fingerprint
from .report import render
from .sandbox import verify


def load_examples(path: str | None) -> dict[str, str]:
    """One literal SQL statement per line; keyed by fingerprint so it matches pg_stat_statements text."""
    if not path or not Path(path).exists():
        return {}
    lines = (ln.strip().rstrip(";") for ln in Path(path).read_text().splitlines())
    return {fingerprint(ln): ln for ln in lines if ln and not ln.startswith("--")}


class QueryDoctor:
    def __init__(self, s: Settings, llm: LLM | None = None, history: History | None = None):
        self.s = s
        self.llm = llm or make_llm(s)
        self.history = history or History(s.history_path)

    def _ro(self) -> Any:
        return collector.connect_ro(self.s.target_dsn, self.s.statement_timeout_ms)

    def scan(self, sort: str = "total", top: int | None = None, examples_path: str | None = None) -> int:
        with self._ro() as conn:
            stats, activity = collector.fetch_statements(conn)
        ranked = collector.rank(stats, sort, top or self.s.top_n)
        sid = self.history.add_scan(sort, ranked, activity,
                                    load_examples(examples_path or self.s.examples_path))
        SCANS.inc()
        log("core", "scan complete", scan_id=sid, queries=len(ranked))
        return sid

    def _scan_and_query(self, ident: str, scan_id: int | None) -> tuple[int, dict[str, Any]]:
        sid = scan_id or self.history.latest_scan()
        if sid is None:
            raise LookupError("no scan yet; run `querydoctor scan` first")
        q = self.history.resolve(ident, sid)
        if q is None:
            raise LookupError(f"no unique query matches {ident!r} in scan {sid}")
        return sid, q

    def analyze(self, ident: str, scan_id: int | None = None) -> list[dict[str, Any]]:
        sid, q = self._scan_and_query(ident, scan_id)
        stat = collector.QueryStat(q["fingerprint"], q["query"], q["calls"], q["total_ms"], q["rows"], q["rank"])
        with self._ro() as conn:
            plan = collector.explain_plan(conn, stat.query)
            sch = schema.summarize(conn, stat.query, self.history.scan_activity(sid))
            props = analyze_query(self.llm, Toolbox(conn), stat, plan, sch, self.s.max_tool_steps)
        items: list[tuple[str, dict[str, Any]]] = []
        for p in props:
            checked, reason = validate(p)
            if reason:
                items.append(("rejected", {**p.model_dump(), "verdict_reason": reason}))
                PROPOSALS.labels("rejected").inc()
            else:
                items.append(("pending", self._with_tradeoff(checked, sch)))
        if (adv := detect_n_plus_one(stat, sch, self.s)):
            items.append(("advisory", adv.model_dump()))
            PROPOSALS.labels("advisory").inc()
        self.history.replace_proposals(sid, stat.fingerprint, items)
        return self.history.proposals(sid, stat.fingerprint)

    def _with_tradeoff(self, p: Proposal, sch: dict[str, Any]) -> dict[str, Any]:
        d = p.model_dump()
        for t in sch["tables"]:
            if t["table"] in p.tables and t["write_ratio"] >= self.s.write_heavy_ratio:
                d["risk"] += (f" TRADE-OFF: {t['table']} is write-heavy ({t['write_ratio']:.0%} of statements "
                              "are writes); the new index slows every insert/update/delete on it.")
        return d

    def verify(self, ident: str, scan_id: int | None = None) -> list[dict[str, Any]]:
        sid, q = self._scan_and_query(ident, scan_id)
        for row in self.history.proposals(sid, q["fingerprint"]):
            if row["status"] not in ("pending", "verified", "rejected") or "verdict_reason" in row["proposal"]:
                continue  # advisory, or refused at validation: nothing to run
            p = Proposal.model_validate({k: v for k, v in row["proposal"].items() if k in Proposal.model_fields})
            v = verify(p, q["query"], q["example_sql"], self.s)
            self.history.set_verdict(row["id"], "rejected" if v.status == "unverifiable" else v.status,
                                     v.to_dict())
            PROPOSALS.labels(v.status).inc()
        return self.history.proposals(sid, q["fingerprint"])

    def report(self, scan_id: int | None = None) -> str:
        sid = scan_id or self.history.latest_scan()
        if sid is None:
            raise LookupError("no scan yet")
        return render(sid, self.history.queries(sid), self.history.proposals(sid))
