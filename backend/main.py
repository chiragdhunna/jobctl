"""FastAPI application entrypoint.

Run with:  uvicorn backend.main:app --reload --port 8000
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

import logging

from backend.db.session import init_db
from backend.routers import studio
from backend.routers import worker as worker_router
from backend.routers import agents as agents_router
from backend.routers import applications as applications_router
from backend.routers import debug as debug_router
from backend.routers import jobs as jobs_router
from backend.routers import outreach as outreach_router
from backend.routers import settings as settings_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Ensure the schema exists before serving any request.
    init_db()
    try:
        yield
    finally:
        worker = worker_router.worker
        worker.stop()
        if worker.thread and worker.thread.is_alive():
            import asyncio
            await asyncio.to_thread(worker.thread.join, 10)


app = FastAPI(
    title="jobctl",
    version="0.2.0",
    description="Local job discovery, matching, CVs, applications and outreach.",
    lifespan=lifespan,
)

app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "backend", "testserver"])


@app.middleware("http")
async def local_requests(request: Request, call_next):
    # The dashboard calls the API server-to-server. Block cross-site browser writes.
    if request.method != "GET" and request.headers.get("origin") and request.headers.get("origin") != str(request.base_url).rstrip("/"):
        return JSONResponse({"detail": "Cross-site request denied"}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(studio.router)
app.include_router(worker_router.router)
app.include_router(settings_router.router)
app.include_router(jobs_router.router)
app.include_router(applications_router.router)
app.include_router(outreach_router.router)
app.include_router(agents_router.router)
app.include_router(debug_router.router)


@app.get("/health", tags=["system"])
def health() -> dict:
    """Liveness probe used by run.sh and the dashboard."""
    return {"status": "ok"}
