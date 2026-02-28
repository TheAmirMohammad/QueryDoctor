"""End to end against real Postgres (target + sandbox). Skipped when the servers are not up."""

import json
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from querydoctor import collector, demo, schema
from querydoctor.analyzer import Proposal
from querydoctor.api import create_app
from querydoctor.config import Settings
from querydoctor.core import QueryDoctor
from querydoctor.sandbox import verify

pytestmark = pytest.mark.integration


def test_scan_analyze_verify_planted_problems(pg_env: Settings) -> None:
    qd = QueryDoctor(pg_env)
    sid = qd.scan()
    ranked = qd.history.queries(sid)
    assert len(ranked) == len(demo.PLANTED)
    by_text = {q["query"]: q for q in ranked}
    expect = {
        "FROM orders WHERE customer_id = $1": "verified",
        "lower(email) = $1": "verified",
        "date(created_at) = $1": "verified",
        "ORDER BY created_at DESC LIMIT $2": "verified",
        "total_cents FROM orders WHERE status = $1": "rejected",  # 70% of rows: planner ignores the index
        "FROM audit_log WHERE actor_id = $1": "verified",
    }
    for frag, want in expect.items():
        q = by_text[min((k for k in by_text if frag in k), key=len)]
        qd.analyze(str(q["rank"]), sid)
        rows = qd.verify(str(q["rank"]), sid)
        assert [r["status"] for r in rows] == [want], (frag, rows)
        v = rows[0]["verdict"]
        assert v["reasons"] and "hint, not proof" in v["caveat"]
        if want == "verified":
            assert v["speedup"] >= pg_env.min_speedup
            assert all("CONCURRENTLY" in s for s in rows[0]["proposal"]["statements"])
        else:
            assert "ignored" in v["reasons"][0] or "worse" in v["reasons"][0]
    # control query: nothing to fix. N+1 query: advisory only.
    ctl = next(v for k, v in by_text.items() if "FROM products" in k)
    assert qd.analyze(str(ctl["rank"]), sid) == []
    n1 = next(v for k, v in by_text.items() if "FROM order_items" in k)
    assert [r["status"] for r in qd.analyze(str(n1["rank"]), sid)] == ["advisory"]
    # write-heavy trade-off is reported
    al = next(v for k, v in by_text.items() if "FROM audit_log" in k)
    risk = qd.history.proposals(sid, al["fingerprint"])[0]["proposal"]["risk"]
    assert "TRADE-OFF" in risk and "write-heavy" in risk
    md = qd.report(sid)
    assert "Rejected proposals" in md and "planner ignored" in md and "Advisories" in md


def test_target_untouched_and_ro_role_cannot_write(pg_env: Settings) -> None:
    qd = QueryDoctor(pg_env)
    sid = qd.scan()
    q = next(q for q in qd.history.queries(sid) if "customer_id" in q["query"])
    qd.analyze(str(q["rank"]), sid)
    qd.verify(str(q["rank"]), sid)
    with collector.connect_ro(pg_env.target_dsn, 2000) as c:
        names = {r["indexname"] for r in c.execute("SELECT indexname FROM pg_indexes WHERE schemaname='public'")}
        assert not any(n.startswith("idx_") for n in names)  # nothing was created on the target
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            c.execute("CREATE TABLE evil (a int)")
        c.rollback()
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            c.execute("DELETE FROM orders")
    with psycopg.connect(pg_env.sandbox_admin_dsn) as c:  # clone databases are dropped afterwards
        assert c.execute("SELECT count(*) FROM pg_database WHERE datname LIKE 'qd\\_%'").fetchone()[0] == 0  # type: ignore[index]


def test_schema_summary_contains_no_row_data(pg_env: Settings) -> None:
    marker = "user1@Example.com"
    with collector.connect_ro(pg_env.target_dsn, 2000) as c:
        s = schema.summarize(c, "SELECT * FROM customers WHERE lower(email) = $1")
    blob = json.dumps(s)
    assert marker not in blob and "Customer 1" not in blob and "most_common" not in blob
    t = s["tables"][0]
    assert t["table"] == "customers" and t["row_estimate"] > 0 and t["indexes"]


def test_sandbox_rejects_worse_plan_and_wrong_rewrite(pg_env: Settings) -> None:
    ex = "SELECT id FROM orders WHERE customer_id = 5"
    tab = ["orders"]
    # an index that cannot help this query -> planner ignores it -> rejected with reason
    v = verify(Proposal(problem="x", statements=["CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_x ON orders (total_cents)"],
                        tables=tab), "SELECT id FROM orders WHERE customer_id = $1", ex, pg_env)
    assert v.status == "rejected" and "ignored" in v.reasons[0]
    # a rewrite that changes the result set -> rejected
    v = verify(Proposal(problem="x", change_type="both", rewritten_sql="SELECT id FROM orders WHERE customer_id = $1 + 1",
                        statements=["CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_c ON orders (customer_id)"], tables=tab),
               "SELECT id FROM orders WHERE customer_id = $1", ex, pg_env)
    assert v.status == "rejected" and "different results" in v.reasons[0]
    # no example literals -> unverifiable, never "verified"
    v = verify(Proposal(problem="x", statements=["CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_y ON orders (customer_id)"]),
               "q", None, pg_env)
    assert v.status == "unverifiable"


def test_api_flow_and_health(pg_env: Settings) -> None:
    c = TestClient(create_app(pg_env))
    h = c.get("/healthz")
    assert h.status_code == 200 and h.json()["status"] == "ok"
    r = c.post("/scan", json={"sort": "total", "top": 3})
    assert r.status_code == 200 and len(r.json()["queries"]) == 3
    assert c.post("/queries/1/analyze").status_code == 200
    assert c.post("/queries/1/verify").json()["proposals"][0]["status"] in ("verified", "rejected")
    assert c.post("/queries/nope/analyze").status_code == 404
    assert "QueryDoctor report" in c.get("/report").text
    assert "querydoctor_scans_total" in c.get("/metrics").text
    assert c.post("/scan", json={"sort": "bogus"}).status_code == 422


def test_healthz_degraded_when_target_down(tmp_path: Any) -> None:
    s = Settings(target_dsn="postgresql://x:y@127.0.0.1:1/none", history_path=str(tmp_path / "h.db"))
    r = TestClient(create_app(s)).get("/healthz")
    assert r.status_code == 503 and r.json()["checks"] == {"target_db": False, "history": True}
