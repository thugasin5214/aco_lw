"""Appointment refresher: one check, the background watcher, and rescheduling.

- Checks at most every MIN_INTERVAL_S (default 10 min ± 20 %), backs off on errors up to 1 h and
  stops on a login failure: AIS locks accounts that poll too often or fail logins repeatedly.
- Reschedules only when asked (the UI button, or aco after the user approved), or by itself when
  the user switched `auto_book` on and the slot is inside the window.
- Notices (an earlier slot, a booking, a stop) go to notices.jsonl; the UI and aco read them.
"""

from __future__ import annotations

import logging
import random
import threading
from dataclasses import dataclass, field
from datetime import date, datetime

import httpx

from .ais import AISClient, VisaError, facility_id, facility_name
from .store import Store

log = logging.getLogger("us_visa_agent")

MIN_INTERVAL_S = 180
DEFAULT_INTERVAL_S = 600
MAX_BACKOFF_S = 3600
SETTINGS = {
    "country": "en-ca",
    "facility": "toronto",
    "earliest": "",
    "latest": "",
    "interval_s": DEFAULT_INTERVAL_S,
    "min_improve_days": 1,
    "auto_book": False,
}


@dataclass
class CheckResult:
    at: str
    facility: str
    current: str | None
    dates: list[str] = field(default_factory=list)
    better: list[str] = field(default_factory=list)
    times: list[str] = field(default_factory=list)
    error: str = ""

    def as_dict(self) -> dict:
        return {
            "at": self.at,
            "facility": self.facility,
            "current_appointment": self.current,
            "earliest_available": self.dates[0] if self.dates else None,
            "available_dates": self.dates[:15],
            "better_dates": self.better[:10],
            "times_for_best": self.times,
            **({"error": self.error} if self.error else {}),
        }


def better_dates(dates: list[str], current: str | None, s: dict) -> list[str]:
    lo = date.fromisoformat(s["earliest"]) if s.get("earliest") else None
    hi = date.fromisoformat(s["latest"]) if s.get("latest") else None
    cur = date.fromisoformat(current) if current else None
    out = []
    for ds in dates:
        d = date.fromisoformat(ds)
        if (lo and d < lo) or (hi and d > hi):
            continue
        if cur and (cur - d).days < max(int(s.get("min_improve_days") or 1), 1):
            continue
        out.append(ds)
    return out


class VisaService:
    def __init__(self, store: Store, transport: httpx.BaseTransport | None = None):
        self.store, self.transport = store, transport
        self._lock = threading.Lock()
        self.wake = threading.Event()

    # ---- settings ----
    def settings(self) -> dict:
        s = {**SETTINGS, **(self.store.state().get("settings") or {})}
        s["interval_s"] = max(int(s["interval_s"]), MIN_INTERVAL_S)
        return s

    def configure(self, **kv) -> dict:
        bad = set(kv) - set(SETTINGS)
        if bad:
            raise ValueError(f"cannot set {', '.join(sorted(bad))}")
        for k in ("earliest", "latest"):
            if kv.get(k):
                date.fromisoformat(kv[k])
        if "interval_s" in kv:
            kv["interval_s"] = max(int(kv["interval_s"]), MIN_INTERVAL_S)
        s = {**(self.store.state().get("settings") or {}), **kv}
        facility_id(s.get("country", "en-ca"), s.get("facility", "toronto"))  # validates
        self.store.update_state(settings=s)
        self.wake.set()
        return self.settings()

    def set_watching(self, on: bool) -> None:
        self.store.update_state(watching=bool(on), backoff_s=0)
        self.wake.set()

    def status(self) -> dict:
        s, st = self.settings(), self.store.state()
        return {
            "watching": bool(st.get("watching")),
            "facility": facility_name(s["country"], s["facility"]),
            "settings": s,
            "login_saved": self.store.has_credentials(),
            "current_appointment": st.get("current"),
            "last_check": st.get("last_check"),
            "booked": (st.get("booked") or [])[-3:],
        }

    # ---- AIS ----
    def _client(self) -> AISClient:
        s, st = self.settings(), self.store.state()
        email, pw = self.store.credentials()
        return AISClient(
            s["country"],
            s["facility"],
            email,
            pw,
            cookies=self.store.cookies(),
            schedule_id=st.get("schedule_id", ""),
            transport=self.transport,
        )

    def check(self) -> CheckResult:
        s = self.settings()
        res = CheckResult(
            datetime.now().isoformat(timespec="seconds"),
            facility_name(s["country"], s["facility"]),
            None,
        )
        with self._lock:
            c = self._client()
            try:
                acct = c.account()
                res.current = acct["current"]
                res.dates = c.days()
                res.better = better_dates(res.dates, res.current, s)
                if res.better:
                    res.times = c.times(res.better[0])
                self.store.update_state(schedule_id=acct["schedule_id"], current=res.current)
            except (VisaError, httpx.HTTPError) as e:
                res.error = f"{type(e).__name__}: {e}"
            finally:
                self.store.save_cookies(c.cookies())
                c.close()
        self.store.log_check(res.as_dict())
        self.store.update_state(last_check=res.as_dict())
        return res

    def book(self, day: str, at: str | None = None, by: str = "user") -> dict:
        date.fromisoformat(day)
        with self._lock:
            c = self._client()
            try:
                acct = c.account()
                if acct["current"] and day >= acct["current"]:
                    raise VisaError(
                        f"{day} is not earlier than the current appointment {acct['current']}"
                    )
                if day not in c.days():
                    raise VisaError(f"{day} is no longer available")
                times = c.times(day)
                if not times or (at and at not in times):
                    raise VisaError(f"time {at or '(any)'} on {day} is no longer available")
                out = c.reschedule(day, at or times[0])
            finally:
                self.store.save_cookies(c.cookies())
                c.close()
        s = self.settings()
        out.update(
            previous=acct["current"],
            facility=facility_name(s["country"], s["facility"]),
            by=by,
            at=datetime.now().isoformat(timespec="seconds"),
        )
        booked = [*(self.store.state().get("booked") or []), out]
        self.store.update_state(current=day, booked=booked)
        self.store.add_notice({"kind": "booked", **out})
        return out

    # ---- watcher ----
    def watch_loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            st, s = self.store.state(), self.settings()
            if not st.get("watching"):
                self.wake.wait(30)
                self.wake.clear()
                continue
            res = self.check()
            delay = s["interval_s"] * random.uniform(0.8, 1.2)
            if res.error:
                back = min(max(int(st.get("backoff_s") or 0) * 2, s["interval_s"]), MAX_BACKOFF_S)
                self.store.update_state(backoff_s=back)
                delay = back
                log.warning("check failed (%s); next in %ds", res.error, back)
                if res.error.startswith("AuthError"):  # don't lock the account with retries
                    self.set_watching(False)
                    self.store.add_notice({"kind": "stopped", "reason": res.error})
            else:
                self.store.update_state(backoff_s=0)
                self.on_result(res, s)
            self.wake.clear()
            if stop.is_set() or self.wake.wait(delay):
                self.wake.clear()

    def on_result(self, res: CheckResult, s: dict) -> None:
        if not res.better:
            return
        if s.get("auto_book") and res.times:
            try:
                self.book(res.better[0], res.times[0], by="auto")
                self.store.update_state(last_notified=res.better[0])
                return
            except (VisaError, httpx.HTTPError) as e:
                res.error = f"auto-book failed: {e}"
        if res.better[0] != self.store.state().get("last_notified"):
            self.store.update_state(last_notified=res.better[0])
            self.store.add_notice(
                {
                    "kind": "slot",
                    "facility": res.facility,
                    "date": res.better[0],
                    "times": res.times,
                    "more": res.better[1:6],
                    "current": res.current,
                    **({"error": res.error} if res.error else {}),
                }
            )
