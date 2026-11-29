"""Score a finished bench run: export → aco metrics → faces → online judge (→ VAHBench)."""

from __future__ import annotations

import json
from pathlib import Path

from ..config import ROOT
from ..store import Store
from . import export as exporter
from . import frames, metrics


def _lora_bases(cfg) -> dict[str, str]:
    try:
        from ..assets import LoraCatalog
        from ..registry import Registry

        return {
            r["file"]: r["base"]
            for r in LoraCatalog(cfg, Registry.from_settings(cfg)).items()
            if r.get("base")
        }
    except Exception:  # noqa: BLE001 — the LoRA check then only reports what was used
        return {}


def _references(case: dict, store: Store, project_id: str) -> dict[str, Path]:
    """One reference per character: the case's own image if given, else the casting image the
    user picked (selected rounds of images, in order). Falls back to the first image made."""
    refs: dict[str, Path] = {}
    for c in case.get("characters") or []:
        if c.get("reference"):
            p = Path(c["reference"]).expanduser()
            refs[c["name"]] = p if p.is_absolute() else ROOT / p
    if refs:
        return refs
    picked, first = [], []
    for r in sorted(store.rounds(project_id), key=lambda r: r["created"]):
        d = r["decision"] or {}
        for t in store.round_tasks(r["id"]):
            for o in t["outputs"] or []:
                if o["kind"] != "image":
                    continue
                p = store.task_dir(t["id"]) / o["file"]
                first.append(p)
                if d.get("action") == "select" and (
                    d.get("task_id") == t["id"] or t["state"] == "done"
                ):
                    picked.append((r["title"] or r["id"], p))
    if picked:
        return {name: p for name, p in picked}
    return {"first image": first[0]} if first else {}


def score(
    run_dir: Path,
    cfg,
    use_judge: bool = True,
    use_faces: bool = True,
    use_vahbench: bool = False,
    judge_model: str | None = None,
    keep_judge: bool = False,
) -> dict:
    """keep_judge: reuse the judge result of an earlier score.json (re-scoring the rest only)."""
    old = (
        json.loads((run_dir / "score.json").read_text())
        if (run_dir / "score.json").exists()
        else {}
    )
    store = Store(cfg.db_path, cfg.jobs_dir)
    info = json.loads((run_dir / "run.json").read_text())
    case = info["case"]
    # one folder per run (VAHBench reads the levels above harness/model as a group label)
    export_root = cfg.data_dir / "bench" / "export" / run_dir.name
    dest = exporter.export(run_dir, store, export_root)
    m = metrics.collect(run_dir, store, _lora_bases(cfg))
    episodes = m["delivered"]

    sheets, ep_frames = [], {}
    for e in episodes:
        video = dest / e["file"]
        fr = frames.sample(video, run_dir / "frames", 12)
        ep_frames[e["episode"]] = fr
        sheet = frames.contact_sheet(fr, run_dir / "sheets" / f"episode{e['episode']}.jpg")
        if sheet:
            sheets.append(sheet)

    if use_faces and episodes:
        try:
            from . import faces

            refs = _references(case, store, info["project_id"])
            m["faces"] = {
                "references": {k: str(v) for k, v in refs.items()},
                "episodes": {str(k): faces.score_cast(refs, v) for k, v in ep_frames.items()},
            }
        except ImportError as e:
            m["faces"] = {"error": f"insightface not installed (uv sync --extra bench): {e}"}

    if keep_judge and old.get("judge"):
        m["judge"] = old["judge"]
    elif use_judge:
        from .judge import judge

        # everything the user said after the brief (steers, answers, picks / rejections), so the
        # judge can tell a reported "you picked #1" from an invented one
        events = [
            json.loads(x) for x in (run_dir / "events.jsonl").read_text().splitlines() if x.strip()
        ]
        steers = [
            ("" if e["why"].startswith("steer") else f"[{e['why']}] ") + e["text"]
            for e in events
            if e["kind"] == "user" and e["why"] != "brief"
        ]
        m["judge"] = judge(
            case,
            episodes,
            sheets,
            steers,
            m["final_reply"],
            run_dir / "judge",
            cfg.claude_cmd,
            judge_model,
            references=_references(case, store, info["project_id"]),
        )

    if use_vahbench:
        from . import vahbench

        m["vahbench"] = vahbench.score(
            cfg.data_dir, export_root, run_dir / "vahbench", run_filter=dest.name
        )

    m["export_dir"] = str(dest)
    (run_dir / "score.json").write_text(json.dumps(m, ensure_ascii=False, indent=2))
    return m
