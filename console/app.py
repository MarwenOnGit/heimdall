"""The console's HTTP side: JSON for the page, and the few things it can do.

It listens on this machine only and has no login: whoever can open it already
has the kubectl access it uses. What it does have to stop is another website
in the same browser. The Host check stops DNS rebinding, and a header that
only a same-origin script can send stops forged requests.
"""

import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from console import cluster, simulate

STATIC = Path(__file__).parent / "static"
PAGE_POLICY = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
# A report carries its own styles and nothing else.
REPORT_POLICY = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"

# Names go into PromQL, LogQL and command lines, so only names get through.
Service = Annotated[str, Query(pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")]
IncidentId = r"^inc_[0-9_]{1,40}$"


class Decision(BaseModel):
    decision: Literal["approve", "reject"]


class Take(BaseModel):
    by: str = Field(min_length=1, max_length=60)


class Resolve(Take):
    note: str = Field(min_length=1, max_length=1000)


class Freeze(BaseModel):
    frozen: bool


class Model(BaseModel):
    base_url: str = Field(pattern=r"^https://[^\s?#@]+$", max_length=300)
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@-]*$", max_length=200)
    api_key: str = Field(default="", pattern=r"^[!-~]*$", max_length=500)
    min_interval_seconds: int = Field(default=0, ge=0, le=600)


def create_app() -> FastAPI:
    forwards = cluster.Forwards()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        forwards.close()

    app = FastAPI(
        title="Heimdall console", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method != "GET" and request.headers.get("x-heimdall-console") != "1":
            return JSONResponse({"detail": "not sent by the console page"}, 403)
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", PAGE_POLICY)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.exception_handler(cluster.ClusterError)
    def cluster_error(_: Request, error: Exception) -> Response:
        return JSONResponse({"detail": str(error)}, 502)

    @app.exception_handler(simulate.SimulationError)
    def simulation_error(_: Request, error: Exception) -> Response:
        return JSONResponse({"detail": str(error)}, 409)

    # ------------------------------------------------------------ reading

    @app.get("/api/state")
    def state(fresh: bool = False) -> dict[str, Any]:
        return cluster.state(max_age=0 if fresh else 3)

    @app.get("/api/incidents/{incident_id}")
    def incident(incident_id: str) -> Response:
        return Response(
            cluster.heimdall("incident", "show", _incident(incident_id), "--json"),
            media_type="application/json",
        )

    @app.get("/incidents/{incident_id}/postmortem")
    def postmortem(incident_id: str) -> Response:
        page = cluster.heimdall("incident", "postmortem", _incident(incident_id), "--html")
        return HTMLResponse(page, headers={"Content-Security-Policy": REPORT_POLICY})

    @app.get("/api/metrics")
    def metrics(service: Service, start: float, end: float) -> dict[str, Any]:
        end = min(end, time.time())
        if not 0 < end - start <= 2 * 86400:
            raise HTTPException(422, "the time range must be up to two days, in the past")
        return cluster.series(service, start, end)

    @app.get("/api/logs")
    def logs(
        service: Annotated[str, Query(pattern=r"^[a-z0-9-]{0,63}$")] = "",
        text: Annotated[str, Query(max_length=200)] = "",
        minutes: Annotated[int, Query(ge=1, le=1440)] = 15,
    ) -> list[dict[str, str]]:
        return cluster.logs(service, text, minutes)

    @app.get("/api/simulations")
    def simulations() -> dict[str, Any]:
        return {"catalog": simulate.catalog(), **simulate.status()}

    @app.get("/reports/{name:path}")
    def report(name: str) -> Response:
        text = simulate.report(name)
        if text is None:
            raise HTTPException(404, "no such report")
        return PlainTextResponse(text)

    @app.get("/open/{tool}")
    def open_tool(tool: str, path: str = "/") -> Response:
        """Open one of the cluster's own web pages, through a port-forward."""
        if tool not in cluster.TOOLS or not path.startswith("/"):
            raise HTTPException(404, "no such tool")
        return RedirectResponse(forwards.url(tool) + path, 302)

    # ------------------------------------------------------------ changing

    @app.post("/api/approvals/{approval_id}")
    def decide(approval_id: str, body: Decision) -> dict[str, str]:
        if not approval_id.isalnum():
            raise HTTPException(404, "no such approval")
        return {
            "status": cluster.heimdall("approval", "decide", approval_id, body.decision).strip()
        }

    # `--by=` and not `--by `: a name that starts with a dash is not an option.
    @app.post("/api/incidents/{incident_id}/take")
    def take(incident_id: str, body: Take) -> dict[str, str]:
        cluster.heimdall("incident", "take", _incident(incident_id), f"--by={body.by}")
        return {"status": "taken"}

    @app.post("/api/incidents/{incident_id}/resolve")
    def resolve(incident_id: str, body: Resolve) -> dict[str, str]:
        cluster.heimdall(
            "incident", "resolve", _incident(incident_id), f"--by={body.by}", f"--note={body.note}"
        )
        return {"status": "resolved"}

    @app.post("/api/freeze")
    def freeze(body: Freeze) -> dict[str, bool]:
        cluster.heimdall("freeze" if body.frozen else "unfreeze")
        return {"frozen": body.frozen}

    @app.post("/api/simulations/stop")
    def stop() -> dict[str, str]:
        simulate.stop()
        return {"status": "stopping"}

    @app.post("/api/simulations/{scenario}/start")
    def start(scenario: str) -> dict[str, str]:
        simulate.start(scenario)
        return {"status": "started"}

    @app.post("/api/model")
    def model(body: Model) -> dict[str, str]:
        if simulate.status()["running"]:
            raise HTTPException(
                409, "a simulation is running; changing the model restarts Heimdall"
            )
        cluster.set_model(body.base_url, body.model, body.api_key, body.min_interval_seconds)
        return {"status": "switched"}

    @app.get("/")
    def index() -> Response:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _incident(incident_id: str) -> str:
    if not re.fullmatch(IncidentId, incident_id):
        raise HTTPException(404, "no such incident")
    return incident_id
