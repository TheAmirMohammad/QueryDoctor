# ADR-0006: psycopg directly, SQLite for history

## Status
Accepted

## Context
The work is catalog queries (`pg_stat_statements`, `pg_indexes`, `pg_stats`) and DDL against someone else's schema, plus a small local history.

## Considered options
1. SQLAlchemy ORM + Alembic.
2. psycopg 3 with plain SQL, stdlib sqlite3 for history (selected).

## Decision
No ORM models exist for the target's tables, so an ORM adds nothing. History is three tables in SQLite (`scans`, `queries`, `proposals`), created idempotently.

## Consequences
- Fewer dependencies and no migration tool.
- SQLite is single-writer: fine for a CLI/one API instance, not for a fleet. Move to Postgres if that changes.
