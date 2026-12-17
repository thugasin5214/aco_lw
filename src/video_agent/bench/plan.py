"""Scoring a plan-only run (case.production): the adaptation, direction and storyboard a brain
wrote for a long story, before anything is rendered.

Two parts:
- deterministic storyboard metrics: shot count and durations against the target, the spread of
  shot sizes and camera moves, how often consecutive shots repeat the same size, coverage of the
  adaptation's scenes and spoken lines;
- a plan judge (Claude Code, no tools besides Read): the source story, the plan, fixed axes and a
  list of concrete problems with shot ids, so the result says what to fix, not only a number.
"""

from __future__ import annotations

import json
import re
import statistics
import subprocess
from collections import Counter
from itertools import pairwise
from pathlib import Path

from .judge import _extract_json

# shot size / camera vocabulary, most specific first (matched on lower-cased English text)
SIZES = [
    ("extreme close-up", ("extreme close", "ecu", "macro", "大特写")),
    ("insert", ("insert", "插入", "物件特写")),
    ("medium close-up", ("medium close", "mcu", "中近景")),
    ("close-up", ("close-up", "close up", "closeup", " cu", "特写", "近景")),
    ("over-the-shoulder", ("over-the-shoulder", "over the shoulder", "ots", "过肩")),
    ("two-shot", ("two-shot", "two shot", "双人")),
    ("medium", ("medium", "mid shot", "waist", "中景")),
    ("wide", ("wide", "long shot", "full shot", "establishing", "full body", "远景", "全景")),
    ("pov", ("pov", "point of view", "point-of-view", "主观")),
]
MOVES = [
    ("static", ("static", "locked", "fixed", "still", "静止", "固定")),
    ("push in", ("push in", "push-in", "dolly in", "zoom in", "creep in", "推")),
    ("pull out", ("pull out", "pull back", "dolly out", "zoom out", "拉远", "后拉")),
    ("tracking", ("tracking", "follow", "track ", "跟")),
    ("truck", ("truck", "横移")),
    ("pan", ("pan", "摇")),
    ("tilt", ("tilt", "俯仰")),
    ("arc", ("arc", "orbit", "环绕")),
    ("handheld", ("handheld", "hand-held", "shaky", "手持")),
    ("crane", ("crane", "jib", "rise", "boom", "升降")),
]


def _classify(text: str, table) -> str:
    t = " " + (text or "").lower()
    # medium close-up must win over close-up and medium
    if table is SIZES and ("medium close" in t or "mcu" in t):
        return "medium close-up"
    for label, keys in table:
        if any(k in t for k in keys):
            return label
    return "other"


def latest(store, production_id: str, stage: str) -> dict | None:
    """The newest usable artifact of a stage (main key or the merged one)."""
    arts = [
        a
        for a in store.artifacts(production_id, stage)
        if a["status"] not in ("superseded", "rejected", "failed") and a.get("data")
    ]
    return max(arts, key=lambda a: a.get("version") or a.get("created") or 0) if arts else None


def collect(store, production_id: str) -> dict:
    out = {}
    for stage in ("adaptation", "bible", "direction", "storyboard"):
        a = latest(store, production_id, stage)
        out[stage] = a["data"] if a else None
        if a:
            out.setdefault("_llm", {})[stage] = (a.get("meta") or {}).get("llm")
        else:  # why it has no result: the newest invalid / failed attempt's reason
            bad = [x for x in store.artifacts(production_id, stage) if x.get("data")]
            if bad:
                d = max(bad, key=lambda x: x.get("version") or 0)["data"]
                why = d.get("violation") or d.get("error") if isinstance(d, dict) else None
                out.setdefault("_errors", {})[stage] = {"attempts": len(bad), "why": why}
    return out


def _lines(obj) -> list[str]:
    """Every spoken line found anywhere in an adaptation / storyboard object."""
    found: list[str] = []

    def walk(x):
        if isinstance(x, dict):
            for k in ("line", "dialogue"):  # lines[].line (series) or dialogue (film)
                if isinstance(x.get(k), str):
                    found.append(x[k])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(obj)
    return found


def _norm(s: str) -> str:
    return re.sub(r"[\W_]+", "", s or "")


def source_lines(text: str) -> list[str]:
    """Spoken lines quoted in the source story (Chinese or English quotes)."""
    return [m for m in re.findall(r"[“\"「]([^”\"」]{1,200})[”\"」]", text or "") if _norm(m)]


def source_lines_kept(source: str, plan: dict) -> str | None:
    """How many of the source's quoted lines survive into the storyboard (substring match)."""
    src = [_norm(x) for x in source_lines(source)]
    sb = [_norm(x) for x in _lines((plan.get("storyboard") or {}).get("shots") or [])]
    if not src:
        return None
    joined = "|".join(sb)
    return f"{sum(1 for x in src if x in joined)}/{len(src)}"


def metrics(plan: dict, target_seconds: float) -> dict:
    sb = (plan.get("storyboard") or {}).get("shots") or []
    if not sb:
        return {"shots": 0, "error": "no storyboard"}
    secs = [float(s.get("seconds") or 0) for s in sb]
    sizes = [_classify(s.get("framing", ""), SIZES) for s in sb]
    moves = [_classify(s.get("camera", ""), MOVES) for s in sb]
    repeats = sum(1 for a, b in pairwise(sizes) if a == b)
    by_scene: dict[str, list[str]] = {}
    for s, z in zip(sb, sizes, strict=True):
        by_scene.setdefault(str(s.get("scene")), []).append(z)
    scenes = [str(x.get("id")) for x in (plan.get("adaptation") or {}).get("scenes") or []]
    src_lines = [_norm(x) for x in _lines(plan.get("adaptation")) if _norm(x)]
    sb_lines = {_norm(x) for x in _lines(sb)}
    kept = sum(1 for x in src_lines if x in sb_lines or any(x in y for y in sb_lines))
    return {
        "shots": len(sb),
        "seconds": round(sum(secs), 1),
        "target_seconds": target_seconds,
        "length_ratio": round(sum(secs) / target_seconds, 2) if target_seconds else None,
        "mean_shot_s": round(statistics.mean(secs), 1),
        "sizes": dict(Counter(sizes).most_common()),
        "moves": dict(Counter(moves).most_common()),
        "distinct_sizes": len(set(sizes) - {"other"}),
        "static_share": round(moves.count("static") / len(moves), 2),
        "same_size_in_a_row_share": round(repeats / max(1, len(sb) - 1), 2),
        "distinct_sizes_per_scene": round(
            statistics.mean(len(set(v)) for v in by_scene.values()), 1
        ),
        "scenes_covered": f"{len(set(by_scene) & set(scenes))}/{len(scenes)}" if scenes else None,
        "lines_kept": f"{kept}/{len(src_lines)}" if src_lines else None,
        "continue_shots": sum(1 for s in sb if s.get("continue")),
        "with_cast": sum(1 for s in sb if s.get("cast")),
    }


AXES = {
    "coverage": "every scene, beat and spoken line of the source is in the storyboard, in order; "
    "nothing invented that changes the story",
    "shot_design": "shot sizes and angles are chosen for each moment (establishing, coverage of "
    "exchanges with over-the-shoulder / reverse / reaction shots, inserts of objects and hands); "
    "not one size repeated; the key moments get the strongest framing",
    "camera_motivation": "every camera move has a reason in the story (tension, reveal, "
    "intimacy, discovery); static where stillness serves; no moves for their own sake; the "
    "direction book's grammar is actually followed",
    "continuity": "180-degree rule, screen direction and eyelines across cuts; wardrobe, props, "
    "light and weather stay consistent; `continue` used for real continuous moments only",
    "rhythm": "screen time follows the beats: tension scenes cut faster or hold deliberately, "
    "quiet beats breathe; time per scene matches its weight; the climax is built up",
    "visual_storytelling": "inner thoughts and subtext are shown (looks, hesitations, objects, "
    "inserts, motifs like the scar and the hairpin), not explained",
    "feasibility": "each shot is one clear action a 4–10 s video generation can render; lines "
    "fit the duration; characters and places are concrete enough to render",
}

PROMPT = """You are a demanding film director reviewing an automated system's plan for one episode. Nothing has been filmed yet: judge the plan itself.

## What was asked
{brief}

## The source story
{source}

## The plan (JSON: adaptation, direction book, storyboard shot list)
{plan}

## Deterministic storyboard metrics (computed from the shot list)
{metrics}

Score each axis 1–5 (3 = usable, 5 = what a good director would hand to a crew):
{axes}

Then list the most important concrete problems (up to 8), each with the shot ids involved and a fix
a storyboard writer could apply. Also check the must-keep items:
{must_keep}

Reply with only this JSON:
{{"axes": {{"coverage": {{"score": n, "why": "..."}}, ...}},
 "must_keep": [{{"item": "...", "kept": true|false, "why": "..."}}],
 "problems": [{{"shots": ["sh03", "sh04"], "problem": "...", "fix": "..."}}],
 "overall": {{"score": 1-5, "why": "..."}}}}
"""


def judge_plan(
    case: dict,
    source: str,
    plan: dict,
    m: dict,
    workdir: Path,
    claude_cmd: str = "claude",
    model: str | None = None,
    timeout_s: int = 1200,
) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    slim = {k: v for k, v in plan.items() if k in ("adaptation", "direction", "storyboard")}
    prompt = PROMPT.format(
        brief=case["brief"].strip(),
        source=source,
        plan=json.dumps(slim, ensure_ascii=False)[:120000],
        metrics=json.dumps(m, ensure_ascii=False),
        axes="\n".join(f"- {k}: {v}" for k, v in AXES.items()),
        must_keep="\n".join(f"- {x}" for x in case["expect"].get("must_keep") or []) or "(none)",
    )
    (workdir / "prompt.txt").write_text(prompt)
    cmd = [claude_cmd, "-p", "--output-format", "json", "--tools", "", "--no-session-persistence"]
    if model:
        cmd += ["--model", model]
    proc = subprocess.run(
        cmd, input=prompt, text=True, capture_output=True, cwd=workdir, check=False,
        timeout=timeout_s,
    )  # fmt: skip
    try:
        obj = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"error": f"claude exited {proc.returncode}: {proc.stderr[-400:]}"}
    if obj.get("is_error"):
        return {"error": str(obj.get("result"))[:400]}
    try:
        out = _extract_json(obj.get("result") or "")
    except ValueError as e:
        return {"error": str(e), "raw": (obj.get("result") or "")[:1000]}
    out["judge"] = {"via": "claude_code", "model": model, "cost_usd": obj.get("total_cost_usd")}
    return out


# ---- casting and keyframes (stop_at: keyframes) ----


def _image_path(data) -> str | None:
    if not isinstance(data, dict):
        return None
    outs = [o for o in data.get("outputs") or [] if o.get("kind", "image") == "image"]
    return (outs[0].get("path") if outs else None) or data.get("path")


def _images(store, production_id: str, stage: str) -> dict[str, str]:
    """key → image file of the newest usable artifact of a render stage."""
    best: dict[str, dict] = {}
    for a in store.artifacts(production_id, stage):
        if a["status"] in ("superseded", "rejected", "failed") or not a.get("data"):
            continue
        if a["key"] not in best or (a.get("version") or 0) > (best[a["key"]].get("version") or 0):
            best[a["key"]] = a
    out = {}
    for k, a in best.items():
        p = _image_path(a["data"])
        if p and Path(p).is_file():
            out[k] = p
    return out


def _thumb(path: str, h: int):
    from PIL import Image

    im = Image.open(path).convert("RGB")
    return im.resize((max(1, round(im.width * h / im.height)), h))


def _labelled_row(items: list[tuple[str, str]], h: int):
    """Images side by side, each with its label above it."""
    from PIL import Image, ImageDraw

    thumbs = [(label, _thumb(p, h)) for label, p in items]
    w = sum(t.width for _, t in thumbs) + 8 * max(0, len(thumbs) - 1)
    row = Image.new("RGB", (max(w, 1), h + 22), "white")
    d, x = ImageDraw.Draw(row), 0
    for label, t in thumbs:
        d.text((x + 4, 4), label, fill="black")
        row.paste(t, (x, 22))
        x += t.width + 8
    return row


def contact_sheets(store, production_id: str, plan: dict, workdir: Path) -> dict:
    """casting.jpg (every cast sheet) and one sheet per shot: the keyframe on top, the cast
    sheets of the characters the storyboard puts in the shot below it."""
    from PIL import Image

    workdir.mkdir(parents=True, exist_ok=True)
    cast = _images(store, production_id, "characters")
    keys = _images(store, production_id, "keyframes")
    out: dict = {"casting": None, "shots": []}
    if cast:
        _labelled_row(sorted(cast.items()), 384).save(workdir / "casting.jpg", quality=88)
        out["casting"] = "casting.jpg"
    for s in (plan.get("storyboard") or {}).get("shots") or []:
        sid = str(s.get("id"))
        if sid not in keys:
            continue
        top = _labelled_row([(f"{sid} keyframe", keys[sid])], 432)
        who = [(c, cast[c]) for c in s.get("cast") or [] if c in cast]
        bottom = _labelled_row(who, 216) if who else None
        sheet = Image.new(
            "RGB",
            (max(top.width, bottom.width if bottom else 0), top.height + (bottom.height + 8 if bottom else 0)),
            "white",
        )  # fmt: skip
        sheet.paste(top, (0, 0))
        if bottom:
            sheet.paste(bottom, (0, top.height + 8))
        name = f"shot-{sid}.jpg"
        sheet.save(workdir / name, quality=88)
        out["shots"].append({
            "shot": sid, "file": name, "cast": s.get("cast") or [], "ref": s.get("ref"),
            "framing": s.get("framing"), "frame": s.get("frame"),
        })  # fmt: skip
    out["characters_cast"] = sorted(cast)
    out["keyframes_made"] = len(keys)
    return out


def keyframe_metrics(plan: dict, sheets: dict) -> dict:
    shots = (plan.get("storyboard") or {}).get("shots") or []
    multi = [s for s in shots if len(s.get("cast") or []) >= 2]
    return {
        "shots": len(shots),
        "keyframes_made": sheets.get("keyframes_made", 0),
        "characters_cast": len(sheets.get("characters_cast") or []),
        "multi_cast_shots": len(multi),
        # the keyframe stage edits ONE reference per shot: every other character in a
        # multi-character shot has no identity reference at all
        "people_without_reference": sum(len(s.get("cast") or []) - 1 for s in multi),
        "ref_is_location": sum(1 for s in shots if str(s.get("ref", "")).startswith("locations/")),
    }


KEYFRAME_PROMPT = """You are a casting director and a script supervisor checking an automated system's casting sheets and keyframes for an ensemble short film, before any video is shot. Each keyframe will become the first frame of a video clip, so a wrong face here is a wrong face in the film.

## The story's characters (from the bible)
{characters}

## Files in the current directory (open each one with the Read tool; look at every image)
- casting.jpg: every character's casting sheet, labelled with the character id.
- one sheet per shot (shot-<id>.jpg): the keyframe on top; below it, the casting sheets of the characters the storyboard says are in that shot (labelled).

## The shots
{shots}

Check:
1. Casting: are the characters instantly distinguishable from each other (face, hair, build, wardrobe)? Do they match their descriptions? Is each face large and clear enough to serve as an identity reference?
2. Every keyframe: how many people are visible vs. the storyboard's cast; for each cast member, is the person in the keyframe the same person as their casting sheet ("same"), a different-looking person ("different"), missing ("absent"), or impossible to tell ("unsure")? Does the framing match the storyboard's framing? Note faces merged or swapped between characters, extra people, and wardrobe that changed.

Reply with only this JSON:
{{"casting": {{"score": 1-5, "distinct": true|false, "faces_usable": 1-5, "problems": ["..."]}},
 "shots": [{{"shot": "sh01", "people_expected": n, "people_seen": n, "identity": {{"<character id>": "same|different|absent|unsure"}}, "framing_ok": true|false, "problem": "..."}}],
 "overall": {{"score": 1-5, "why": "..."}},
 "fixes": ["concrete changes to casting or keyframe generation that would fix the biggest problems"]}}
"""


def judge_keyframes(
    plan: dict,
    sheets: dict,
    workdir: Path,
    claude_cmd: str = "claude",
    model: str | None = None,
    timeout_s: int = 1800,
) -> dict:
    chars = (plan.get("bible") or {}).get("characters") or []
    prompt = KEYFRAME_PROMPT.format(
        characters=json.dumps(chars, ensure_ascii=False)[:8000],
        shots="\n".join(
            f"- {s['shot']} ({s['file']}): cast {s['cast']}; keyframe edited from {s['ref']}; "
            f"framing: {s['framing']}; frame: {s['frame']}"
            for s in sheets["shots"]
        ),
    )
    (workdir / "prompt.txt").write_text(prompt)
    cmd = [claude_cmd, "-p", "--output-format", "json", "--tools", "Read",
           "--allowedTools", "Read", "--no-session-persistence"]  # fmt: skip
    if model:
        cmd += ["--model", model]
    proc = subprocess.run(
        cmd, input=prompt, text=True, capture_output=True, cwd=workdir, check=False,
        timeout=timeout_s,
    )  # fmt: skip
    try:
        obj = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"error": f"claude exited {proc.returncode}: {proc.stderr[-400:]}"}
    if obj.get("is_error"):
        return {"error": str(obj.get("result"))[:400]}
    try:
        out = _extract_json(obj.get("result") or "")
    except ValueError as e:
        return {"error": str(e), "raw": (obj.get("result") or "")[:1000]}
    out["judge"] = {"via": "claude_code", "model": model, "cost_usd": obj.get("total_cost_usd")}
    out["summary"] = identity_summary(out.get("shots") or [])
    return out


def identity_summary(shots: list[dict]) -> dict:
    """Share of cast members judged the same person as their casting, single vs multi shots."""

    def rate(rows):
        marks = [v for r in rows for v in (r.get("identity") or {}).values()]
        return {
            "people": len(marks),
            "same": round(marks.count("same") / len(marks), 2) if marks else None,
            "different": marks.count("different"),
            "absent": marks.count("absent"),
            "unsure": marks.count("unsure"),
        }

    single = [s for s in shots if len(s.get("identity") or {}) <= 1]
    multi = [s for s in shots if len(s.get("identity") or {}) >= 2]
    return {
        "all": rate(shots),
        "single_character_shots": rate(single),
        "multi_character_shots": rate(multi),
        "people_count_ok": sum(
            1 for s in shots if s.get("people_expected") == s.get("people_seen")
        ),
        "framing_ok": sum(1 for s in shots if s.get("framing_ok")),
        "judged": len(shots),
    }
