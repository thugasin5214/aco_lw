"""Private local SQLite case store; quote replacement and updates are transactional."""

import json
import os
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

from .models import CaseInput, Quote


class Store:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = directory / "insurance.sqlite3"
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS draft (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT, revision INTEGER NOT NULL)"
            )
            db.execute("CREATE TABLE IF NOT EXISTS cases (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS quotes (case_id TEXT, id TEXT, body TEXT, "
                "PRIMARY KEY(case_id,id))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS answers (case_id TEXT, label TEXT, value TEXT, "
                "PRIMARY KEY(case_id,label))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS handoffs (id TEXT PRIMARY KEY, case_id TEXT, "
                "body TEXT NOT NULL)"
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def get_draft(self):
        with self.connect() as db:
            row = db.execute("SELECT body,revision FROM draft WHERE id=1").fetchone()
        return {"draft": json.loads(row[0]) if row else None, "revision": row[1] if row else 0}

    def save_draft(self, body: dict, revision: int):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM draft WHERE id=1").fetchone()
            previous = row[0] if row else 0
            if revision != previous:
                raise ValueError("draft_conflict")
            db.execute(
                "INSERT INTO draft VALUES (1,?,?) ON CONFLICT(id) DO UPDATE "
                "SET body=excluded.body,revision=excluded.revision",
                (json.dumps(body), previous + 1),
            )
        return {"revision": previous + 1}

    def create(self, case: CaseInput):
        key = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO cases VALUES (?,?)", (key, case.model_dump_json()))
        return key

    def get(self, key):
        with self.connect() as db:
            row = db.execute("SELECT body FROM cases WHERE id=?", (key,)).fetchone()
        if row is None:
            raise KeyError(key)
        return CaseInput.model_validate_json(row[0])

    def quotes(self, key):
        self.get(key)
        with self.connect() as db:
            rows = db.execute("SELECT body FROM quotes WHERE case_id=? ORDER BY id", (key,))
            return [Quote.model_validate_json(r[0]) for r in rows]

    def add_quote(self, key, quote: Quote):
        case = self.get(key)
        if quote.profile_revision != case.profile.revision():
            raise ValueError("Quote belongs to another profile revision")
        with self.connect() as db:
            db.execute(
                "INSERT INTO quotes VALUES (?,?,?) ON CONFLICT(case_id,id) "
                "DO UPDATE SET body=excluded.body",
                (key, quote.id, quote.model_dump_json()),
            )

    def handoff(self, key, provider, revision):
        case = self.get(key)
        if case.synthetic:
            raise ValueError("Synthetic cases cannot be handed to real providers")
        if revision != case.profile.revision():
            raise ValueError("Profile revision changed")
        from .providers import PROVIDERS, plan

        target = next((p for p in PROVIDERS if p["id"] == provider), None)
        if target is None:
            raise ValueError("Unknown provider")
        if plan(case)["missing_sections"]:
            raise ValueError("Complete missing profile sections first")
        handoff = {
            "id": uuid.uuid4().hex,
            "provider": target,
            "case_id": key,
            "profile_revision": revision,
            "state": "waiting_browser",
            "created_at": datetime.now(UTC).isoformat(),
            "scope": "quote_only",
            "case": case.model_dump(mode="json"),
            "instructions": [
                "Use only the approved provider's quote flow.",
                "Ask for unknown facts; never invent answers.",
                "Pause for CAPTCHA, login or new consent/recipient.",
                "Do not bind, pay, cancel or submit marketing leads.",
                "Save quote evidence and actual coverage; import using the API.",
            ],
        }
        with self.connect() as db:
            db.execute(
                "INSERT INTO handoffs VALUES (?,?,?)", (handoff["id"], key, json.dumps(handoff))
            )
        return handoff

    def answers(self, key):
        """Answers the user gave to provider questions, reused across channels."""
        self.get(key)
        with self.connect() as db:
            rows = db.execute("SELECT label,value FROM answers WHERE case_id=?", (key,))
            return {label: json.loads(value) for label, value in rows}

    def save_answers(self, key, answers: dict):
        with self.connect() as db:
            db.executemany(
                "INSERT INTO answers VALUES (?,?,?) ON CONFLICT(case_id,label) "
                "DO UPDATE SET value=excluded.value",
                [(key, label, json.dumps(value)) for label, value in answers.items()],
            )

    def clear_answers(self, key):
        with self.connect() as db:
            db.execute("DELETE FROM answers WHERE case_id=?", (key,))

    def delete(self, key):
        self.get(key)
        with self.connect() as db:
            db.execute("DELETE FROM answers WHERE case_id=?", (key,))
            db.execute("DELETE FROM quotes WHERE case_id=?", (key,))
            db.execute("DELETE FROM handoffs WHERE case_id=?", (key,))
            db.execute("DELETE FROM cases WHERE id=?", (key,))
