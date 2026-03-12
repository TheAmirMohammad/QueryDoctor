from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from . import collector
from .config import Settings, get_settings
from .core import QueryDoctor
from .logging import log, setup_logging
from .metrics import HTTP_REQUESTS


class ScanRequest(BaseModel):
    sort: str = Field("total", pattern="^(total|mean|calls)$")
    top: int = Field(10, ge=1, le=100)


def create_app(settings: Settings | None = None, doctor: QueryDoctor | None = None) -> FastAPI:
    s = settings or get_settings()
    setup_logging(s.log_level)
    app = FastAPI(title="QueryDoctor", version="0.1.0",
                  description="Read-only PostgreSQL slow-query advisor. Proposes; never executes changes.")
    state: dict[str, QueryDoctor] = {}

    def qd() -> QueryDoctor:
        if "d" not in state:
            state["d"] = doctor or QueryDoctor(s)
        return state["d"]

    @app.middleware("http")
    async def count(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        resp = await call_next(request)
        route = request.scope.get("route")
        HTTP_REQUESTS.labels(getattr(route, "path", "unmatched"), str(resp.status_code)).inc()
        return resp

    @app.get("/healthz")
    def healthz(response: Response) -> dict[str, Any]:
        checks = {"target_db": False, "history": False}
        try:
            with collector.connect_ro(s.target_dsn, 2000) as c:
                c.execute("SELECT 1")
            checks["target_db"] = True
        except Exception as e:
            log("api", "target db unreachable", error=e.__class__.__name__)
        try:
            qd().history.latest_scan()
            checks["history"] = True
        except Exception as e:
            log("api", "history unavailable", error=e.__class__.__name__)
        ok = all(checks.values())
        response.status_code = 200 if ok else 503
        return {"status": "ok" if ok else "degraded", "checks": checks}

    @app.get("/metrics")
    def metrics() -> Response:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/scan")
    def scan(req: ScanRequest | None = None) -> dict[str, Any]:
        req = req or ScanRequest()
        d = qd()
        sid = d.scan(req.sort, req.top)
        return {"scan_id": sid, "queries": d.history.queries(sid)}

    @app.get("/queries")
    def queries() -> dict[str, Any]:
        d = qd()
        sid = d.history.latest_scan()
        if sid is None:
            raise HTTPException(404, "no scan yet")
        return {"scan_id": sid, "queries": d.history.queries(sid)}

    def _run(fn: Callable[[str], list[dict[str, Any]]], ident: str) -> dict[str, Any]:
        try:
            return {"proposals": fn(ident)}
        except LookupError as e:
            raise HTTPException(404, str(e)) from e

    @app.post("/queries/{ident}/analyze")
    def analyze(ident: str) -> dict[str, Any]:
        return _run(qd().analyze, ident)

    @app.post("/queries/{ident}/verify")
    def verify(ident: str) -> dict[str, Any]:
        return _run(qd().verify, ident)

    @app.get("/report", response_class=PlainTextResponse)
    def report() -> str:
        try:
            return qd().report()
        except LookupError as e:
            raise HTTPException(404, str(e)) from e

    return app


app = create_app()
