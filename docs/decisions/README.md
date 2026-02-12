# Architecture decision records

| ADR | Decision |
|---|---|
| [0001](ADR-0001-layered-guardrails.md) | Read-only role, read-only transactions and an allowlist keep the model away from writes |
| [0002](ADR-0002-sandbox-database-clone.md) | Verify in a cloned database on a disposable server |
| [0003](ADR-0003-model-adapter-and-stub.md) | OpenAI-compatible adapter plus an offline deterministic stub |
| [0004](ADR-0004-schema-and-plans-only.md) | The model sees schema and plans, never data |
| [0005](ADR-0005-verification-criteria.md) | What "verified" means, and the small-sample caveat |
| [0006](ADR-0006-psycopg-direct-and-sqlite-history.md) | psycopg without an ORM, SQLite history |
