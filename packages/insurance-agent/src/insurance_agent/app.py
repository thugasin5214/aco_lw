"""Loopback-only UI/API. No dependency on the video orchestrator."""

import secrets
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import providers as catalog
from .compare import compare
from .models import CaseInput, Model, Quote
from .providers import coverage, plan
from .store import Store
from .workflow import FakeAdapter, demo_case, run_workflow


class IntakeText(Model):
    text: str = Field(min_length=1, max_length=40000)


class Draft(Model):
    profile: dict = Field(default_factory=dict)
    scenario: dict = Field(default_factory=dict)
    synthetic: bool = False

    @field_validator("profile", "scenario")
    @classmethod
    def draft_shapes(cls, value, info):
        object_fields = ("applicant", "home") if info.field_name == "profile" else ("auto", "home")
        for key in object_fields:
            if key in value and not isinstance(value[key], dict):
                raise ValueError(f"{key} must be an object")
        if info.field_name == "profile":
            for key in ("drivers", "vehicles"):
                if key in value and (
                    not isinstance(value[key], list)
                    or not all(isinstance(item, dict) for item in value[key])
                    or len(value[key]) > 20
                ):
                    raise ValueError(f"{key} must contain up to 20 objects")
        return value


class DraftUpdate(Model):
    draft: Draft
    revision: int = Field(ge=0)


class Approval(Model):
    step: int = Field(ge=1)
    # Field id -> value to type/choose. Omitted fields are left untouched.
    values: dict[str, str | bool] = Field(default_factory=dict, max_length=200)
    button: str | None = None


class AllowHost(Model):
    host: str = Field(min_length=1, max_length=253)


class Handoff(Model):
    provider: str
    profile_revision: str
    consent: bool


def create_app(data_dir: Path | None = None, *, browser_headless: bool | None = None):
    from .browser import BrowserManager, StepConflict

    store = Store(data_dir or Path.home() / ".local/share/insurance-agent")
    browsers = BrowserManager(store, headless=browser_headless)
    app = FastAPI(title="Ontario Insurance Agent", docs_url=None, redoc_url=None)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"]
    )
    token = secrets.token_urlsafe(32)

    @app.middleware("http")
    async def local_session(request: Request, call_next):
        origin = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.url.netloc}"
        if origin and origin != expected:
            return JSONResponse({"error": "Cross-origin access denied"}, status_code=403)
        if request.url.path.startswith("/api/") and (
            request.headers.get("x-insurance-client") != "local-ui"
            or not secrets.compare_digest(request.cookies.get("insurance_session", ""), token)
        ):
            return JSONResponse({"error": "Open the local UI first"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; frame-ancestors http://127.0.0.1:* http://localhost:*; "
            "base-uri 'none'; form-action 'self'"
        )
        return response

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"error": "Case not found"}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/", response_class=HTMLResponse)
    def index():
        response = HTMLResponse(Path(__file__).with_name("index.html").read_text())
        response.set_cookie("insurance_session", token, httponly=True, samesite="strict")
        return response

    @app.get("/intake.js")
    def intake_script():
        return FileResponse(Path(__file__).with_name("intake.js"), media_type="text/javascript")

    @app.get("/channels.js")
    def channels_script():
        return FileResponse(Path(__file__).with_name("channels.js"), media_type="text/javascript")

    @app.get("/autofill.js")
    def autofill_script():
        return FileResponse(Path(__file__).with_name("autofill.js"), media_type="text/javascript")

    @app.post("/api/intake/text")
    def intake_text(payload: IntakeText):
        from .intake import suggest

        return suggest(payload.text)

    async def _read_upload(request: Request) -> str:
        """OCR an uploaded image or read a PDF locally; returns the extracted text."""
        from starlette.concurrency import run_in_threadpool

        from .intake import recognize_image, recognize_pdf

        mime = request.headers.get("content-type", "").split(";")[0]
        if mime == "application/pdf":
            reader, limit = recognize_pdf, 25 * 1024 * 1024
        elif mime in {"image/png", "image/jpeg", "image/heic", "image/heif", "image/webp"}:
            reader, limit = recognize_image, 10 * 1024 * 1024
        else:
            raise HTTPException(415, "unsupported_file_type")
        content = bytearray()
        async for chunk in request.stream():
            content.extend(chunk)
            if len(content) > limit:
                raise HTTPException(413, "file_too_large")
        if not content:
            raise HTTPException(400, "empty_file")
        try:
            return await run_in_threadpool(reader, bytes(content))
        except RuntimeError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/intake/image")
    async def intake_image(request: Request):
        from .intake import suggest

        extracted = await _read_upload(request)
        return {"text": extracted, **suggest(extracted)}

    @app.post("/api/quote-evidence/image")
    async def quote_evidence(request: Request):
        """OCR a quote result screenshot; returns text and dollar amounts to confirm."""
        from .intake import quote_amounts

        text = await _read_upload(request)
        return {"text": text, "amounts": quote_amounts(text)}

    @app.get("/api/draft")
    def get_draft():
        return store.get_draft()

    @app.put("/api/draft")
    def save_draft(payload: DraftUpdate):
        try:
            return store.save_draft(payload.draft.model_dump(), payload.revision)
        except ValueError as exc:
            raise HTTPException(409, "draft_conflict") from exc

    @app.get("/health")
    def health():
        return {"status": "ok", "live_automation": "approval_gated", "version": "0.1.0"}

    @app.get("/api/template")
    def template():
        return demo_case().model_dump(mode="json")

    @app.get("/api/providers")
    def providers():
        return catalog.PROVIDERS

    @app.get("/api/coverage")
    def market_coverage(channels: str | None = None):
        ids = [c for c in channels.split(",") if c] if channels is not None else None
        return coverage(ids)

    @app.post("/api/demo")
    def demo():
        # Synthetic workflow results are deliberately never inserted into real quote tables.
        return run_workflow(demo_case(), FakeAdapter(), synthetic=True)

    @app.post("/api/simulate")
    def simulate(case: CaseInput):
        return run_workflow(case, FakeAdapter(), synthetic=True)

    @app.post("/api/cases")
    def create(case: CaseInput):
        return {"id": store.create(case), "plan": plan(case)}

    @app.get("/api/cases/{key}")
    def get_case(key: str):
        case = store.get(key)
        return {
            "case": case.model_dump(mode="json"),
            "plan": plan(case),
            "quotes": [q.model_dump(mode="json") for q in store.quotes(key)],
        }

    @app.post("/api/cases/{key}/handoffs")
    def handoff(key: str, payload: Handoff):
        if not payload.consent:
            raise HTTPException(400, "Explicit quote-only consent is required")
        return store.handoff(key, payload.provider, payload.profile_revision)

    @app.post("/api/cases/{key}/autofill")
    def start_autofill(key: str, payload: Handoff):
        """Open the channel's quote form in a browser; every step waits for approval."""
        if not payload.consent:
            raise HTTPException(400, "Explicit quote-only consent is required")
        task = store.handoff(key, payload.provider, payload.profile_revision)
        return browsers.start(key, task["provider"], task).view()

    @app.get("/api/autofill/{run_id}")
    def autofill_status(run_id: str):
        return browsers.get(run_id).view()

    @app.post("/api/autofill/{run_id}/approve")
    def autofill_approve(run_id: str, payload: Approval):
        try:
            browsers.get(run_id).approve(payload.step, payload.values, payload.button)
        except StepConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"accepted": payload.step}

    @app.post("/api/autofill/{run_id}/refresh")
    def autofill_refresh(run_id: str):
        browsers.get(run_id).refresh()
        return {"ok": True}

    @app.post("/api/autofill/{run_id}/allow-host")
    def autofill_allow(run_id: str, payload: AllowHost):
        browsers.get(run_id).allow_host(payload.host)
        return {"ok": True}

    @app.post("/api/autofill/{run_id}/capture")
    def autofill_capture(run_id: str):
        browsers.get(run_id).capture_page()
        return {"ok": True}

    @app.post("/api/autofill/{run_id}/stop")
    def autofill_stop(run_id: str):
        browsers.get(run_id).stop()
        return {"ok": True}

    @app.delete("/api/cases/{key}/answers")
    def clear_answers(key: str):
        store.get(key)
        store.clear_answers(key)
        return {"cleared": key}

    @app.post("/api/cases/{key}/quotes")
    def add_quote(key: str, quote: Quote):
        if urlsplit(str(quote.source_url)).hostname.endswith(".invalid"):
            raise HTTPException(400, "Synthetic quotes cannot enter real cases")
        store.add_quote(key, quote)
        return {"saved": quote.id}

    @app.get("/api/cases/{key}/comparison")
    def comparison(key: str):
        return compare(store.get(key), store.quotes(key))

    @app.delete("/api/cases/{key}")
    def delete(key: str):
        browsers.stop_case(key)
        store.delete(key)
        return {"deleted": key}

    return app
