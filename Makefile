.PHONY: up test lint typecheck bench openapi
up:
	docker compose up --build -d
test:
	uv run pytest -m "not integration"
lint:
	uv run ruff check .
typecheck:
	uv run mypy
bench:
	uv run python benchmarks/run_bench.py
openapi:
	uv run python scripts/export_openapi.py
