"""A local MLX model server (mlx-vlm's OpenAI-compatible server) as a second local LLM runtime.

Why: LM Studio cannot reuse its prompt cache for some architectures (measured: Inkling 2 Mini
re-reads the whole prompt on every call, ~700 tok/s), while mlx-vlm's automatic prefix cache
(APC) answers a repeated 8k-token prefix in 0.3 s instead of 13.8 s.

Models are addressed as ``mlx:<folder relative to a model dir>`` (MLX-format folders in LM Studio's
model directory by default). One model at a time: the server is started with that model and
stopped to unload it. Only a server this module started (its pid file) is ever stopped.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import httpx

PREFIX = "mlx:"


def is_mlx(model: str | None) -> bool:
    return bool(model) and str(model).startswith(PREFIX)


_CFG: list = [0.0, None]


def _settings():
    """config.toml, re-read at most every 5 s so settings edited in the console apply."""
    from .config import load

    if _CFG[1] is None or time.monotonic() - _CFG[0] > 5:
        _CFG[:] = [time.monotonic(), load()]
    return _CFG[1]


def _home() -> Path:
    d = _settings().data_dir / "mlx-lm"
    d.mkdir(parents=True, exist_ok=True)
    return d


def url() -> str:
    return f"http://127.0.0.1:{_settings().mlx_port}"


def _python() -> str:
    return str(Path(_settings().mlx_python).expanduser())


def available() -> bool:
    return Path(_python()).is_file()


def _dirs() -> list[Path]:
    return [Path(d).expanduser() for d in _settings().mlx_model_dirs]


def _is_mlx_folder(p: Path) -> bool:
    cfg = p / "config.json"
    if not cfg.is_file() or not any(p.glob("*.safetensors")):
        return False
    try:
        c = json.loads(cfg.read_text())
    except (OSError, ValueError):
        return False
    return "quantization" in c or "MLX" in p.name or "mlx" in p.name


def path(model: str) -> Path:
    rel = model.removeprefix(PREFIX)
    for d in _dirs():
        if (d / rel).is_dir():
            return d / rel
    raise FileNotFoundError(f"MLX model folder not found: {rel}")


def models() -> list[dict]:
    """MLX-format model folders (two levels: publisher/model)."""
    out = []
    for d in _dirs():
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*/*")):
            if not p.is_dir() or not _is_mlx_folder(p):
                continue
            c = json.loads((p / "config.json").read_text())
            out.append({
                "key": PREFIX + str(p.relative_to(d)),
                "max_context": (c.get("text_config") or c).get("max_position_embeddings")
                or (c.get("text_config") or c).get("model_max_length"),
                "vision": "vision_config" in c,
                "size": sum(f.stat().st_size for f in p.glob("*.safetensors")),
                "runtime": "mlx",
            })  # fmt: skip
    return out


def _pid() -> int | None:
    f = _home() / "server.pid"
    try:
        pid = int(f.read_text().split()[0])
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError, IndexError):
        return None


def _health() -> dict | None:
    try:
        return httpx.get(url() + "/health", timeout=3).json()
    except (httpx.HTTPError, ValueError):
        return None


def loaded(model: str) -> dict | None:
    """The model's entry when our server is up with it loaded (LM Studio `ps`-like shape)."""
    if _pid() is None:
        return None
    h = _health() or {}
    if not h.get("model_ready"):
        return None
    try:
        want = str(path(model))
    except FileNotFoundError:
        return None
    if h.get("loaded_model") != want:
        return None
    ttl = _state().get("ttl_s")
    return {
        "identifier": model,
        "contextLength": h.get("effective_context_limit"),
        "ttlMs": ttl * 1000 if ttl else None,
        "runtime": "mlx",
    }


def loaded_all() -> list[dict]:
    pid, h = _pid(), _health() or {}
    if pid is None or not h.get("model_ready"):
        return []
    lm = h.get("loaded_model") or ""
    for d in _dirs():
        try:
            key = PREFIX + str(Path(lm).relative_to(d))
            ttl = _state().get("ttl_s")
            return [{
                "identifier": key,
                "contextLength": h.get("effective_context_limit"),
                "ttlMs": ttl * 1000 if ttl else None,
                "runtime": "mlx",
            }]  # fmt: skip
        except ValueError:
            continue
    return []


def _signal(pid: int, sig: int) -> None:
    """Signal the server's process group (its workers too); just the pid if it leads none."""
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass


def unload(model: str | None = None) -> None:
    """Stop the server this module started (never another process)."""
    pid = _pid()
    if pid is None:
        return
    _signal(pid, signal.SIGTERM)
    for _ in range(60):
        if _pid() is None:
            break
        time.sleep(0.5)
    else:
        _signal(pid, signal.SIGKILL)
    (_home() / "server.pid").unlink(missing_ok=True)
    (_home() / "state.json").unlink(missing_ok=True)


def _state() -> dict:
    try:
        return json.loads((_home() / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def metrics() -> dict | None:
    """The server's request counters: summary.in_flight, last_request_at, latest.peak_memory_gb."""
    if _pid() is None:
        return None
    try:
        return httpx.get(url() + "/metrics", timeout=3).json()
    except (httpx.HTTPError, ValueError):
        return None


def activity() -> dict | None:
    """{"in_flight", "last_request_at"} as the server itself counts them (requests from any
    process: the daemon, benchmarks, CLI); None when unknown."""
    m = metrics()
    if not m:
        return None
    sm = m.get("summary") or {}
    queued = (m.get("server") or {}).get("request_queue_depth") or 0
    last = sm.get("last_request_at") or _state().get("started")
    return {"in_flight": (sm.get("in_flight") or 0) + queued, "last_request_at": last}


def _peaks_file() -> Path:
    return _home() / "peaks.json"


def note_peak() -> None:
    """Remember the highest measured memory per model (from the server's per-request peak)."""
    m, model = metrics(), _state().get("model")
    peak = ((m or {}).get("latest") or {}).get("peak_memory_gb")
    if not model or not peak:
        return
    try:
        peaks = json.loads(_peaks_file().read_text())
    except (OSError, ValueError):
        peaks = {}
    if peak > peaks.get(model, 0):
        peaks[model] = round(peak, 2)
        _peaks_file().write_text(json.dumps(peaks, indent=1))


def footprint_gib(model: str, ratio: float) -> float:
    """Memory to plan for: the measured peak if any (实测), else weights x ratio plus the prefix
    cache's memory budget (估算)."""
    try:
        peak = json.loads(_peaks_file().read_text()).get(model)
    except (OSError, ValueError):
        peak = None
    if peak:
        return round(peak / 1.073741824, 1)  # GB -> GiB
    m = next((m for m in models() if m["key"] == model), None)
    size = (m or {}).get("size") or 0
    return round(size / 2**30 * ratio + _settings().mlx_apc_memory_gb, 1)


def reap_idle(now: float | None = None) -> bool:
    """Idle TTL like LM Studio's: stop our server once nothing ran for ttl_s. Returns True if
    it was stopped."""
    st = _state()
    ttl = st.get("ttl_s")
    if not ttl or _pid() is None:
        return False
    act = activity()
    if not act or act["in_flight"]:
        return False
    now = now or time.time()
    if now - (act["last_request_at"] or now) < ttl:
        return False
    unload()
    return True


def load(model: str, context: int = 0, timeout_s: float = 900, ttl_s: int | None = None) -> None:
    """Start the server with this model (stopping ours first if it holds another one)."""
    if loaded(model):
        (_home() / "state.json").write_text(json.dumps({**_state(), "ttl_s": ttl_s}))
        return
    if not available():
        raise RuntimeError(f"mlx runtime not installed: {_python()} (see docs: MLX runtime)")
    folder = path(model)
    unload()
    s = _settings()
    env = {
        **os.environ,
        "APC_ENABLED": "1",  # automatic prefix cache: the reason this runtime exists
        "MLX_VLM_MAX_TOKENS": str(s.llm_max_tokens or 32768),
        "HF_HUB_OFFLINE": "1",  # local folders only; never download
        # prefix cache: bounded memory budget; its SSD tier lives under data/, size-capped
        "APC_MEMORY_MAX_GB": str(s.mlx_apc_memory_gb),
        "APC_DISK_MAX_GB": str(s.mlx_apc_disk_gb),
        "APC_DISK_ENABLED": "1" if s.mlx_apc_disk_gb > 0 else "0",
        "MLX_VLM_CACHE_HOME": str(_home() / "cache"),
    }
    if context:
        env["MAX_KV_SIZE"] = str(context)  # the context limit aco is configured for
    log = (_home() / "server.log").open("a")
    proc = subprocess.Popen(
        [
            _python(),
            "-m",
            "mlx_vlm.server",
            "--host",
            "127.0.0.1",
            "--port",
            str(s.mlx_port),
            "--model",
            str(folder),
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,  # own process group, so unload stops its workers too
    )
    (_home() / "server.pid").write_text(f"{proc.pid} {model}\n")
    (_home() / "state.json").write_text(
        json.dumps({"pid": proc.pid, "model": model, "ttl_s": ttl_s, "started": time.time()})
    )
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"mlx server exited ({proc.returncode}); see {_home() / 'server.log'}"
            )
        h = _health() or {}
        if h.get("model_ready") and h.get("loaded_model") == str(folder):
            return
        if h.get("preload_failures") or {}:
            unload()
            raise RuntimeError(f"mlx server could not load {model}: {h['preload_failures']}")
        time.sleep(2)
    unload()
    raise RuntimeError(f"mlx server did not get ready within {timeout_s:.0f} s")


def server_model(model: str) -> str:
    """The model id the server expects in requests (the folder path it loaded)."""
    return str(path(model))


def supports_vision(model: str) -> bool | None:
    m = next((m for m in models() if m["key"] == model), None)
    return m["vision"] if m else None
