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
    if case.get("production"):
        return score_plan(run_dir, cfg, store, info, use_judge, judge_model, keep_judge, old)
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


def score_plan(run_dir, cfg, store, info, use_judge, judge_model, keep_judge, old) -> dict:
    """Plan-only case: storyboard metrics and the plan judge (nothing was rendered)."""
    from . import plan as P

    case = info["case"]
    prods = store.productions(info["project_id"])
    m: dict = {"kind": "plan", "brain": info.get("brain")}
    if not prods:
        m["error"] = "no production was created"
    else:
        pid = prods[0]["id"]
        data = P.collect(store, pid)
        (run_dir / "plan.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))
        t = case.get("target") or {}
        target = (t.get("episodes") or 1) * (t.get("seconds_per_episode") or 0)
        m["production_id"] = pid
        m["stages"] = {k: bool(v) for k, v in data.items() if not k.startswith("_")}
        m["llm"] = data.get("_llm")
        m["stage_errors"] = data.get("_errors")
        m["storyboard"] = P.metrics(data, target)
        src = Path(case["production"]["source"])
        src = src if src.is_absolute() else ROOT / src
        if src.is_file() and m["storyboard"].get("shots"):
            # against the story itself: an adaptation that dropped lines must not hide it
            m["storyboard"]["source_lines_kept"] = P.source_lines_kept(src.read_text(), data)
        if keep_judge and old.get("judge"):
            m["judge"] = old["judge"]
        elif use_judge and data.get("storyboard"):
            src = Path(case["production"]["source"])
            src = src if src.is_absolute() else ROOT / src
            m["judge"] = P.judge_plan(
                case, src.read_text(), data, m["storyboard"], run_dir / "judge",
                cfg.claude_cmd, judge_model,
            )  # fmt: skip
        if case["production"].get("stop_at") == "keyframes":
            sheets = P.contact_sheets(store, pid, data, run_dir / "keyframes")
            m["keyframes"] = P.keyframe_metrics(data, sheets)
            if keep_judge and old.get("keyframe_judge"):
                m["keyframe_judge"] = old["keyframe_judge"]
            elif use_judge and sheets["shots"]:
                m["keyframe_judge"] = P.judge_keyframes(
                    data, sheets, run_dir / "keyframes", cfg.claude_cmd, judge_model
                )
    events = [
        json.loads(x) for x in (run_dir / "events.jsonl").read_text().splitlines() if x.strip()
    ]
    m["wall_s"] = info.get("wall_s")
    m["plan_done"] = any(e["kind"] == "plan_done" for e in events)
    (run_dir / "score.json").write_text(json.dumps(m, ensure_ascii=False, indent=2))
    return m
