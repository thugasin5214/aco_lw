"""Tab plugins are declarative external UIs, never executable Python or shell packages."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: int = Field(default=1, ge=1, le=1)
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{1,63}$")
    version: str = Field(min_length=1, max_length=40)
    name: dict[str, str]
    ui_url: str
    description: dict[str, str] = Field(default_factory=dict)
    permissions: list[str] = Field(default_factory=lambda: ["external_ui"])

    @field_validator("name")
    @classmethod
    def names(cls, value):
        if not value.get("en") or any(len(v) > 100 for v in value.values()):
            raise ValueError("An English name is required; names are limited to 100 characters")
        return value

    @field_validator("permissions")
    @classmethod
    def permissions_only_ui(cls, value):
        if value != ["external_ui"]:
            raise ValueError("Only external_ui permission is supported in schema v1")
        return value

    @field_validator("ui_url")
    @classmethod
    def safe_url(cls, value):
        url = urlsplit(value)
        if url.username or url.password or url.query or url.fragment or not url.hostname:
            raise ValueError("UI URL must not contain credentials, query or fragment")
        if url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"):
            pass
        elif url.scheme != "https":
            raise ValueError("Use HTTPS or loopback HTTP")
        _ = url.port  # Validate invalid/out-of-range ports too.
        return value


INSURANCE = Manifest(
    id="ontario-insurance",
    version="0.1.0",
    name={"en": "Insurance", "zh": "保险助手"},
    description={
        "en": "Standalone Ontario auto/home shopping. Live adapters pending.",
        "zh": "独立安省车房险助手；真实网站自动询价尚未接通。",
    },
    ui_url="http://127.0.0.1:8791/",
)


class PluginRegistry:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "plugins.sqlite3"
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS plugins "
                "(id TEXT PRIMARY KEY, manifest TEXT NOT NULL, enabled INTEGER NOT NULL)"
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def list(self):
        with self.connect() as db:
            return [
                {"manifest": json.loads(body), "enabled": bool(enabled)}
                for body, enabled in db.execute("SELECT manifest,enabled FROM plugins ORDER BY id")
            ]

    def install(self, manifest: Manifest):
        with self.connect() as db:
            try:
                db.execute(
                    "INSERT INTO plugins VALUES (?,?,0)", (manifest.id, manifest.model_dump_json())
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    "Plugin already installed; uninstall before replacing its manifest"
                ) from exc

    def enable(self, key: str, enabled: bool):
        with self.connect() as db:
            if not db.execute("UPDATE plugins SET enabled=? WHERE id=?", (enabled, key)).rowcount:
                raise KeyError(key)

    def uninstall(self, key: str):
        with self.connect() as db:
            if not db.execute("DELETE FROM plugins WHERE id=?", (key,)).rowcount:
                raise KeyError(key)


def router(directory: Path):
    registry = PluginRegistry(directory)
    routes = APIRouter(prefix="/api/plugins")

    @routes.get("")
    def list_plugins():
        return {"installed": registry.list(), "catalog": [INSURANCE.model_dump()]}

    def guard(request):
        if request.headers.get("x-aco-plugin-client") != "local-ui":
            raise HTTPException(403, "Plugin mutations require the local UI header")
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(403, "Cross-origin plugin mutation denied")

    @routes.post("")
    def install(manifest: Manifest, request: Request):
        guard(request)
        # Sandboxed frames must not share the host origin, even for installed manifests.
        if urlsplit(manifest.ui_url).netloc == request.url.netloc:
            raise HTTPException(400, "Plugins must use an origin separate from ACO")
        try:
            registry.install(manifest)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"installed": manifest.id, "enabled": False}

    @routes.put("/{key}/enabled")
    def enable(key: str, request: Request, enabled: bool):
        guard(request)
        try:
            registry.enable(key, enabled)
        except KeyError as exc:
            raise HTTPException(404, "Plugin not installed") from exc
        return {"id": key, "enabled": enabled}

    @routes.delete("/{key}")
    def uninstall(key: str, request: Request):
        guard(request)
        try:
            registry.uninstall(key)
        except KeyError as exc:
            raise HTTPException(404, "Plugin not installed") from exc
        return {"uninstalled": key, "external_data_preserved": True}

    return routes
