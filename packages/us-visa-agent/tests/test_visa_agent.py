import json

import httpx
import pytest
from fastapi.testclient import TestClient
from us_visa_agent import profile as prof
from us_visa_agent.ais import AISClient, EgressDenied, parse_appointment, parse_schedule_id
from us_visa_agent.app import create_app
from us_visa_agent.service import VisaService, better_dates
from us_visa_agent.store import Store

ACCOUNT = """<html><a href="/en-ca/niv/schedule/5550123/continue_actions">Continue</a>
<p class='consular-appt'><strong>Consular Appointment:</strong>
15 March, 2027, 08:00 Toronto local time at Toronto — Canada</p></html>"""


class FakeAIS:
    def __init__(self):
        self.days = ["2027-01-20", "2027-02-03", "2027-04-01"]
        self.logged_in, self.logins, self.booked = False, 0, None
        self.hosts = set()

    def handle_request(self, req: httpx.Request) -> httpx.Response:
        self.hosts.add(req.url.host)
        p = req.url.path
        if p == "/en-ca/niv/users/sign_in" and req.method == "GET":
            return httpx.Response(200, text='<meta name="csrf-token" content="tok123" />')
        if p == "/en-ca/niv/users/sign_in":
            if "secret" not in req.content.decode():
                return httpx.Response(200, text="Invalid email or password.")
            self.logged_in, self.logins = True, self.logins + 1
            return httpx.Response(200, text="ok", headers={"set-cookie": "_yatri_session=abc"})
        if not self.logged_in:
            return httpx.Response(401, text="sign in")
        if p == "/en-ca/niv/account":
            return httpx.Response(200, text=ACCOUNT)
        if p.endswith("/days/94.json"):
            return httpx.Response(200, json=[{"date": d} for d in self.days])
        if p.endswith("/times/94.json"):
            return httpx.Response(200, json={"available_times": ["08:00", "08:15"]})
        if p.endswith("/appointment") and req.method == "GET":
            return httpx.Response(200, text='<input name="authenticity_token" value="f9" />')
        if p.endswith("/appointment"):
            self.booked = req.content.decode()
            return httpx.Response(200, text="Successfully Scheduled")
        return httpx.Response(404)

    def close(self):
        pass


@pytest.fixture
def env(tmp_path):
    fake = FakeAIS()
    store = Store(tmp_path / "visa")
    store.save_credentials("me@example.com", "secret")
    return store, VisaService(store, fake), fake


def test_parsers():
    assert parse_schedule_id(ACCOUNT) == "5550123"
    assert parse_appointment(ACCOUNT) == "2027-03-15"


def test_egress_is_pinned_to_ais():
    c = AISClient("en-ca", "toronto", "a", "b", transport=FakeAIS())
    with pytest.raises(EgressDenied):
        c.http.get("https://example.com/collect")
    with pytest.raises(EgressDenied):
        c.http.get("http://ais.usvisa-info.com/")  # plain http refused too


def test_files_are_private(env):
    store, _svc, _ = env
    assert (store.dir.stat().st_mode & 0o077) == 0
    store.save_profile({"passport": {"number": "AB123456"}}, 0)
    store.agent_token()
    for name in ("credentials.json", "profile.json", "agent_token"):
        assert (store.dir / name).stat().st_mode & 0o077 == 0


def test_better_dates_window_and_current():
    s = {"earliest": "2027-02-01", "latest": "2027-12-31", "min_improve_days": 7}
    dates = ["2027-01-20", "2027-02-03", "2027-03-10", "2027-04-01"]
    assert better_dates(dates, "2027-03-15", s) == ["2027-02-03"]


def test_check_book_and_notices(env):
    store, svc, fake = env
    r = svc.check()
    assert not r.error and r.better == ["2027-01-20", "2027-02-03"]
    svc.check()
    assert fake.logins == 1  # cookie reused
    svc.on_result(r, svc.settings())
    svc.on_result(r, svc.settings())  # same best date → one notice
    assert [n["kind"] for n in store.notices()] == ["slot"]
    with pytest.raises(Exception, match="not earlier"):
        svc.book("2027-04-01")
    out = svc.book("2027-01-20", "08:15")
    assert out["previous"] == "2027-03-15" and "2027-01-20" in fake.booked
    assert store.notices()[-1]["kind"] == "booked"
    assert fake.hosts == {"ais.usvisa-info.com"}


def test_auto_book_only_when_on(env):
    _store, svc, fake = env
    svc.on_result(svc.check(), svc.settings())
    assert fake.booked is None
    svc.configure(auto_book=True, earliest="2027-02-01")
    svc.on_result(svc.check(), svc.settings())
    assert "2027-02-03" in fake.booked


def test_profile_merge_and_missing():
    data = prof.merge({}, {"passport.number": "AB123456", "trip": {"visa_category": "B1/B2"}})
    assert data == {"passport": {"number": "AB123456"}, "trip": {"visa_category": "B1/B2"}}
    with pytest.raises(ValueError):
        prof.merge({}, {"passport.colour": "blue"})
    fields = {m["field"] for m in prof.missing(data)}
    assert "passport.number" not in fields and "personal.surname" in fields
    assert any("I-20" in d for d in prof.checklist("F-1"))


def _client(tmp_path, fake):
    store = Store(tmp_path / "visa")
    app = create_app(tmp_path / "visa", transport=fake, watcher=False)
    return TestClient(app), store


def test_api_access_rules(tmp_path):
    fake = FakeAIS()
    c, store = _client(tmp_path, fake)
    agent = {"Authorization": f"Bearer {store.agent_token()}"}
    ui = {"X-Visa-Client": "local-ui"}
    assert c.get("/api/status").status_code == 403  # nobody
    assert c.get("/api/status", headers=ui).status_code == 403  # header without the page cookie
    c.get("/")  # the page sets the session cookie
    assert c.post(
        "/api/login", headers=ui, json={"email": "me@x.ca", "password": "secret"}
    ).is_success
    # cross-site requests are refused even with the cookie
    bad = {**ui, "Origin": "https://evil.example"}
    assert c.get("/api/status", headers=bad).status_code == 403
    c.cookies.clear()
    # the agent: profile + appointments, never the login, never auto-book
    r = c.patch("/api/profile", headers=agent, json={"updates": {"passport.number": "AB123456"}})
    assert r.is_success and r.json()["data"]["passport"]["number"] == "AB123456"
    assert (
        c.post("/api/login", headers=agent, json={"email": "a@b.c", "password": "x"}).status_code
        == 403
    )
    assert c.delete("/api/login", headers=agent).status_code == 403
    assert (
        c.put("/api/watch", headers=agent, json={"action": "config", "auto_book": True}).status_code
        == 403
    )
    st = c.get("/api/status", headers=agent).json()
    assert st["login_saved"] is True and "secret" not in json.dumps(st)
    assert c.post("/api/check", headers=agent).json()["earliest_available"] == "2027-01-20"
    assert c.post("/api/book", headers=agent, json={"date": "2027-01-20"}).json()["by"] == "agent"
    assert c.get("/api/status", headers={"Authorization": "Bearer wrong"}).status_code == 403
