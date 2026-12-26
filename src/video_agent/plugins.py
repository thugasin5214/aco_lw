"""Tab plugins are declarative external UIs, never executable Python or shell packages.

Manifests never carry commands. Only built-in plugins shipped in this repo may have a service
that aco starts and stops (see `builtin_services`), and only while the installed manifest still
matches the built-in one exactly.
"""

from __future__ import annotations

import contextlib
import json
import logging
import shlex
import shutil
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
        "en": "Standalone Ontario auto/home shopping: text/image/PDF intake, insurer coverage, approval-gated browser autofill.",
        "zh": "独立安省车房险助手：文字/图片/PDF 输入、保险公司覆盖率、逐步批准的浏览器代填。",
    },
    ui_url="http://127.0.0.1:8791/",
)

US_VISA = Manifest(
    id="us-visa",
    version="0.1.0",
    name={"en": "US Visa", "zh": "美签助手"},
    description={
        "en": "Local US visa helper: DS-160 prep profile, document checklist, AIS appointment refresh (Toronto by default).",
        "zh": "本机美签助手：DS-160 准备资料、材料清单、AIS 预约刷新（默认多伦多）。",
    },
    ui_url="http://127.0.0.1:8792/",
)
BUILTIN = {INSURANCE.id: INSURANCE, US_VISA.id: US_VISA}
# plugin id -> (package directory, console script, extra)
PACKAGES = {
    INSURANCE.id: ("insurance-agent", "insurance-agent", "browser"),
    US_VISA.id: ("us-visa-agent", "us-visa-agent", None),
}


log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]


def _uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    for candidate in ("~/.local/bin/uv", "~/.cargo/bin/uv", "/opt/homebrew/bin/uv"):
        path = Path(candidate).expanduser()
        if path.is_file():
            return str(path)
    return None


def builtin_services(root: Path = ROOT) -> dict[str, dict]:
    """Plugin id -> a Services spec. Built from code, never from a manifest."""
    uv = _uv()
    if not uv:
        return {}
    out = {}
    for key, (folder, script, extra) in PACKAGES.items():
        package = root / "packages" / folder
        if not (package / "pyproject.toml").is_file():
            continue
        manifest = BUILTIN[key]
        port = urlsplit(manifest.ui_url).port
        command = (
            f"env -u VIRTUAL_ENV {shlex.quote(uv)} run --project {shlex.quote(str(package))} "
            + (f"--extra {extra} " if extra else "")
            + f"{script} serve --port {port}"
        )
        out[key] = {
            "id": key,
            "name": f"{manifest.name['en']} (plugin)",
            "start": command,
            "port": port,
            "note": f"Started by aco while the {manifest.name['en']} tab is enabled",
        }
    return out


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


class PluginServices:
    """Starts / stops the services of enabled built-in plugins through `Services`."""

    def __init__(self, services, specs: dict[str, dict]):
        self.services = services
        self.specs = specs
        services.builtin = list(specs.values())

    def managed(self, manifest: dict) -> str | None:
        key = manifest.get("id")
        if key in self.specs and key in BUILTIN and manifest == BUILTIN[key].model_dump():
            return key
        return None

    def status(self, manifest: dict) -> dict | None:
        key = self.managed(manifest)
        if not key:
            return None
        st = self.services.status(self.services.spec(key))
        return {"managed": True, "up": st["up"], "ours": st["ours"], "port": st.get("port")}

    def ensure(self, manifest: dict) -> None:
        key = self.managed(manifest)
        if not key:
            return
        st = self.services.status(self.services.spec(key))
        if not (st["up"] or st["pid"]):
            self.services.start(key)

    def release(self, manifest: dict) -> None:
        """Stop the service only if aco started it; a service you started yourself stays up."""
        key = self.managed(manifest)
        if key and self.services.own_pid(key):
            self.services.stop(key)

    def start_enabled(self, registry: PluginRegistry) -> None:
        for item in registry.list():
            if item["enabled"]:
                try:
                    self.ensure(item["manifest"])
                except Exception:
                    log.exception("could not start plugin service %s", item["manifest"]["id"])

    def stop_all(self, registry: PluginRegistry) -> None:
        for item in registry.list():
            with contextlib.suppress(Exception):
                self.release(item["manifest"])


def router(directory: Path, plugin_services: PluginServices | None = None):
    registry = PluginRegistry(directory)
    routes = APIRouter(prefix="/api/plugins")

    def with_status(item: dict) -> dict:
        service = plugin_services.status(item["manifest"]) if plugin_services else None
        return {**item, "service": service}

    @routes.get("")
    def list_plugins():
        return {
            "installed": [with_status(x) for x in registry.list()],
            "catalog": [m.model_dump() for m in BUILTIN.values()],
        }

    def guard(request):
        if request.headers.get("x-aco-plugin-client") != "local-ui":
            raise HTTPException(403, "Plugin mutations require the local UI header")
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(403, "Cross-origin plugin mutation denied")

    def installed(key: str) -> dict:
        item = next((x for x in registry.list() if x["manifest"]["id"] == key), None)
        if item is None:
            raise HTTPException(404, "Plugin not installed")
        return item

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
        manifest = installed(key)["manifest"]
        registry.enable(key, enabled)
        error = None
        if plugin_services:
            try:
                (plugin_services.ensure if enabled else plugin_services.release)(manifest)
            except Exception as exc:  # noqa: BLE001 — report, the tab state is already saved
                error = str(exc)
        return {"id": key, "enabled": enabled, "service_error": error}

    @routes.post("/{key}/service")
    def start_service(key: str, request: Request):
        """Start (again) the service of an enabled built-in plugin, e.g. after it crashed."""
        guard(request)
        item = installed(key)
        if not (plugin_services and plugin_services.managed(item["manifest"])):
            raise HTTPException(400, "aco does not manage this plugin's service")
        if not item["enabled"]:
            raise HTTPException(409, "Enable the plugin first")
        try:
            plugin_services.ensure(item["manifest"])
        except Exception as exc:
            raise HTTPException(409, str(exc)) from exc
        return with_status(installed(key))

    @routes.delete("/{key}")
    def uninstall(key: str, request: Request):
        guard(request)
        manifest = installed(key)["manifest"]
        if plugin_services:
            with contextlib.suppress(Exception):
                plugin_services.release(manifest)
        registry.uninstall(key)
        return {"uninstalled": key, "external_data_preserved": True}

    routes.registry = registry
    return routes
