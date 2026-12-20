"""FastAPI application entrypoint.

Run with:  uvicorn backend.main:app --reload --port 8000
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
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
    if getattr(app.state, "restore_jobctl_session", False):
        from backend.db.session import SessionLocal
        from scheduler.runner import restore_session
        with SessionLocal() as db:
            restore_session(db, worker_router.worker)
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
    # The browser UI and API share an origin. Do not accept cross-site writes.
    if request.method != "GET" and request.headers.get("origin") and request.headers.get("origin") != str(request.base_url).rstrip("/"):
        return JSONResponse({"detail": "Cross-site request denied"}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard"
app.mount("/assets", StaticFiles(directory=DASHBOARD / "static"), name="assets")


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(DASHBOARD / "index.html", headers={
        "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; "
                                   "frame-ancestors 'none'; form-action 'self'"
    })


@app.get("/CV_Studio", include_in_schema=False)
@app.get("/Board_Profiles", include_in_schema=False)
@app.get("/Recommended", include_in_schema=False)
@app.get("/Applied", include_in_schema=False)
@app.get("/Agent_Activity", include_in_schema=False)
@app.get("/Suggestions", include_in_schema=False)
@app.get("/Settings", include_in_schema=False)
@app.get("/Resume_Versions", include_in_schema=False)
@app.get("/Outreach", include_in_schema=False)
def old_bookmark(request: Request):
    section = {"/CV_Studio": "cv", "/Board_Profiles": "cv", "/Applied": "applications",
               "/Settings": "settings"}.get(request.url.path, "jobs")
    return RedirectResponse("/#" + section)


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
