import json
from pathlib import Path

from fastapi.testclient import TestClient

from querydoctor.api import create_app
from querydoctor.config import Settings


def test_openapi_matches_committed() -> None:
    committed = json.loads((Path(__file__).parent.parent / "openapi.json").read_text())
    assert create_app(Settings()).openapi() == committed, "run `make openapi`"


def test_metrics_and_404_without_scan(tmp_path: Path) -> None:
    c = TestClient(create_app(Settings(history_path=str(tmp_path / "h.db"))))
    assert c.get("/queries").status_code == 404
    assert c.get("/report").status_code == 404
    assert "querydoctor_blocked_statements_total" in c.get("/metrics").text
