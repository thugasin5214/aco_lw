"""Local LLM residency control. LM Studio only via the `lms` CLI (G0: load ~15 s, unload 0.3 s,
--ttl works); models named ``mlx:...`` run on aco's own MLX server instead (see mlx_server.py)."""

from __future__ import annotations

import json
import shutil
import subprocess

from . import mlx_server


def available() -> bool:
    return shutil.which("lms") is not None


def _lms(*args: str) -> str:
    return subprocess.run(["lms", *args], capture_output=True, text=True, check=True).stdout


def loaded(model: str) -> dict | None:
    if mlx_server.is_mlx(model):
        return mlx_server.loaded(model)
    if not available():
        return None
    try:
        models = json.loads(_lms("ps", "--json"))
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return None
    return next((m for m in models if m.get("identifier") == model), None)


def unload(model: str) -> None:
    if mlx_server.is_mlx(model):
        return mlx_server.unload(model)
    _lms("unload", model)


def load(
    model: str, context: int, ttl_s: int | None = None, gpu: str = "", parallel: int = 0
) -> None:
    if mlx_server.is_mlx(model):
        return mlx_server.load(model, context, ttl_s=ttl_s)  # aco enforces the TTL (reap_idle)
    args = ["load", model, "-y", "--identifier", model, "-c", str(context)]
    if ttl_s:
        args += ["--ttl", str(ttl_s)]
    if gpu:
        args += ["--gpu", str(gpu)]
    if parallel:
        args += ["--parallel", str(parallel)]
    _lms(*args)


def models() -> list[dict]:
    """LLMs downloaded in LM Studio, then MLX-format folders runnable on aco's MLX server."""
    return _lms_models() + (mlx_server.models() if mlx_server.available() else [])


def _lms_models() -> list[dict]:
    if not available():
        return []
    try:
        rows = json.loads(_lms("ls", "--json"))
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return []
    return [
        {
            "key": m.get("modelKey"),
            "max_context": m.get("maxContextLength"),
            "vision": bool(m.get("vision")),
            "size": m.get("sizeBytes"),
        }
        for m in rows
        if m.get("type") == "llm"
    ]


def loaded_all() -> list[dict]:
    return _lms_loaded() + mlx_server.loaded_all()


def _lms_loaded() -> list[dict]:
    if not available():
        return []
    try:
        return json.loads(_lms("ps", "--json"))
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return []


_VISION: dict[str, tuple[float, bool | None]] = {}


def supports_vision(model: str) -> bool | None:
    """Vision support as reported by LM Studio (None = unknown). Cached 60 s so a model switch is picked up quickly."""
    import time

    if mlx_server.is_mlx(model):
        return mlx_server.supports_vision(model)
    hit = _VISION.get(model)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    ans = None
    key = model.lower()
    for m in [*_lms_loaded(), *_ls()]:
        if key in (str(m.get("identifier", "")).lower(), str(m.get("modelKey", "")).lower()):
            ans = bool(m.get("vision"))
            break
    _VISION[model] = (time.monotonic(), ans)
    return ans


def _ls() -> list[dict]:
    if not available():
        return []
    try:
        return json.loads(_lms("ls", "--json"))
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return []


BUSY_STATES = ("generating", "processing", "processingprompt", "prompt_processing", "loading")


def activity(model: str) -> dict | None:
    """What the inference server itself reports for this model, so work from any process counts:
    {"in_flight": int, "last_request_at": float | None}; None = the server cannot tell."""
    if mlx_server.is_mlx(model):
        return mlx_server.activity()
    m = loaded(model)
    if not m:
        return None
    status = str(m.get("status") or m.get("state") or "").lower().replace(" ", "")
    if not status:
        return None
    # `lms ps --json` (verified with a loaded model): status "idle" / generating states,
    # queued (requests waiting), lastUsedTime (ms since epoch)
    used = m.get("lastUsedTime")
    return {
        "in_flight": int(status in BUSY_STATES) + int(m.get("queued") or 0),
        "last_request_at": used / 1000 if isinstance(used, (int, float)) and used else None,
    }
