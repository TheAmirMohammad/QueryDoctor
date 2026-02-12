# ADR-0001: Three independent layers keep the model away from writes

## Status
Accepted

## Context
The model chooses SQL to inspect (tool calls) and proposes DDL. Prompt instructions are not a security control, so a prompt-injected or merely wrong model must not be able to change the target database.

## Considered options
1. Prompt rules only (rejected: not enforceable).
2. SQL allowlist only (rejected: a parser bug is a breach).
3. Defence in depth (selected): read-only DB role, then `default_transaction_read_only` / READ ONLY transactions, then an application allowlist.

## Decision
Layer 1: the target is reached only as `querydoctor_ro` (`pg_read_all_stats` plus SELECT, `default_transaction_read_only=on`, `statement_timeout`). Layer 2: every connection opens a read-only session. Layer 3: `querydoctor/safety.py` accepts exactly one SELECT or EXPLAIN statement, refuses EXPLAIN ANALYZE (it executes), data-modifying CTEs, `SELECT ... INTO`, locking clauses and dangerous functions, and the `run_readonly_sql` tool returns plan outlines, never rows. Proposed DDL is never run on the target; it is only emitted as text, always as `CREATE INDEX CONCURRENTLY IF NOT EXISTS` with a matching `DROP INDEX CONCURRENTLY` rollback.

## Consequences
- Tests cover layer 3 with ~30 forbidden statements and a malicious scripted model, and layer 2 against real Postgres.
- Blocked attempts are counted in `querydoctor_blocked_statements_total`.
- The allowlist is regex based after stripping comments and literals. It is deliberately strict and may refuse harmless SQL; layers 1 and 2 are what make a miss survivable.
