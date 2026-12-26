"""Private local files (directory 0700, files 0600).

- profile.json       applicant answers for the DS-160 / AIS, with a revision number
- credentials.json   the AIS login — read only by this process, never returned by any API
- session.json       AIS cookies (reused so the watcher does not log in every check)
- state.json         refresher settings and the last check
- notices.jsonl      "earlier slot found" / "booked" events for the UI and for aco to relay
- checks.jsonl       every check (dates only)
- agent_token        bearer token for aco's local agent (limited API, see app.py)
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import threading
from pathlib import Path

DEFAULT_DIR = Path.home() / ".local/share/us-visa-agent"


class Store:
    def __init__(self, directory: Path | None = None):
        self.dir = Path(directory or DEFAULT_DIR)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.dir, 0o700)
        self._lock = threading.Lock()

    # ---- primitives ----
    def _write(self, name: str, text: str) -> None:
        path = self.dir / name
        tmp = path.with_suffix(path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        tmp.replace(path)

    def _read_json(self, name: str, default):
        with contextlib.suppress(OSError, ValueError):
            return json.loads((self.dir / name).read_text())
        return default

    def _append(self, name: str, row: dict) -> None:
        path = self.dir / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # ---- profile ----
    def profile(self) -> dict:
        return self._read_json("profile.json", {"revision": 0, "data": {}})

    def save_profile(self, data: dict, revision: int | None) -> dict:
        with self._lock:
            cur = self.profile()
            if revision is not None and revision != cur["revision"]:
                raise ValueError(
                    f"profile changed meanwhile (revision {cur['revision']}, you had {revision})"
                )
            new = {"revision": cur["revision"] + 1, "data": data}
            self._write("profile.json", json.dumps(new, ensure_ascii=False, indent=1))
            return new

    # ---- credentials / session ----
    def credentials(self) -> tuple[str, str]:
        d = self._read_json("credentials.json", {})
        return d.get("email", ""), d.get("password", "")

    def has_credentials(self) -> bool:
        return all(self.credentials())

    def save_credentials(self, email: str, password: str) -> None:
        self._write("credentials.json", json.dumps({"email": email, "password": password}))
        (self.dir / "session.json").unlink(missing_ok=True)

    def forget_credentials(self) -> None:
        for name in ("credentials.json", "session.json"):
            (self.dir / name).unlink(missing_ok=True)

    def cookies(self) -> dict:
        return self._read_json("session.json", {})

    def save_cookies(self, cookies: dict) -> None:
        self._write("session.json", json.dumps(cookies))

    # ---- state ----
    def state(self) -> dict:
        return self._read_json("state.json", {})

    def update_state(self, **kv) -> dict:
        with self._lock:
            st = {**self.state(), **kv}
            self._write("state.json", json.dumps(st, ensure_ascii=False, indent=1))
            return st

    # ---- logs ----
    def log_check(self, row: dict) -> None:
        self._append("checks.jsonl", row)

    def add_notice(self, row: dict) -> dict:
        with self._lock:
            n = int(self.state().get("notice_seq") or 0) + 1
            st = {**self.state(), "notice_seq": n}
            self._write("state.json", json.dumps(st, ensure_ascii=False, indent=1))
        row = {"id": n, **row}
        self._append("notices.jsonl", row)
        return row

    def notices(self, after: int = 0, limit: int = 50) -> list[dict]:
        path = self.dir / "notices.jsonl"
        if not path.exists():
            return []
        rows = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
        return [r for r in rows if r["id"] > after][-limit:]

    # ---- agent token ----
    def agent_token(self) -> str:
        path = self.dir / "agent_token"
        if not path.exists():
            self._write("agent_token", secrets.token_urlsafe(32))
        return path.read_text().strip()
