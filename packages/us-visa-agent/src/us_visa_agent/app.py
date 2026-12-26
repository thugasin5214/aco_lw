"""Loopback-only UI / API. No dependency on aco.

Two kinds of caller:
- the page itself (`ui`): session cookie set when the page loads + `X-Visa-Client: local-ui`
  header (a cross-site page can do neither); everything, including the AIS login.
- aco's local agent (`agent`): `Authorization: Bearer <agent_token>` (file in the data directory,
  0600). Limited to AGENT_ROUTES: it can read / fill the profile, check, watch and book, but never
  sees or sets the AIS login and cannot switch auto-booking on.
"""

from __future__ import annotations

import contextlib
import secrets
import threading
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import profile as prof
from .ais import FACILITIES, VisaError
from .service import VisaService
from .store import Store

AGENT_ROUTES = {
    ("GET", "/api/profile"),
    ("PATCH", "/api/profile"),
    ("GET", "/api/form"),
    ("GET", "/api/checklist"),
    ("GET", "/api/status"),
    ("POST", "/api/check"),
    ("PUT", "/api/watch"),
    ("GET", "/api/notices"),
    ("POST", "/api/book"),
}


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfilePut(Model):
    data: dict
    revision: int = Field(ge=0)


class ProfilePatch(Model):
    updates: dict = Field(max_length=200)
    revision: int | None = None


class Login(Model):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class Watch(Model):
    action: str = Field(pattern="^(start|stop|config)$")
    facility: str | None = None
    earliest: str | None = None
    latest: str | None = None
    interval_s: int | None = Field(default=None, ge=1)
    min_improve_days: int | None = Field(default=None, ge=1)
    auto_book: bool | None = None


class Book(Model):
    date: str
    time: str | None = None


def create_app(data_dir: Path | None = None, *, transport=None, watcher: bool = True):
    store = Store(data_dir)
    svc = VisaService(store, transport)
    agent_token = store.agent_token()
    session = secrets.token_urlsafe(32)
    stop = threading.Event()

    @contextlib.asynccontextmanager
    async def lifespan(app):
        if watcher:
            threading.Thread(target=svc.watch_loop, args=(stop,), daemon=True).start()
        yield
        stop.set()
        svc.wake.set()

    app = FastAPI(title="US Visa Agent", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.service, app.state.store = svc, store
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"]
    )

    @app.middleware("http")
    async def access(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            return JSONResponse({"error": "Cross-origin access denied"}, status_code=403)
        path = request.url.path
        if path.startswith("/api/"):
            auth = request.headers.get("authorization", "")
            if auth.startswith("Bearer ") and secrets.compare_digest(auth[7:], agent_token):
                if (request.method, path) not in AGENT_ROUTES:
                    return JSONResponse({"error": "not available to the agent"}, status_code=403)
                request.state.caller = "agent"
            elif request.headers.get("x-visa-client") == "local-ui" and secrets.compare_digest(
                request.cookies.get("visa_session", ""), session
            ):
                request.state.caller = "ui"
            else:
                return JSONResponse({"error": "Open the local UI first"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' "
            "'unsafe-inline'; connect-src 'self'; img-src 'self' data:; "
            "frame-ancestors http://127.0.0.1:* http://localhost:*; base-uri 'none'; "
            "form-action 'self'"
        )
        return response

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(VisaError)
    async def visa_error(request, exc):
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=409)

    @app.get("/", response_class=HTMLResponse)
    def index():
        html = (Path(__file__).parent / "index.html").read_text()
        r = HTMLResponse(html)
        r.set_cookie("visa_session", session, httponly=True, samesite="strict")
        return r

    @app.get("/health")
    def health():
        return {"ok": True}

    # ---- profile ----
    def profile_view():
        p = store.profile()
        return {**p, "missing": prof.missing(p["data"])}

    @app.get("/api/form")
    def form():
        return {"form": prof.form(), "facilities": sorted(FACILITIES["en-ca"])}

    @app.get("/api/profile")
    def get_profile():
        return profile_view()

    @app.put("/api/profile")
    def put_profile(body: ProfilePut):
        prof.merge({}, {s: v for s, v in body.data.items() if isinstance(v, dict)})  # validates
        store.save_profile(body.data, body.revision)
        return profile_view()

    @app.patch("/api/profile")
    def patch_profile(body: ProfilePatch):
        cur = store.profile()
        store.save_profile(prof.merge(cur["data"], body.updates), body.revision)
        return profile_view()

    @app.delete("/api/profile")
    def delete_profile():
        store.save_profile({}, None)
        return profile_view()

    @app.get("/api/checklist")
    def checklist(category: str = "", lang: str = "en"):
        cat = category or (store.profile()["data"].get("trip") or {}).get("visa_category", "")
        return {"category": cat or "B1/B2", "documents": prof.checklist(cat, lang == "zh")}

    # ---- AIS login (page only) ----
    @app.post("/api/login")
    def login(body: Login):
        store.save_credentials(body.email.strip(), body.password)
        return {"login_saved": True}

    @app.delete("/api/login")
    def forget_login():
        store.forget_credentials()
        svc.set_watching(False)
        return {"login_saved": False}

    # ---- appointments ----
    @app.get("/api/status")
    def status():
        return svc.status()

    @app.post("/api/check")
    def check():
        return svc.check().as_dict()

    @app.put("/api/watch")
    def watch(body: Watch, request: Request):
        conf = body.model_dump(exclude_none=True, exclude={"action"})
        if "auto_book" in conf and request.state.caller != "ui":
            return JSONResponse(
                {"error": "auto-booking can only be switched on the plugin page"},
                status_code=403,
            )
        if conf:
            svc.configure(**conf)
        if body.action in ("start", "stop"):
            svc.set_watching(body.action == "start")
        return svc.status()

    @app.get("/api/notices")
    def notices(after: int = 0):
        return {"notices": store.notices(after)}

    @app.post("/api/book")
    def book(body: Book, request: Request):
        return svc.book(body.date, body.time, by=request.state.caller)

    return app
