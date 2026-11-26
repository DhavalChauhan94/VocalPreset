"""VocalPreset API. All routes are under /api/v1 (bump to /api/v2 for breaking changes; keep v1 until clients move).

  /api/v1/auth/*     sign-up, login, logout, verify, reset, Google      (routers/auth.py)
  /api/v1/takes/*    upload, analyse, key, fix, mix, delete             (routers/takes.py)
  /api/v1/files/*    downloads (owner only)
  /api/v1/billing/*  rupee packs, Razorpay orders, verify, webhook      (routers/billing.py)
  /api/v1/admin/*    admins only                                        (routers/admin.py)
  /api/v1/health     liveness;  /api/v1/ready  database + redis

Run: .venv/bin/uvicorn app:app --host 127.0.0.1 --port 8092 --proxy-headers   (see SECURITY.md)
"""
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import pipeline as P
from . import ratelimit
from .audit import setup_logging
from .config import get_settings
from .db import engine
from .deps import check_csrf
from .routers import admin, auth, billing, takes
from .security import client_ip

log = logging.getLogger("vp.http")
S = get_settings()
DIST = os.path.join(P.HERE, "web", "dist")

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' https://checkout.razorpay.com",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://api.fontshare.com",   # React style={} needs inline
    "font-src 'self' https://fonts.gstatic.com https://cdn.fontshare.com",   # Tanker + General Sans (landing page)
    "img-src 'self' data: blob: https://*.razorpay.com",
    "media-src 'self' blob:",
    "connect-src 'self' https://*.razorpay.com",
    "frame-src https://api.razorpay.com https://checkout.razorpay.com",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self' https://accounts.google.com",
    "frame-ancestors 'none'",
] + (["upgrade-insecure-requests"] if S.https else []))


def _purger(stop: threading.Event):
    while not stop.wait(600):
        P.purge_expired()


@asynccontextmanager
async def lifespan(_app):
    setup_logging()
    # `kill -USR1 <pid>` prints every thread's Python stack to the log: how to see a stuck job without root
    import faulthandler
    import signal
    import sys
    faulthandler.register(signal.SIGUSR1, file=sys.stderr, all_threads=True)
    P.mark_interrupted()
    P.purge_expired()
    stop = threading.Event()
    threading.Thread(target=_purger, args=(stop,), daemon=True, name="vp-purge").start()
    yield
    stop.set()


app = FastAPI(title="VocalPreset API", version="1.0.0", lifespan=lifespan,
              docs_url=None if S.prod else "/api/docs", redoc_url=None,
              openapi_url=None if S.prod else "/api/openapi.json")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=S.allowed_hosts + (["testserver"] if S.env == "test" else []))


@app.middleware("http")
async def guard(request: Request, call_next):
    """Runs on every request: request id, body cap, CSRF, global rate limit, security headers, access log."""
    rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex[:16]
    t0 = time.time()
    path = request.url.path
    try:
        if path.startswith("/api/"):
            if request.method in ("POST", "PUT", "PATCH", "DELETE"):
                n = request.headers.get("content-length")
                if n is None and request.headers.get("transfer-encoding"):
                    return JSONResponse({"detail": "Content-Length required"}, status_code=411)
                if n is not None and (not n.isdigit() or int(n) > (S.max_upload_mb + 2) * 1024 * 1024):
                    return JSONResponse({"detail": f"File over {S.max_upload_mb} MB."}, status_code=413)
                check_csrf(request)
            ok, retry = ratelimit.hit(f"global:{client_ip(request)}", 600, 60)
            if not ok:
                return JSONResponse({"detail": "Too many requests. Slow down a little."}, status_code=429,
                                    headers={"Retry-After": str(retry)})
        resp = await call_next(request)
    except HTTPException as e:
        resp = JSONResponse({"detail": e.detail}, status_code=e.status_code, headers=e.headers)
    h = resp.headers
    h["X-Request-ID"] = rid
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "strict-origin-when-cross-origin"
    h["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(self), payment=(self \"https://checkout.razorpay.com\")"
    h["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"      # Google / Razorpay popups
    h["Content-Security-Policy"] = CSP
    if S.https:
        h["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    if path.startswith("/api/") and "cache-control" not in h:
        h["Cache-Control"] = "no-store"
    log.info("%s %s %s %d %.0fms", rid, request.method, path, resp.status_code, (time.time() - t0) * 1000)
    return resp


@app.exception_handler(RequestValidationError)
async def _validation(_req, exc: RequestValidationError):
    errs = [{"field": ".".join(str(x) for x in e.get("loc", [])[1:]), "msg": e.get("msg", "")[:120]}
            for e in exc.errors()[:10]]
    return JSONResponse({"detail": "Some fields are invalid.", "errors": errs}, status_code=422)


@app.exception_handler(Exception)
async def _crash(request: Request, exc: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Something went wrong on our side. Please try again."}, status_code=500)


v1 = APIRouter(prefix="/api/v1")
v1.include_router(auth.router)
v1.include_router(takes.router)
v1.include_router(billing.router)
v1.include_router(admin.router)


@v1.get("/health", tags=["ops"])
def health():
    return {"ok": True}


@v1.get("/ready", tags=["ops"])
def ready():
    ok = {"db": False, "redis": S.redis_url is None, "queue": P.queue_depth(), "restore_ok": not P.restore_broken}
    try:
        with engine().connect() as c:
            c.execute(text("select 1"))
        ok["db"] = True
    except Exception:
        log.exception("db not ready")
    if S.redis_url:
        try:
            ok["redis"] = bool(ratelimit._client().ping())
        except Exception:
            pass
    return JSONResponse(ok, status_code=200 if ok["db"] and ok["redis"] else 503)


app.include_router(v1)


@app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def api_404(rest: str):
    raise HTTPException(404, "Not found.")


if os.path.isdir(DIST):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST, "assets")), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        """Built files by name, anything else gets index.html (client-side routes like /admin)."""
        f = os.path.realpath(os.path.join(DIST, path))
        if path and f.startswith(os.path.realpath(DIST) + os.sep) and os.path.isfile(f):
            return FileResponse(f)
        return FileResponse(os.path.join(DIST, "index.html"), headers={"Cache-Control": "no-cache"})
