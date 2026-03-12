from prometheus_client import Counter, Histogram

SCANS = Counter("querydoctor_scans_total", "Scans run")
PROPOSALS = Counter("querydoctor_proposals_total", "Proposals by final status", ["status"])
BLOCKED = Counter("querydoctor_blocked_statements_total", "Statements refused by the safety guard", ["source"])
LLM_REQUESTS = Counter("querydoctor_llm_requests_total", "LLM calls", ["provider", "outcome"])
VERIFY_SECONDS = Histogram("querydoctor_verify_duration_seconds", "Sandbox verification wall time",
                           buckets=(0.5, 1, 2, 5, 10, 20, 40, 80, 160))
HTTP_REQUESTS = Counter("querydoctor_http_requests_total", "HTTP requests", ["path", "status"])
