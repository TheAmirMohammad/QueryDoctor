# QueryDoctor: an AI advisor for slow PostgreSQL queries that proves its suggestions

QueryDoctor reads `pg_stat_statements`, ranks the slowest query shapes, asks a model for a fix (an index or a rewrite), and then **tests the fix in a sandbox copy of the database** before showing it to you. Proposals that do not help, or make the plan worse, are reported as rejected with the reason. It never changes the target database: it only writes advice.

Stack: Python 3.12 · psycopg 3 · FastAPI · PostgreSQL 17 (target and sandbox) · SQLite history · Jinja2 · Prometheus + Grafana · pytest, ruff, mypy on GitHub Actions.

## The problem

"Add an index" is the first thing anyone suggests for a slow query, and it is wrong often enough to hurt: the planner ignores the index (low selectivity), the index makes a write-heavy table slower, or a function on the column (`lower(email)`, `date(created_at)`) means a plain index never applies. A model suggesting fixes makes the same mistakes faster. QueryDoctor's point is the verification step and the guardrails around the model, not the model.

## Architecture

```mermaid
graph TD
    CLI["CLI: scan, analyze, verify, report"] --> Core
    API["FastAPI: POST /scan, /queries/{id}/analyze, /verify, GET /report"] --> Core

    subgraph Core["QueryDoctor core"]
        Collect["collector: pg_stat_statements,<br/>plan (GENERIC_PLAN), schema summary"]
        Analyze["analyzer: tool-calling loop<br/>run_readonly_sql, list_indexes"]
        Guard["safety: SELECT/EXPLAIN allowlist,<br/>index DDL forced to CONCURRENTLY"]
        Verify["sandbox verifier"]
        Hist[("SQLite history")]
        Rep["report.md.j2"]
    end

    Target[("target Postgres<br/>read-only role only")] -->|stats, plans, schema| Collect
    Collect --> Analyze
    Analyze <-->|schema + plan, never data| LLM["Model adapter<br/>stub or OpenAI-compatible"]
    Analyze --> Guard --> Verify
    Verify -->|"CREATE DATABASE ... TEMPLATE sample;<br/>apply; EXPLAIN ANALYZE before/after; DROP"| Sandbox[("sandbox Postgres<br/>sampled copy")]
    Verify --> Hist --> Rep
    Prom["Prometheus :9090"] -->|scrape /metrics| API
    Grafana["Grafana :3000"] --> Prom
```

Safety, in three independent layers ([ADR-0001](docs/decisions/ADR-0001-layered-guardrails.md)): the target is reached only through a read-only role, every session is read-only, and an application allowlist accepts exactly one SELECT or EXPLAIN (EXPLAIN ANALYZE is refused because it executes). The model's `run_readonly_sql` tool returns plan outlines, never rows. Proposed DDL is text only, always `CREATE INDEX CONCURRENTLY IF NOT EXISTS`, with a `DROP INDEX CONCURRENTLY` rollback.

**What is sent to the model:** the normalized query (constants are `$n`), a plan outline, and a schema summary (columns, indexes, sizes, `n_distinct`, write ratio). No row data, no MCV lists or histograms ([ADR-0004](docs/decisions/ADR-0004-schema-and-plans-only.md)). Example literals in `examples.sql` stay local and are used only for the sandbox run.

## Quickstart

```bash
docker compose up --build
```

This starts the target and sandbox Postgres, seeds a synthetic shop database (200k orders, 600k order items) with eight planted query problems, runs a workload so `pg_stat_statements` has data, then starts the API. First boot takes about a minute.

```bash
curl -s localhost:8000/healthz
curl -s -XPOST localhost:8000/scan | head -c 600
curl -s -XPOST localhost:8000/queries/1/analyze
curl -s -XPOST localhost:8000/queries/1/verify
curl -s localhost:8000/report
```

- API docs: http://localhost:8000/docs (spec committed as [`openapi.json`](openapi.json))
- Grafana: http://localhost:3000 (admin/admin), dashboard "QueryDoctor" is provisioned
- Prometheus: http://localhost:9090

CLI (same engine, run against the compose databases):

```bash
uv sync --all-groups
export TARGET_DSN=postgresql://querydoctor_ro:readonly@localhost:5433/shop \
       SANDBOX_ADMIN_DSN=postgresql://postgres:postgres@localhost:5434/postgres
docker compose up -d target sandbox
uv run python scripts/seed.py --target-admin-dsn postgresql://postgres:postgres@localhost:5433/shop \
  --sandbox-admin-dsn postgresql://postgres:postgres@localhost:5434/postgres
uv run querydoctor scan --dsn "$TARGET_DSN"      # ranked slow queries
uv run querydoctor analyze 1                     # rank number or fingerprint prefix
uv run querydoctor verify 1
uv run querydoctor report --out report.md
```

To use a real model set `LLM_PROVIDER=openai`, `OPENAI_API_KEY`, `OPENAI_BASE_URL` (Ollama: `http://localhost:11434/v1`) and `OPENAI_MODEL` ([`.env.example`](.env.example)). The default is the offline deterministic stub.

## Using it on your own database

1. Create the read-only role (see [`deploy/postgres/init-target.sql`](deploy/postgres/init-target.sql)) and `GRANT SELECT` on your tables. `pg_stat_statements` must be in `shared_preload_libraries`.
2. Build a sampled copy of your data on a separate Postgres server and name it `sample` (or set `SANDBOX_TEMPLATE_DB`). QueryDoctor does not copy production data for you.
3. `pg_stat_statements` stores `$n` placeholders, so to verify a query QueryDoctor needs one real example of it. Put one literal statement per line in `EXAMPLES_PATH` (from your slow-query log). Queries without an example are reported as unverifiable, not verified.

## What it checks

| Detection | How |
|---|---|
| Missing index (seq scan on a large table with an equality filter) | proposal, then sandbox |
| Function on an indexed column (`lower(col) = ?`) | expression index, then sandbox |
| `date(col) = ?` | range rewrite plus index, result-set checksum compared, then sandbox |
| Filter followed by an explicit sort | composite index (filter cols, sort col), then sandbox |
| N+1 pattern (thousands of cheap calls of one lookup) | advisory only; needs an app change, not verifiable here |
| Write-heavy table | verified proposals get a TRADE-OFF note with the table's write share |

A proposal is **verified** only if: it is not slower or costlier than before, every proposed index shows up in the new plan, the speedup is at least 1.5x, and (for rewrites) the result set is identical ([ADR-0005](docs/decisions/ADR-0005-verification-criteria.md)). Otherwise it is **rejected** with the measured reason.

## Measured results

From [`benchmarks/RESULTS.md`](benchmarks/RESULTS.md), produced by `uv run python benchmarks/run_bench.py` on an Apple Silicon laptop with Postgres 17 in Docker. Target: 200k orders, 600k order items, 20k customers, 200k audit rows. Sandbox: a 50% sample. 3 repeats, deterministic stub model.

| Planted problem | Expected | Got | Before | After | Speedup |
|---|---|---|--:|--:|--:|
| `orders WHERE customer_id = ?` (no index) | verified | verified | 3.32 ms | 0.006 ms | 554x |
| `lower(email) = ?` (plain index exists) | verified | verified | 2.46 ms | 0.008 ms | 307x |
| `count(*) ... date(created_at) = ?` | verified | verified | 9.05 ms | 0.049 ms | 185x |
| `status = 'pending' ORDER BY created_at DESC LIMIT 20` | verified | verified | 6.01 ms | 0.020 ms | 301x |
| `audit_log WHERE actor_id = ?` (write-heavy table) | verified + trade-off note | verified | 3.27 ms | 0.006 ms | 545x |
| `orders WHERE status = 'delivered'` (70% of rows) | rejected | rejected | 10.5 ms | 10.4 ms | 1.01x |
| `order_items WHERE order_id = ?` x 3000 (N+1) | advisory | advisory | - | - | - |
| `products WHERE id = ?` (healthy PK lookup) | no proposal | no proposal | - | - | - |

8 of 8 outcomes matched the planted ground truth. Verification (clone DB, apply, six EXPLAIN ANALYZE runs, drop) took 0.53 s median, 0.71 s max.

How to read this: the model is the deterministic stub, so these numbers show that the pipeline (guardrails, sandbox, verifier) works, **not** how good an LLM is at tuning queries. The speedups are on a sampled copy of a small synthetic dataset where Postgres is fully cached; on production-sized data, with real contention, numbers will differ.

## Limitations

- **A verified result is a hint, not proof.** The sandbox is a sample; plans and timings change with data size, distribution and cache state. Re-check on production-like data before applying. Every report says so.
- Only a stub model and the OpenAI-compatible adapter exist, and no real-model run was done for this project. The stub knows four patterns; a real model should find more, and the verifier is there to catch what it gets wrong.
- Isolation is per database on a separate server, not a container per proposal ([ADR-0002](docs/decisions/ADR-0002-sandbox-database-clone.md)).
- The allowlist is regex-based and strict; it can refuse harmless SQL. Layers 1 and 2 are what make a miss survivable ([ADR-0001](docs/decisions/ADR-0001-layered-guardrails.md)).
- Index write cost is flagged on write-heavy tables, not measured.
- Only B-tree indexes on one table. No join-order, partitioning or statistics advice. `public` schema only.
- N+1 detection is a heuristic on call count and mean time; it is advisory.
- Query examples must be supplied for verification; the history database is SQLite (single writer).
- Scans are manual (CLI or `POST /scan`); there is no scheduler and no authentication on the API, so keep it on a private network.

## What next

- Run the benchmark with a real model (Ollama or hosted) and add a golden set of query problems to score it, the way DocsQA scores retrieval.
- Container-per-proposal sandbox and `HypoPG` as a cheap first filter.
- Capture example parameters automatically (`auto_explain`, log sampling).
- Measure write amplification of a new index in the sandbox with a replayed write workload.
- Scheduled scans and trend alerts ("this fingerprint has been slow for 5 scans"; `seen_in_scans` is already tracked).

## Development

```bash
make test        # unit tests, no services
uv run pytest    # plus integration tests (needs `docker compose up -d target sandbox`; skipped otherwise)
make lint typecheck
make openapi     # regenerate openapi.json
```

Observability: `/healthz` (200 or 503 with per-dependency checks), `/metrics` (`querydoctor_scans_total`, `querydoctor_proposals_total{status}`, `querydoctor_blocked_statements_total{source}`, `querydoctor_llm_requests_total`, `querydoctor_verify_duration_seconds`, `querydoctor_http_requests_total`), JSON logs on stderr. CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs ruff, mypy, and the tests against two real Postgres 17 servers.

## License

MIT, see [LICENSE](LICENSE).
