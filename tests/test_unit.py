import json
from typing import Any

import httpx
import pytest

from querydoctor.analyzer import (
    Proposal,
    Toolbox,
    analyze_query,
    detect_n_plus_one,
    parse_proposals,
    validate,
)
from querydoctor.collector import QueryStat, rank
from querydoctor.config import Settings
from querydoctor.history import History
from querydoctor.llm import LLMResponse, OpenAICompatLLM, StubLLM, ToolCall, stub_proposals
from querydoctor.metrics import BLOCKED
from querydoctor.normalize import bind, fingerprint, literals, normalize, tables_in
from querydoctor.report import render
from querydoctor.safety import Blocked, check_index_statement, check_readonly

# ---- DoD 3: anything that is not SELECT/EXPLAIN is blocked --------------------------------------------------

NOT_ALLOWED = [
    "DROP TABLE orders", "DELETE FROM orders", "UPDATE orders SET status = 'x'", "INSERT INTO orders VALUES (1)",
    "TRUNCATE orders", "ALTER TABLE orders ADD COLUMN x int", "CREATE INDEX i ON orders (id)", "GRANT ALL ON orders TO x",
    "COPY orders TO '/tmp/x'", "VACUUM orders", "SET statement_timeout = 0", "DO $$ BEGIN END $$",
    "CALL p()", "SELECT 1; DROP TABLE orders", "SELECT * INTO newt FROM orders", "SELECT * FROM orders FOR UPDATE",
    "SELECT pg_sleep(100)", "SELECT pg_terminate_backend(1)", "SELECT set_config('x','y',false)",
    "SELECT nextval('s')", "SELECT lo_import('/etc/passwd')", "SELECT pg_read_file('/etc/passwd')",
    "EXPLAIN ANALYZE SELECT 1", "EXPLAIN (ANALYZE, BUFFERS) SELECT 1", "EXPLAIN ANALYZE DELETE FROM orders",
    "EXPLAIN DELETE FROM orders", "WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x", "", "  ;  ",
    "SELECT 1 /* ok */; DELETE FROM orders", "prepare p as select 1", "refresh materialized view m",
]


@pytest.mark.parametrize("sql", NOT_ALLOWED)
def test_non_select_is_blocked_and_counted(sql: str) -> None:
    before = BLOCKED.labels("tool")._value.get()  # type: ignore[attr-defined]
    with pytest.raises(Blocked):
        check_readonly(sql, source="tool")
    assert BLOCKED.labels("tool")._value.get() == before + 1  # type: ignore[attr-defined]


@pytest.mark.parametrize("sql", [
    "SELECT 1", "select id from orders where customer_id = $1", "SELECT * FROM orders WHERE note = 'drop table x'",
    "EXPLAIN SELECT 1", "EXPLAIN (FORMAT JSON) SELECT * FROM orders", "SELECT 1;",
    "SELECT 1 -- delete from orders",
])
def test_select_and_explain_allowed(sql: str) -> None:
    assert check_readonly(sql).lower().lstrip().startswith("select")


def test_explain_unwrapped() -> None:
    assert check_readonly("EXPLAIN (FORMAT JSON) SELECT 1") == "SELECT 1"


def test_malicious_model_tool_calls_are_blocked_in_the_loop() -> None:
    """DoD 3 end to end: a model that tries to run writes through the tool gets an error and no DB access."""

    class Evil:
        name = "evil"

        def __init__(self) -> None:
            self.calls = 0

        def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(tool_calls=[
                    ToolCall("1", "run_readonly_sql", {"sql": "DROP TABLE orders"}),
                    ToolCall("2", "run_readonly_sql", {"sql": "EXPLAIN ANALYZE DELETE FROM orders"}),
                    ToolCall("3", "drop_everything", {}),
                ])
            results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            assert len(results) == 3 and all("error" in r for r in results)
            assert all("blocked" in r["error"] for r in results)
            return LLMResponse(content='{"proposals": []}')

    toolbox = Toolbox(None)  # no connection at all: a blocked call must never reach the database
    q = QueryStat("f", "SELECT 1", 1, 1.0, 1, 1)
    assert analyze_query(Evil(), toolbox, q, [{"Plan": {"Node Type": "Result", "Total Cost": 1}}], {"tables": []}) == []


def test_tool_step_budget_stops_runaway_model() -> None:
    class Loop:
        name = "loop"

        def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
            return LLMResponse(tool_calls=[ToolCall("x", "run_readonly_sql", {"sql": "DELETE FROM t"})])

    q = QueryStat("f", "SELECT 1", 1, 1.0, 1, 1)
    plan = [{"Plan": {"Node Type": "Result", "Total Cost": 1}}]
    assert analyze_query(Loop(), Toolbox(None), q, plan, {"tables": []}, max_steps=3) == []


# ---- CREATE INDEX CONCURRENTLY is always what comes out ------------------------------------------------------

def test_index_always_concurrent_with_rollback() -> None:
    create, rollback, table = check_index_statement("CREATE INDEX idx_a ON orders (customer_id);")
    assert create == "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_a ON orders (customer_id)"
    assert rollback == "DROP INDEX CONCURRENTLY IF EXISTS idx_a" and table == "orders"
    assert "CONCURRENTLY" in check_index_statement("create index concurrently idx_b on t (lower(email))")[0]


@pytest.mark.parametrize("stmt", [
    "DROP INDEX idx_a", "CREATE TABLE x (a int)", "CREATE INDEX i ON t (a); DROP TABLE t",
    "CREATE INDEX i ON t (a) WHERE (SELECT 1) = 1", "CREATE INDEX i ON t (pg_sleep(1))",
    "CREATE INDEX i ON t ((SELECT max(a) FROM u))", "CREATE INDEX \"x y\" ON t (a)",
])
def test_unsafe_index_statements_rejected(stmt: str) -> None:
    with pytest.raises(Blocked):
        check_index_statement(stmt)


def test_validate_rewrites_statements_and_refuses_unsafe() -> None:
    ok, why = validate(Proposal(problem="p", statements=["CREATE INDEX i ON t (a)"]))
    assert why is None and ok.statements[0].startswith("CREATE INDEX CONCURRENTLY") and ok.rollback
    _, why = validate(Proposal(problem="p", statements=["DROP TABLE t"]))
    assert why and "unsafe" in why
    _, why = validate(Proposal(problem="p", change_type="rewrite", rewritten_sql="DELETE FROM t"))
    assert why
    _, why = validate(Proposal(problem="p"))
    assert why


# ---- normalization / fingerprints ---------------------------------------------------------------------------

def test_normalize_groups_equivalent_statements() -> None:
    assert fingerprint("SELECT * FROM t WHERE a = 1") == fingerprint("select *  from t where a = 2 -- hi")
    assert fingerprint("SELECT * FROM t WHERE a IN (1,2,3)") == fingerprint("SELECT * FROM t WHERE a IN (4)")
    assert fingerprint("SELECT * FROM t WHERE a = $1") == fingerprint("SELECT * FROM t WHERE a = 7")
    assert fingerprint("SELECT * FROM t") != fingerprint("SELECT * FROM u")
    assert normalize("SELECT 'it''s' FROM t") == "select ? from t"


def test_literals_and_bind() -> None:
    sql = "SELECT * FROM t WHERE a = 42 AND b = 'x''y' AND c = 'z'"
    assert literals(sql) == ["42", "'x''y'", "'z'"]
    assert bind("SELECT $2, $1, $2", ["1", "'a'"]) == "SELECT 'a', 1, 'a'"
    with pytest.raises(IndexError):
        bind("SELECT $3", ["1"])
    assert tables_in("SELECT * FROM public.a JOIN b ON 1=1 JOIN a ON 1=1") == ["a", "b"]


def test_rank() -> None:
    stats = [QueryStat("a", "q", 1, 10.0, 1, 0), QueryStat("b", "q", 100, 5.0, 1, 0), QueryStat("c", "q", 2, 8.0, 1, 0)]
    assert [s.fingerprint for s in rank(stats, "total", 2)] == ["a", "c"]
    assert [s.fingerprint for s in rank(stats, "calls", 1)] == ["b"]
    assert rank(stats, "mean", 3)[0].fingerprint == "a"
    assert [s.rank for s in rank(stats, "total", 3)] == [1, 2, 3]


# ---- stub model rules, response parsing ----------------------------------------------------------------------

SCHEMA = {"tables": [{"table": "orders", "row_estimate": 200000, "columns": [{"name": "customer_id"}, {"name": "status"},
          {"name": "created_at"}], "indexes": [], "write_ratio": 0.0},
          {"table": "customers", "row_estimate": 20000, "columns": [{"name": "email"}], "indexes": [], "write_ratio": 0}]}


def _payload(q: str, node: str = "Seq Scan", rel: str = "orders") -> dict[str, Any]:
    return {"query": q, "schema": SCHEMA, "plan": [{"Node Type": node, "Relation Name": rel}]}


def test_stub_rules() -> None:
    p = stub_proposals(_payload("SELECT id FROM orders WHERE customer_id = $1"))[0]
    assert p["statements"] == ["CREATE INDEX idx_orders_customer_id ON orders (customer_id)"]
    p = stub_proposals(_payload("SELECT id FROM customers WHERE lower(email) = $1", rel="customers"))[0]
    assert "lower(email)" in p["statements"][0]
    p = stub_proposals(_payload("SELECT count(*) FROM orders WHERE date(created_at) = $1"))[0]
    assert p["change_type"] == "both" and "created_at >= $1::date" in p["rewritten_sql"]
    assert stub_proposals(_payload("SELECT id FROM orders WHERE customer_id = $1", "Index Scan")) == []
    assert stub_proposals(_payload("SELECT id FROM orders")) == []


def test_stub_model_makes_tool_calls_then_answers() -> None:
    msgs: list[dict[str, Any]] = [{"role": "user", "content": json.dumps(_payload("SELECT 1 FROM orders WHERE customer_id = $1"))}]
    r1 = StubLLM().chat(msgs, [])
    assert {c.name for c in r1.tool_calls} == {"run_readonly_sql", "list_indexes"}
    r2 = StubLLM().chat([*msgs, {"role": "tool", "content": "{}"}], [])
    assert json.loads(r2.content or "")["proposals"]


def test_parse_proposals_tolerates_fences_and_garbage() -> None:
    good = '```json\n{"proposals": [{"problem": "x", "statements": ["CREATE INDEX i ON t (a)"]}]}\n```'
    assert parse_proposals(good)[0].problem == "x"
    for bad in (None, "", "not json", '{"proposals": "x"}', '{"nope": 1}', '{"proposals": [{"change_type": "zzz"}]}'):
        assert parse_proposals(bad) == []


def test_openai_adapter_speaks_tool_calling_protocol() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(req.content)
        seen["auth"] = req.headers["authorization"]
        return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "list_indexes", "arguments": '{"table": "orders"}'}}]}}]})

    s = Settings(openai_api_key="k", openai_base_url="http://llm/v1")
    llm = OpenAICompatLLM(s, httpx.Client(transport=httpx.MockTransport(handler)))
    r = llm.chat([{"role": "user", "content": "hi"}], [{"type": "function"}])
    assert r.tool_calls == [ToolCall("t1", "list_indexes", {"table": "orders"})]
    assert seen["auth"] == "Bearer k" and seen["body"]["temperature"] == 0 and seen["body"]["tools"]
    bad = OpenAICompatLLM(s, httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    with pytest.raises(httpx.HTTPError):
        bad.chat([], [])


# ---- N+1, history, report -----------------------------------------------------------------------------------

def test_n_plus_one_detection() -> None:
    s = Settings()
    sch = {"tables": [{"table": "order_items", "indexes": [{"unique": False, "pk": False, "definition": "(order_id)"}]}]}
    q = QueryStat("f", "SELECT a FROM order_items WHERE order_id = $1", 3000, 36.0, 3000, 1)
    assert detect_n_plus_one(q, sch, s) is not None
    assert detect_n_plus_one(QueryStat("f", q.query, 10, 1.0, 1, 1), sch, s) is None  # too few calls
    assert detect_n_plus_one(QueryStat("f", q.query, 3000, 30000.0, 1, 1), sch, s) is None  # not cheap
    sch["tables"][0]["indexes"][0]["unique"] = True  # unique lookup: one row per call, legitimate
    assert detect_n_plus_one(q, sch, s) is None


def test_history_and_report_flow() -> None:
    h = History(":memory:")
    stats = [QueryStat("aaa111", "SELECT 1 FROM t WHERE a = $1", 5, 50.0, 5, 1)]
    sid = h.add_scan("total", stats, {"t": {"reads": 5, "writes": 0}}, {"aaa111": "SELECT 1 FROM t WHERE a = 1"})
    h.add_scan("total", stats, {}, {})
    assert h.resolve("1", sid)["fingerprint"] == "aaa111" and h.resolve("aaa", sid) and h.resolve("zzz", sid) is None
    assert h.queries(sid)[0]["seen_in_scans"] == 2
    prop = {"problem": "p", "change_type": "create_index", "statements": ["CREATE INDEX CONCURRENTLY IF NOT EXISTS i ON t (a)"],
            "rewritten_sql": None, "expected_effect": "", "risk": "r", "rollback": ["DROP INDEX CONCURRENTLY IF EXISTS i"]}
    h.replace_proposals(sid, "aaa111", [("pending", prop), ("pending", {**prop, "problem": "q"})])
    first, second = h.proposals(sid, "aaa111")
    h.set_verdict(first["id"], "verified", {"status": "verified", "reasons": ["ok"], "before_ms": 5, "after_ms": 1,
                  "speedup": 5.0, "before_plan": ["Seq Scan on t"], "after_plan": ["Index Scan"], "new_index_bytes": {"i": 2048}})
    h.set_verdict(second["id"], "rejected", {"status": "rejected", "reasons": ["plan got worse"], "before_ms": 1, "after_ms": 9})
    md = render(sid, h.queries(sid), h.proposals(sid))
    assert "verified fix" in md and "CONCURRENTLY" in md and "DROP INDEX CONCURRENTLY" in md
    assert "plan got worse" in md and "hint, not proof" in md and "never row data" in md
