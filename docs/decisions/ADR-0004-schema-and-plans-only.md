# ADR-0004: The model sees schema and plan outlines, never data

## Status
Accepted

## Context
Slow-query tuning does not need row values, and sending customer data to a hosted model would be a compliance problem.

## Considered options
1. Send sample rows or column statistics for better advice.
2. Send schema, index definitions, estimates and plans only (selected).

## Decision
The prompt contains the normalized query (constants are `$n` placeholders from pg_stat_statements), a plan outline (node types, relations, indexes, filters, row and cost estimates, from GENERIC_PLAN so no values appear) and a schema summary (columns, indexes, size, `n_distinct`, write ratio). `schema.py` never reads `pg_stats.most_common_vals` or histograms. A test asserts seeded values never appear in the summary.

## Consequences
- Advice cannot use value skew beyond `n_distinct`; the sandbox check catches wrong guesses.
- Example literals (examples.sql) are used only locally, for sandbox EXPLAIN ANALYZE, and never sent to the model.
