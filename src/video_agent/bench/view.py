"""Bench runs for the console's Benchmark tab: the list with headline numbers, and one run in
full (scores with reasons, timeline, every round with its candidates, the delivered episodes, the
judge's contact sheets), so two runs of the same case can be compared side by side."""

from __future__ import annotations

import json
from pathlib import Path

from ..store import Store
from .report import _row

FILE_ROUTE = "/api/bench/file"


def runs_dir(data_dir: Path) -> Path:
    return data_dir / "bench" / "runs"


def _read(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def list_runs(data_dir: Path) -> list[dict]:
    out = []
    for d in sorted(runs_dir(data_dir).glob("*"), reverse=True):
        info = _read(d / "run.json")
        if not info:
            continue
        score = _read(d / "score.json")
        row = {
            "run": d.name,
            "case": info["case"]["id"],
            "title": info["case"]["title"],
            "brain": info["brain"],
            "started": info.get("started"),
            "pick": (info["case"].get("user") or {}).get("pick"),
            "finished": "ended" in info,
            "scored": bool(score),
        }
        if score:
            try:
                row.update({k: v for k, v in _row(score).items() if k not in ("case", "brain")})
            except (KeyError, TypeError, ValueError):
                pass
        out.append(row)
    return out


def _file_url(run: str, rel: Path) -> str:
    return f"{FILE_ROUTE}/{run}/{rel.as_posix()}"


def run_detail(name: str, store: Store, data_dir: Path) -> dict:
    d = runs_dir(data_dir) / name
    info = _read(d / "run.json")
    if not info:
        raise KeyError(name)
    score = _read(d / "score.json")
    t0 = info.get("started") or 0
    events = (
        [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines() if x.strip()]
        if (d / "events.jsonl").exists()
        else []
    )
    rounds = []
    for r in sorted(
        (store.rounds(info["project_id"]) if info.get("project_id") else []),
        key=lambda r: r["created"],
    ):
        tasks = []
        for t in store.round_tasks(r["id"]):
            p = t["params"] or {}
            tasks.append(
                {
                    "id": t["id"],
                    "idx": t["idx"],
                    "state": t["state"],
                    "kind": t["kind"],
                    "exec_s": (t["metrics"] or {}).get("exec_s"),
                    "outputs": [{"kind": o["kind"], "file": o["file"]} for o in t["outputs"] or []],
                    "error": (t["error"] or "")[:300],
                    "prompt": (p.get("prompt") or p.get("title") or "")[:400],
                }
            )
        rounds.append(
            {
                "id": r["id"],
                "template": r["template"],
                "tier": r["tier"],
                "state": r["state"],
                "title": r["title"],
                "decision": r["decision"] or None,
                "at_s": round(r["created"] - t0, 1) if t0 else None,
                "tasks": tasks,
            }
        )
    sheets = sorted((d / "sheets").glob("*.jpg")) if (d / "sheets").exists() else []
    exp = _read(d / "export.json")
    episodes = []
    for e in exp.get("episodes") or []:
        f = Path(exp["dir"]) / e["file"]
        episodes.append(
            {**e, "url": f"{FILE_ROUTE}/{name}/export/{f.name}" if f.exists() else None}
        )
    return {
        "run": name,
        "info": {
            k: info.get(k)
            for k in (
                "brain",
                "project_id",
                "started",
                "ended",
                "wall_s",
                "outcome",
                "domain",
                "harness",
                "error",
                "prompt_mode",
                "requested_model",
            )
        },
        "case": info["case"],
        "score": score,
        "row": _row(score) if score else None,
        "events": events,
        "rounds": rounds,
        "episodes": episodes,
        "sheets": [_file_url(name, s.relative_to(d)) for s in sheets],
    }


def file_path(name: str, rel: str, data_dir: Path) -> Path:
    """A file of a run for the browser: its own folder, or (export/<file>) its exported episodes."""
    d = (runs_dir(data_dir) / name).resolve()
    if rel.startswith("export/"):
        exp = _read(d / "export.json")
        base = Path(exp.get("dir") or "/nonexistent").resolve() / "out"
        p = (base / rel.split("/", 1)[1]).resolve()
        ok = p.is_relative_to(base)
    else:
        p = (d / rel).resolve()
        ok = p.is_relative_to(d)
    if not ok or not p.is_file():
        raise FileNotFoundError(rel)
    return p
