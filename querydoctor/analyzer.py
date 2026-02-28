"""Analyze: tool-calling loop around the model. The model sees schema + plan, never data, and can only act
through the Toolbox, which is read-only and plan-only."""

import json
import re
from typing import Any, Literal

import psycopg
from pydantic import BaseModel, Field, ValidationError

from .collector import QueryStat, explain_plan
from .config import Settings
from .llm import LLM
from .logging import log
from .normalize import tables_in
from .plan import outline
from .safety import Blocked, check_index_statement, check_readonly

SYSTEM = (
    "You are a PostgreSQL performance advisor. You receive one normalized query, its generic plan outline and the "
    "schema (definitions, indexes, estimates; no data). Use the tools if you need more plan or index information. "
    "Reply with JSON only: {\"proposals\": [{\"problem\": str, \"change_type\": \"create_index\"|\"rewrite\"|\"both\", "
    "\"statements\": [CREATE INDEX statements], \"rewritten_sql\": str|null (same $n placeholders), "
    "\"expected_effect\": str, \"risk\": str}]}. Return {\"proposals\": []} if the query is fine. "
    "You cannot change the database; every proposal is tested in a sandbox before anyone sees it."
)

TOOLS = [
    {"type": "function", "function": {
        "name": "run_readonly_sql", "description": "Plan-only view of a SELECT or EXPLAIN statement. "
        "Returns the plan outline, never rows. Anything else is refused.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}},
    {"type": "function", "function": {
        "name": "list_indexes", "description": "Indexes on a table (definition, scans, size).",
        "parameters": {"type": "object", "properties": {"table": {"type": "string"}}, "required": ["table"]}}},
]


class Proposal(BaseModel):
    problem: str
    change_type: Literal["create_index", "rewrite", "both", "advisory"] = "create_index"
    statements: list[str] = Field(default_factory=list)
    rewritten_sql: str | None = None
    expected_effect: str = ""
    risk: str = ""
    rollback: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)


class Toolbox:
    def __init__(self, conn: psycopg.Connection[dict[str, Any]] | None):
        self.conn = conn

    def call(self, name: str, args: dict[str, Any]) -> Any:
        try:
            if name == "run_readonly_sql":
                sql = check_readonly(str(args.get("sql", "")), source="tool")
                assert self.conn is not None
                return {"plan": outline(explain_plan(self.conn, sql))}
            if name == "list_indexes":
                assert self.conn is not None
                rows = self.conn.execute(
                    "SELECT indexname AS name, indexdef AS definition FROM pg_indexes "
                    "WHERE schemaname = 'public' AND tablename = %s", (str(args.get("table", "")),)).fetchall()
                return {"indexes": rows}
            raise Blocked(f"unknown tool {name!r}")
        except Blocked as e:
            return {"error": f"blocked: {e}"}
        except psycopg.Error as e:
            return {"error": f"database error: {e.__class__.__name__}"}


def _json_from(content: str) -> Any:
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
    return json.loads(s)


def parse_proposals(content: str | None) -> list[Proposal]:
    if not content:
        return []
    try:
        raw = _json_from(content)["proposals"]
        return [Proposal.model_validate(p) for p in raw]
    except (ValueError, KeyError, TypeError, ValidationError) as e:
        log("analyzer", "unparseable model response", error=str(e)[:200])
        return []


def validate(p: Proposal) -> tuple[Proposal, str | None]:
    """Force the safe form of every statement. Returns (proposal, rejection reason or None)."""
    try:
        stmts, rollback, tables = [], [], []
        for s in p.statements:
            a, b, t = check_index_statement(s)
            stmts.append(a)
            rollback.append(b)
            tables.append(t)
        if p.rewritten_sql:
            check_readonly(p.rewritten_sql, source="proposal")
        if not stmts and not p.rewritten_sql:
            return p, "proposal contains no executable change"
    except Blocked as e:
        return p, f"unsafe proposal refused: {e}"
    return p.model_copy(update={"statements": stmts, "rollback": rollback, "tables": tables}), None


def analyze_query(llm: LLM, toolbox: Toolbox, q: QueryStat, plan: Any, schema: dict[str, Any],
                  max_steps: int = 6) -> list[Proposal]:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps({"query": q.query, "plan": outline(plan), "schema": schema},
                                               default=str)},
    ]
    for _ in range(max_steps):
        resp = llm.chat(messages, TOOLS)
        if not resp.tool_calls:
            return parse_proposals(resp.content)
        messages.append({"role": "assistant", "content": resp.content, "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.args)}}
            for c in resp.tool_calls]})
        for c in resp.tool_calls:
            messages.append({"role": "tool", "tool_call_id": c.id,
                             "content": json.dumps(toolbox.call(c.name, c.args), default=str)})
    log("analyzer", "tool step budget exhausted", fingerprint=q.fingerprint)
    return []


def detect_n_plus_one(q: QueryStat, schema: dict[str, Any], s: Settings) -> Proposal | None:
    """Many calls of one cheap lookup by a non-unique column is the N+1 signature. Not verifiable in a sandbox."""
    if q.calls < s.n_plus_one_min_calls or q.mean_ms > 5:
        return None
    m = re.search(r"\bwhere\s+(?:\w+\.)?([a-z_]\w*)\s*=\s*\$1\s*$", q.query.lower())
    tabs = tables_in(q.query)
    if not m or len(tabs) != 1:
        return None
    for t in schema["tables"]:
        if t["table"] == tabs[0]:
            for ix in t["indexes"]:
                if (ix["unique"] or ix["pk"]) and re.search(rf"\(\s*{m[1]}\s*\)", ix["definition"]):
                    return None
    return Proposal(
        problem=f"{q.calls} calls of a single-row-set lookup by {m[1]}: looks like an N+1 pattern from the app.",
        change_type="advisory", tables=tabs,
        expected_effect=f"One batched query (WHERE {m[1]} = ANY($1)) instead of {q.calls} round trips.",
        risk="Needs an application change. Not verifiable in the sandbox, so it is reported as advisory only.")
