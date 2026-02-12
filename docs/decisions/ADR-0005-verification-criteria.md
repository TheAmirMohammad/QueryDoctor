# ADR-0005: When a proposal counts as verified

## Status
Accepted

## Context
An LLM proposal that sounds right can still be useless (the planner ignores the index) or harmful (slower plan, wrong results).

## Considered options
1. Trust the model.
2. Compare planner cost only.
3. Measure time and check plan, cost and results (selected).

## Decision
Median of three EXPLAIN ANALYZE runs after a warm-up. Verified requires all of: after is not >5% slower or costlier; every new index appears in the after plan; speedup >= `MIN_SPEEDUP` (1.5); for rewrites, md5 of the result set equals the original. Anything else is `rejected` with a human reason. No example literals means `unverifiable`, reported as rejected, never verified. Every verdict carries the caveat that a sampled copy is a hint, not proof.

## Consequences
- Reports list rejected proposals with reasons; the demo has one (index on a 70%-selectivity status column).
- Write-heavy tables get a TRADE-OFF note; the cost of extra writes is not measured, only flagged.
- Thresholds are opinionated defaults, configurable by env.
