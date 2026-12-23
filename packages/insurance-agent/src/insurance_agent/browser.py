"""Approval-gated browser filling of a provider's official quote form.

One run = one visible browser window on one channel. The runner reads the page, proposes
values, and waits. Nothing is typed, chosen or clicked until the user approves that exact
step (values + button). It refuses purchase/payment buttons, stops when the page leaves the
channel's approved hosts, and pauses for CAPTCHA/login so the user can handle them in the
window. Runs, screenshots and page text live in memory only.
"""

import base64
import contextlib
import os
import queue
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from .intake import quote_amounts
from .mapper import CONSENT, FORBIDDEN_BUTTON, advance_button, normalize_label, propose

SNAPSHOT_JS = Path(__file__).with_name("snapshot.js").read_text()
QUOTE_WORDS = (
    "premium",
    "per month",
    "/mo",
    "per year",
    "annual",
    "your quote",
    "your price",
    "estimated",
    "prime",
)
LOGIN_WORDS = ("sign in", "log in", "password", "one-time code", "verification code")


try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
except ImportError:  # optional dependency; runs report playwright_not_installed

    class PlaywrightTimeoutError(Exception):
        pass


def host_allowed(url: str, hosts: list[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in hosts)


class StepConflict(ValueError):
    pass


class Run:
    def __init__(self, case_id, case, provider, answers, on_answers, headless):
        self.id = uuid.uuid4().hex
        self.case_id, self.case, self.provider = case_id, case, provider
        self.hosts = list(provider["hosts"])
        self.answers, self.on_answers, self.headless = answers, on_answers, headless
        self.state, self.step, self.message = "starting", 0, ""
        self.snapshot, self.proposals, self.advance = None, [], None
        self.screenshot, self.capture, self.pending_host = None, None, None
        self.history = []
        self.blocked = None
        self.lock = threading.Lock()
        self.commands = queue.Queue()
        self.thread = threading.Thread(
            target=self._main, name=f"autofill-{self.id[:8]}", daemon=True
        )

    # ---- public view -------------------------------------------------------------------
    def view(self):
        with self.lock:
            snap = self.snapshot or {}
            return {
                "id": self.id,
                "case_id": self.case_id,
                "provider": {k: self.provider[k] for k in ("id", "name", "quote_url")},
                "hosts": self.hosts,
                "state": self.state,
                "step": self.step,
                "message": self.message,
                "url": snap.get("url"),
                "title": snap.get("title"),
                "captcha": snap.get("captcha", False),
                "login": snap.get("login", False),
                "refused": snap.get("refused", False),
                "looks_like_quote": snap.get("looks_like_quote", False),
                "pending_host": self.pending_host,
                "proposals": self.proposals,
                "buttons": [
                    {**b, "forbidden": bool(FORBIDDEN_BUTTON.search(b["text"]))}
                    for b in snap.get("buttons", [])
                ],
                "advance": self.advance,
                "screenshot": self.screenshot,
                "capture": self.capture,
                "history": self.history[-30:],
            }

    def _set(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def _log(self, event, **kw):
        with self.lock:
            self.history.append({"at": datetime.now(UTC).isoformat(), "event": event, **kw})

    # ---- commands from the API ---------------------------------------------------------
    def approve(self, step, values, button):
        with self.lock:
            if self.state != "awaiting_approval":
                raise StepConflict("Run is not waiting for approval")
            if step != self.step:
                raise StepConflict("The page changed; review the new step")
            buttons = {b["id"]: b for b in (self.snapshot or {}).get("buttons", [])}
            fields = {p["field"]: p for p in self.proposals}
        if button is not None:
            target = buttons.get(button)
            if target is None:
                raise ValueError("Unknown button")
            if FORBIDDEN_BUTTON.search(target["text"]):
                raise ValueError("Purchase and payment buttons are never pressed")
            if target["kind"] == "link" and not host_allowed(target["href"], self.hosts):
                raise ValueError("Link leads outside the approved sites")
        for field_id in values:
            if field_id not in fields:
                raise ValueError("Unknown field")
        self._set(state="working", message="")
        self.commands.put(("approve", values, button))

    def refresh(self):
        self.commands.put(("refresh",))

    def allow_host(self, host):
        with self.lock:
            if host != self.pending_host:
                raise ValueError("No such site is waiting for approval")
        self.commands.put(("allow_host", host))

    def capture_page(self):
        self.commands.put(("capture",))

    def stop(self):
        self.commands.put(("stop",))

    # ---- worker thread -----------------------------------------------------------------
    def _main(self):
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import sync_playwright
        except ImportError:
            self._set(state="error", message="playwright_not_installed")
            return
        try:
            with sync_playwright() as pw:
                browser = None
                if (
                    not self.headless
                    and os.environ.get("INSURANCE_AGENT_BROWSER", "chrome") == "chrome"
                ):
                    try:
                        browser = pw.chromium.launch(channel="chrome", headless=False)
                    except PlaywrightError:  # Chrome not installed: use bundled Chromium
                        browser = None
                if browser is None:
                    browser = pw.chromium.launch(headless=self.headless)
                context = browser.new_context(
                    locale="en-CA", viewport={"width": 1280, "height": 900}
                )
                context.route("**/*", self._guard)
                page = context.new_page()
                try:
                    page.goto(
                        self.provider["quote_url"], wait_until="domcontentloaded", timeout=45000
                    )
                    self._settle(page)
                    self._observe(page)
                    self._loop(page)
                finally:
                    browser.close()
        except Exception as exc:  # noqa: BLE001 - reported to the user, run ends
            self._set(state="error", message=f"{type(exc).__name__}: {str(exc)[:300]}")

    def _guard(self, route):
        """Abort top-level navigations to sites the user has not approved."""
        request = route.request
        if (
            request.is_navigation_request()
            and request.frame.parent_frame is None
            and not host_allowed(request.url, self.hosts)
        ):
            self.blocked = (urlsplit(request.url).hostname or "").lower()
            self._log("navigation_blocked", host=self.blocked)
            route.abort()
            return
        route.continue_()

    def _loop(self, page):
        while True:
            try:
                command = self.commands.get(timeout=1)
            except queue.Empty:
                if page.is_closed():
                    self._set(state="stopped", message="browser_closed")
                    return
                continue
            kind = command[0]
            if kind == "stop":
                self._log("stopped")
                self._set(state="stopped", message="")
                return
            if kind == "approve":
                self._apply(page, command[1], command[2])
            elif kind == "allow_host":
                with self.lock:
                    self.hosts.append(command[1])
                    self.pending_host = None
                self._log("host_allowed", host=command[1])
            elif kind == "capture":
                self._capture(page)
                continue
            self._settle(page)
            self._observe(page)

    def _settle(self, page):
        with contextlib.suppress(PlaywrightTimeoutError):
            page.wait_for_load_state("networkidle", timeout=8000)
        page.wait_for_timeout(600)

    def _observe(self, page):
        snap = page.evaluate(SNAPSHOT_JS)
        for _ in range(3):  # single-page apps often render after network idle
            if snap["fields"] or snap.get("refused"):
                break
            page.wait_for_timeout(2000)
            snap = page.evaluate(SNAPSHOT_JS)
        text = snap["text"].lower()
        snap["looks_like_quote"] = "$" in text and any(w in text for w in QUOTE_WORDS)
        snap["login"] = any(w in text for w in LOGIN_WORDS) and any(
            f["kind"] == "password" for f in snap["fields"]
        )
        shot = base64.b64encode(page.screenshot(type="jpeg", quality=60)).decode()
        offsite = not host_allowed(snap["url"], self.hosts)
        blocked, self.blocked = self.blocked, None
        with self.lock:
            self.step += 1
            self.snapshot = snap
            self.screenshot = shot
            if offsite or blocked:
                self.pending_host = blocked or (urlsplit(snap["url"]).hostname or "").lower()
                self.proposals, self.advance = [], None
                self.state = "blocked_offsite"
                return
        proposals = propose(snap, self.case, self.answers)
        with self.lock:
            self.proposals = proposals
            self.advance = advance_button(snap)
            self.state = "awaiting_approval"
        self._log("page", url=snap["url"], fields=len(snap["fields"]))

    def _apply(self, page, values, button):
        labels = {p["field"]: p for p in self.proposals}
        remembered = {}
        filled = []
        for field_id, value in values.items():
            p = labels[field_id]
            loc = page.locator(f'[data-ia-id="{field_id}"]').first
            try:
                self._fill(page, loc, p, value)
            except Exception as exc:  # noqa: BLE001 - surface which field failed
                self._log("fill_failed", label=p["label"], error=type(exc).__name__)
                self._set(message=f"Could not fill: {p['label']}")
                return
            filled.append(p["label"])
            if (
                p["source"] in ("ask", "remembered")
                and not CONSENT.search(p["label"])
                and p["kind"] != "listbox"
                and value not in (None, "")
            ):
                remembered[normalize_label(p["label"])] = value
        if remembered:
            self.answers.update(remembered)
            self.on_answers(remembered)
        self._log("filled", fields=filled)
        if button:
            target = next(b for b in self.snapshot["buttons"] if b["id"] == button)
            page.locator(f'[data-ia-id="{button}"]').first.click(timeout=10000)
            self._log("clicked", button=target["text"])

    def _fill(self, page, loc, proposal, value):
        kind = proposal["kind"]
        if kind in ("radio", "listbox"):
            option = next(o for o in proposal["options"] if o["label"] == value)
            target = page.locator(f'[data-ia-id="{option["id"]}"]').first
            if target.is_visible():
                target.click(timeout=10000)
            else:
                target.check(force=True, timeout=10000)
        elif kind == "select":
            loc.select_option(label=value, timeout=10000)
        elif kind in ("checkbox", "switch"):
            want = value is True or value == "true"
            if loc.is_visible():
                loc.set_checked(want, timeout=10000)
            else:
                loc.set_checked(want, force=True, timeout=10000)
        elif kind == "dropdown":
            loc.click(timeout=10000)
            page.wait_for_timeout(400)
            options = page.locator("[role=option]:visible")
            wanted = str(value).strip().lower()
            texts = [t.strip().lower() for t in options.all_inner_texts()]
            index = next((i for i, t in enumerate(texts) if t == wanted), None)
            if index is None:
                index = next((i for i, t in enumerate(texts) if t.startswith(wanted)), None)
            if index is None:
                page.keyboard.press("Escape")
                raise ValueError("option_not_found")
            options.nth(index).click(timeout=10000)
        elif kind == "combobox":
            loc.click(timeout=10000)
            loc.fill(str(value), timeout=10000)
        else:
            loc.fill(str(value), timeout=10000)
        page.wait_for_timeout(250)

    def _capture(self, page):
        text = page.evaluate("() => (document.querySelector('main')||document.body).innerText")[
            :20000
        ]
        image = base64.b64encode(page.screenshot(type="png", full_page=True)).decode()
        self._set(
            capture={
                "url": page.url,
                "text": text,
                "amounts": quote_amounts(text),
                "screenshot": image,
                "at": datetime.now(UTC).isoformat(),
            }
        )
        self._log("captured", url=page.url)


class BrowserManager:
    def __init__(self, store, headless=None):
        self.store = store
        self.headless = (
            headless if headless is not None else os.environ.get("INSURANCE_AGENT_HEADLESS") == "1"
        )
        self.runs: dict[str, Run] = {}

    def start(self, case_id, provider, handoff):
        if not provider.get("quote_url"):
            raise ValueError("This channel has no online quote form to fill")
        active = [r for r in self.runs.values() if r.state not in ("stopped", "error")]
        if len(active) >= 2:
            raise ValueError("Stop a running autofill first")
        case = self.store.get(case_id)
        answers = self.store.answers(case_id)
        run = Run(
            case_id,
            case,
            provider,
            answers,
            lambda new: self.store.save_answers(case_id, new),
            self.headless,
        )
        run.handoff_id = handoff["id"]
        self.runs[run.id] = run
        run.thread.start()
        return run

    def get(self, run_id) -> Run:
        run = self.runs.get(run_id)
        if run is None:
            raise KeyError(run_id)
        return run

    def stop_case(self, case_id):
        for run in self.runs.values():
            if run.case_id == case_id:
                run.stop()
