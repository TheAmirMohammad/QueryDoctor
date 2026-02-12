# ADR-0002: Verify proposals in a cloned database on a disposable server

## Status
Accepted

## Context
A proposal is only worth showing if it measurably helps. Measuring needs the index to exist, which we must not do on the target.

## Considered options
1. Hypothetical indexes (HypoPG): no data copy, but needs an extension on the target and only compares estimated costs.
2. Docker container per proposal: strongest isolation, but 10+ s startup each and needs the Docker socket.
3. `CREATE DATABASE ... TEMPLATE sample` on a separate sandbox server (selected).

## Decision
A second Postgres instance (the `sandbox` compose service) holds a template database `sample` seeded with a sample of the data. Each verification clones it (`CREATE DATABASE qd_x TEMPLATE sample`), applies the proposal, runs EXPLAIN ANALYZE before and after, and drops the clone in a `finally`. Clone + measurement takes about half a second on the demo data.

## Consequences
- Real execution times, not just planner estimates.
- The sandbox is a separate server, so a runaway index build cannot hurt the target. Isolation is per database, not per container; that is a known weaker boundary than option 2.
- Someone must build the sample (here `scripts/seed.py`); QueryDoctor does not copy production data itself.
