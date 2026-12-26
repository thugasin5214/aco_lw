"""aco ↔ the US visa plugin (packages/us-visa-agent) over its loopback API.

The plugin owns the applicant profile, the AIS login and the refresher; aco only calls it:
- agent tools (agent.py `visa_tools`) read / fill the profile, check, watch, and book after the
  user's approval;
- the daemon relays the plugin's notices (an earlier slot, a booking) to the console and Telegram.

The plugin's agent token is read here, in-process only (like the FreeVideo token): never printed,
never handed to the LLM. The base URL is fixed to loopback; nothing here talks to the internet.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("aco_lw.visa")

DEFAULT_DIR = Path.home() / ".local/share/us-visa-agent"


class VisaPluginError(Exception):
    pass


class VisaPlugin:
    def __init__(self, cfg, transport: httpx.BaseTransport | None = None):
        from .plugins import US_VISA

        conf = dict(getattr(cfg, "visa", None) or {})
        self.dir = Path(conf.get("data_dir") or DEFAULT_DIR).expanduser()
        self.base = US_VISA.ui_url.rstrip("/")
        host = urlsplit(self.base).hostname
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("the visa plugin must run on loopback")
        self.transport = transport
        self.state_path = Path(cfg.data_dir) / "visa_relay.json"

    def _token(self) -> str:
        p = self.dir / "agent_token"
        try:
            return p.read_text().strip()
        except OSError as e:
            raise VisaPluginError(
                "the US Visa plugin is not set up: enable the 美签助手 / US Visa tab under "
                "Plugins (it starts the plugin service)"
            ) from e

    def call(self, method: str, path: str, **kw) -> dict:
        try:
            with httpx.Client(
                base_url=self.base, timeout=kw.pop("timeout", 60), transport=self.transport
            ) as c:
                r = c.request(
                    method,
                    f"/api/{path}",
                    headers={"Authorization": f"Bearer {self._token()}"},
                    **kw,
                )
        except httpx.HTTPError as e:
            raise VisaPluginError(
                f"US Visa plugin not reachable at {self.base} ({type(e).__name__}); enable the "
                "plugin tab or start its service"
            ) from e
        try:
            body = r.json()
        except ValueError:
            body = {"error": r.text[:300]}
        if r.status_code >= 400:
            raise VisaPluginError(body.get("error") or f"HTTP {r.status_code}")
        return body

    # ---- API ----
    def profile(self) -> dict:
        return self.call("GET", "profile")

    def update_profile(self, updates: dict, revision: int | None = None) -> dict:
        return self.call("PATCH", "profile", json={"updates": updates, "revision": revision})

    def form(self) -> dict:
        return self.call("GET", "form")

    def checklist(self, category: str = "", lang: str = "en") -> dict:
        return self.call("GET", "checklist", params={"category": category, "lang": lang})

    def status(self) -> dict:
        return self.call("GET", "status")

    def check(self) -> dict:
        return self.call("POST", "check", timeout=120)

    def watch(self, action: str, **conf) -> dict:
        conf.pop("auto_book", None)  # only the plugin page may switch auto-booking
        return self.call("PUT", "watch", json={"action": action, **conf})

    def book(self, day: str, at: str | None = None) -> dict:
        return self.call("POST", "book", json={"date": day, "time": at}, timeout=120)

    def notices(self, after: int) -> list[dict]:
        return self.call("GET", "notices", params={"after": after})["notices"]

    # ---- relay of notices to the console / Telegram ----
    def _seen(self) -> int:
        import json

        try:
            return int(json.loads(self.state_path.read_text()).get("after", 0))
        except (OSError, ValueError):
            return -1  # first run: skip the backlog

    def _mark(self, after: int) -> None:
        import json

        self.state_path.write_text(json.dumps({"after": after}))

    def relay_loop(
        self,
        stop: threading.Event,
        notify: Callable[[dict], None],
        enabled: Callable[[], bool],
        every_s: float = 30,
    ) -> None:
        while not stop.wait(every_s):
            if not enabled():
                continue
            try:
                seen = self._seen()
                rows = self.notices(max(seen, 0))
                if seen < 0:  # first contact: start after what is already there
                    self._mark(rows[-1]["id"] if rows else 0)
                    continue
                for row in rows:
                    notify(row)
                    self._mark(row["id"])
            except VisaPluginError as e:
                log.debug("visa relay: %s", e)
            except Exception:
                log.warning("visa relay failed", exc_info=True)
