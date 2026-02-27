import os

import psycopg
import pytest

from querydoctor.config import Settings

TARGET_ADMIN = os.getenv("QD_TEST_TARGET_ADMIN_DSN", "postgresql://postgres:postgres@localhost:5433/shop")
SANDBOX_ADMIN = os.getenv("QD_TEST_SANDBOX_ADMIN_DSN", "postgresql://postgres:postgres@localhost:5434/postgres")


def _reachable(dsn: str) -> bool:
    try:
        psycopg.connect(dsn, connect_timeout=2).close()
        return True
    except psycopg.Error:
        return False


@pytest.fixture(scope="session")
def pg_env(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    """Seeded target + sandbox template at small scale. Skips if the two Postgres servers are not up."""
    if not (_reachable(TARGET_ADMIN) and _reachable(SANDBOX_ADMIN)):
        pytest.skip("target/sandbox Postgres not reachable (docker compose up -d target sandbox)")
    from querydoctor import demo

    d = tmp_path_factory.mktemp("qd")
    scale = 0.2
    demo.seed(TARGET_ADMIN, scale)
    demo.grant_read_only(TARGET_ADMIN)
    demo.make_sandbox_template(SANDBOX_ADMIN, "sample_test", scale)
    demo.run_workload(TARGET_ADMIN, scale, audit_writes=300, examples_out=str(d / "examples.sql"))
    base = TARGET_ADMIN.rsplit("@", 1)[1]
    return Settings(
        target_dsn=f"postgresql://querydoctor_ro:readonly@{base}",
        sandbox_admin_dsn=SANDBOX_ADMIN, sandbox_template_db="sample_test",
        history_path=str(d / "h.db"), examples_path=str(d / "examples.sql"), llm_provider="stub",
    )
