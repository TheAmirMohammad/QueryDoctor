# Benchmark results

Measured by `benchmarks/run_bench.py` on arm64 Darwin Python 3.14.5, Postgres 17 in Docker.
Target table sizes (planner estimates): {'customers': 20000, 'products': 2000, 'orders': 200000, 'order_items': 600000, 'audit_log': 200000}. Sandbox sample = 50% of the target. 3 repeats, stub model.

| planted problem | expected | got | before ms | after ms | speedup | new index KiB |
|---|---|---|--:|--:|--:|--:|
| missing_index | verified | verified | 3.322 | 0.006 | 553.670 | 936 |
| function_on_column | verified | verified | 2.457 | 0.008 | 307.120 | 416 |
| date_function | verified | verified | 9.046 | 0.049 | 184.610 | 2208 |
| unnecessary_sort | verified | verified | 6.013 | 0.020 | 300.650 | 3768 |
| write_heavy_table | verified | verified | 3.272 | 0.006 | 545.330 | 936 |
| useless_index | rejected | rejected | 10.511 | 10.408 | 1.010 | 704 |
| n_plus_one | advisory | advisory | - | - | - | - |
| healthy_pk_lookup | none | none | - | - | - | - |

- Outcomes matching the planted ground truth: **8/8**
- Median speedup of verified fixes (sandbox sample): 307.12x
- Verification latency (clone DB + apply + 2x EXPLAIN ANALYZE x3): median 0.53 s, max 0.71 s
- Scan: 0.009 s median; analyze (stub model, tool calls included): 0.023 s median

Caveats: the model here is the deterministic stub, so these numbers show the pipeline (guardrails, sandbox, verifier), not LLM quality. Timings are on a sampled copy; speedups on production-sized data will differ.
