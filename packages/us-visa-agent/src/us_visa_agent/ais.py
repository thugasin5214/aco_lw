"""AIS (ais.usvisa-info.com) client: sign in, find the schedule, list days / times, reschedule.

Egress is pinned: every request goes through `PinnedTransport`, which refuses any host other than
AIS_HOST, so this package cannot send the profile or the login anywhere else even by mistake
(redirects included).
"""

from __future__ import annotations

import re
from datetime import date

import httpx

AIS_HOST = "ais.usvisa-info.com"
BASE = f"https://{AIS_HOST}"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
# AIS consular facility ids (community-documented values; checked against AIS only for Toronto's
# sign-in flow so far)
FACILITIES: dict[str, dict[str, int]] = {
    "en-ca": {
        "calgary": 89,
        "halifax": 90,
        "montreal": 91,
        "ottawa": 92,
        "quebec": 93,
        "toronto": 94,
        "vancouver": 95,
    },
}
MONTHS = {
    m: i + 1
    for i, m in enumerate(
        [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ]
    )
}


class VisaError(Exception):
    pass


class AuthError(VisaError):
    pass


class EgressDenied(VisaError):
    pass


class PinnedTransport(httpx.BaseTransport):
    """Only AIS over HTTPS; anything else is refused before a socket opens."""

    def __init__(self, inner: httpx.BaseTransport | None = None):
        self.inner = inner or httpx.HTTPTransport(retries=1)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.scheme != "https" or request.url.host != AIS_HOST:
            raise EgressDenied(f"refused outbound request to {request.url.host}")
        return self.inner.handle_request(request)

    def close(self) -> None:
        self.inner.close()


def facility_id(country: str, facility: str | int) -> int:
    f = str(facility).strip().lower()
    if f.isdigit():
        return int(f)
    ids = FACILITIES.get(country, {})
    if f not in ids:
        raise VisaError(f"unknown facility {facility!r} for {country}: {', '.join(ids)}")
    return ids[f]


def facility_name(country: str, facility: str | int) -> str:
    fid = facility_id(country, facility)
    for name, i in FACILITIES.get(country, {}).items():
        if i == fid:
            return name.title()
    return str(fid)


def parse_appointment(html: str) -> str | None:
    """Current consular appointment on the account / group page as YYYY-MM-DD (None if none)."""
    m = re.search(r"consular-appt.*?(\d{1,2})\s+([A-Za-z]+),?\s+(\d{4})", html, re.DOTALL)
    if not m or m.group(2).lower() not in MONTHS:
        return None
    return date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1))).isoformat()


def parse_schedule_id(html: str) -> str | None:
    m = re.search(r"/schedule/(\d+)/(?:continue_actions|appointment)", html)
    return m.group(1) if m else None


def csrf(html: str) -> str:
    m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html) or re.search(
        r'name="authenticity_token"[^>]*value="([^"]+)"', html
    )
    if not m:
        raise VisaError("no CSRF token on the page (AIS layout changed or blocked)")
    return m.group(1)


class AISClient:
    def __init__(
        self,
        country: str,
        facility: str | int,
        email: str,
        password: str,
        cookies: dict | None = None,
        schedule_id: str = "",
        transport: httpx.BaseTransport | None = None,
    ):
        self.country, self.facility = country, facility
        self._email, self._password = email, password
        self.http = httpx.Client(
            base_url=BASE,
            timeout=30,
            follow_redirects=True,
            headers={"User-Agent": UA},
            transport=PinnedTransport(transport),
            cookies=cookies or {},
        )
        self.schedule_id = schedule_id
        self.current: str | None = None

    @property
    def root(self) -> str:
        return f"/{self.country}/niv"

    @property
    def fid(self) -> int:
        return facility_id(self.country, self.facility)

    def cookies(self) -> dict:
        return {c.name: c.value for c in self.http.cookies.jar}

    def close(self) -> None:
        self.http.close()

    def login(self) -> None:
        if not (self._email and self._password):
            raise AuthError("no AIS login saved: enter it on the plugin page")
        page = self.http.get(f"{self.root}/users/sign_in")
        page.raise_for_status()
        token = csrf(page.text)
        r = self.http.post(
            f"{self.root}/users/sign_in",
            data={
                "utf8": "✓",
                "user[email]": self._email,
                "user[password]": self._password,
                "policy_confirmed": "1",
                "commit": "Sign In",
            },
            headers={
                "X-CSRF-Token": token,
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "*/*;q=0.5, text/javascript, application/javascript",
                "Referer": f"{BASE}{self.root}/users/sign_in",
            },
        )
        if r.status_code >= 400 or "Invalid email or password" in r.text:
            raise AuthError(f"AIS login failed (HTTP {r.status_code})")

    @staticmethod
    def _signed_out(r: httpx.Response) -> bool:
        return r.status_code == 401 or "/users/sign_in" in str(r.url)

    def _get(self, url: str, **kw) -> httpx.Response:
        r = self.http.get(url, **kw)
        if self._signed_out(r):
            self.login()
            r = self.http.get(url, **kw)
        if r.status_code == 429:
            raise VisaError("AIS rate limit (HTTP 429)")
        r.raise_for_status()
        if self._signed_out(r):
            raise AuthError("still signed out after login")
        return r

    def account(self) -> dict:
        r = self._get(f"{self.root}/account")
        self.schedule_id = self.schedule_id or parse_schedule_id(r.text) or ""
        if not self.schedule_id:
            raise VisaError(
                "no schedule on the AIS account yet: create the applicant profile and pay the "
                "MRV fee on AIS first"
            )
        self.current = parse_appointment(r.text)
        return {"schedule_id": self.schedule_id, "current": self.current}

    def _json(self, path: str, params: dict):
        if not self.schedule_id:
            self.account()
        r = self._get(
            f"{self.root}/schedule/{self.schedule_id}/appointment/{path}",
            params=params,
            headers={
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"{BASE}{self.root}/schedule/{self.schedule_id}/appointment",
            },
        )
        try:
            return r.json()
        except ValueError as e:
            raise VisaError("AIS returned a page instead of JSON (signed out or blocked)") from e

    def days(self) -> list[str]:
        data = self._json(f"days/{self.fid}.json", {"appointments[expedite]": "false"})
        return sorted(d["date"] for d in data or [] if isinstance(d, dict) and d.get("date"))

    def times(self, day: str) -> list[str]:
        data = self._json(
            f"times/{self.fid}.json", {"date": day, "appointments[expedite]": "false"}
        )
        return list((data or {}).get("available_times") or [])

    def reschedule(self, day: str, at: str) -> dict:
        if not self.schedule_id:
            self.account()
        url = f"{self.root}/schedule/{self.schedule_id}/appointment"
        token = csrf(self._get(url).text)
        r = self.http.post(
            url,
            data={
                "utf8": "✓",
                "authenticity_token": token,
                "confirmed_limit_message": "1",
                "use_consulate_appointment_capacity": "true",
                "appointments[consulate_appointment][facility_id]": str(self.fid),
                "appointments[consulate_appointment][date]": day,
                "appointments[consulate_appointment][time]": at,
            },
            headers={"Referer": f"{BASE}{url}"},
        )
        if r.status_code >= 400 or "Successfully Scheduled" not in r.text:
            raise VisaError(f"reschedule to {day} {at} not confirmed by AIS (HTTP {r.status_code})")
        self.current = day
        return {"booked": True, "date": day, "time": at}
