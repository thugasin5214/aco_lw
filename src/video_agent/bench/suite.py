"""One-click benchmark suite: run every benchmark you have (or a chosen subset) against one local
model, e.g. after downloading or fine-tuning a model, and compare models side by side.

A suite switches aco's local model through the daemon (`/api/llm/use`: memory check, waits for
answers to finish), runs the chosen benchmarks one after another as child processes, records
each item's outputs and headline scores in `data/bench/suites/<suite>/suite.json`, and switches
back to the previous model at the end.

- Video items run aco's own bench (`va bench run`) and submit real renders on ComfyUI.
- Paperwork, documents and writing items run the standalone local-assistant-bench checkout
  (`bench_lab_dir`) with `uv run`, pointed at the server aco loaded the model on (LM Studio, or
  aco's MLX server for `mlx:` models). aco's `/api/system` is their guard: a local trial refuses
  to start while aco renders or has queued work. Their data is synthetic.
- Online agents (codex / claude) and online judges run only when asked for.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .. import mlx_server
from ..config import load

GROUPS = {
    "paperwork": "Paperwork agent (local-assistant-bench; synthetic dossiers, Docker sandbox)",
    "documents": "Long documents (local-assistant-bench; questions over long synthetic documents)",
    "writing": "Writing from sources (local-assistant-bench; 30 held-out drafting cases)",
    "video": "Video agent (aco-bench briefs; real renders on ComfyUI)",
}
ONLINE = ("codex", "claude")
JUDGED = ("paperwork", "documents", "writing")  # groups whose scoring calls the online judges


def lab_dir(cfg) -> Path:
    return Path(cfg.bench_lab_dir).expanduser()


def catalog(cfg=None) -> list[dict]:
    """Every benchmark item this machine has. est_min is an estimate (估算), not measured."""
    cfg = cfg or load()
    py = sys.executable
    items = []
    lab = lab_dir(cfg)
    if (lab / "pyproject.toml").is_file():
        cases = ["parent-visitor"]  # the runner's built-in controlled case (the reported one)
        for path in sorted((lab / "paperwork" / "immigration").glob("*.json")):
            try:
                if json.loads(path.read_text()).get("controlled") and path.stem not in cases:
                    cases.append(path.stem)
            except ValueError:
                continue
        for case in cases:
            items.append(
                {
                    "id": f"paperwork:{case}",
                    "group": "paperwork",
                    "name": f"{case} — sandbox tools, autonomous + staged, fills the official form",
                    "needs": ["docker", "local_llm"],
                    "est_min": 60,
                    "kind": "paperwork",
                    "case": case,
                }
            )
        items.append(
            {
                "id": "documents",
                "group": "documents",
                "name": "DocBench — long documents and interview verdicts, 3 runs per task",
                "needs": ["local_llm"],
                "est_min": 90,
                "kind": "documents",
            }
        )
        items.append(
            {
                "id": "writing",
                "group": "writing",
                "name": "Writing from sources — draft the held-out cases (dev cases if absent), two judge passes",
                "needs": ["local_llm"],
                "est_min": 30,
                "kind": "writing",
            }
        )
    from .cases import all_cases

    for c in all_cases(cfg.data_dir / "bench" / "cases"):
        items.append(
            {
                "id": f"video:{c.id}",
                "group": "video",
                "name": f"{c.id} — {c.title}",
                "needs": ["aco_idle", "comfyui", "local_llm"],
                "est_min": 60 if c.id.startswith("vahbench") else 45,
                "kind": "video",
                "cmd": [py, "-m", "video_agent.cli", "bench", "run", c.id, "--brain", "local"],
            }
        )
    return items


def endpoint(cfg, model: str) -> dict:
    """Where the loaded local model answers: base URL (without /v1) and the id requests use."""
    if mlx_server.is_mlx(model):
        return {"base": mlx_server.url(), "server_model": mlx_server.server_model(model)}
    return {"base": cfg.lms_url.rstrip("/"), "server_model": model}


def _writing_cases(lab: Path, out: Path) -> Path:
    """The 30 held-out writing cases as one file (dev cases when the held-out set is absent)."""
    held, split = (
        lab / "heldout" / "grounded" / "cases.jsonl",
        lab / "heldout" / "grounded" / "split.json",
    )
    if not (held.is_file() and split.is_file()):
        return lab / "grounded" / "cases" / "dev.jsonl"
    ids = set(json.loads(split.read_text())["heldout_ids"])
    rows = [
        ln for ln in held.read_text().splitlines() if ln.strip() and json.loads(ln)["id"] in ids
    ]
    out.write_text("\n".join(rows) + "\n")
    return out


def steps(spec: dict, ctx: dict, cfg) -> list[dict]:
    """The commands of one item: [{cmd, cwd, stdout?}]. ctx: model, agents, judges, seconds, out."""
    if spec["kind"] == "video":
        return [{"cmd": list(spec["cmd"]), "cwd": str(Path(__file__).resolve().parents[3])}]
    lab, ep, out = lab_dir(cfg), endpoint(cfg, ctx["model"]), Path(ctx["out"])
    uv = ["uv", "run", "--project", str(lab), "python"]
    judges = ctx["judges"]
    if spec["kind"] == "paperwork":
        return [
            {
                "cmd": [
                    *uv,
                    "-m",
                    "paperbench.controlled",
                    "run",
                    "--case",
                    spec["case"],
                    "--agents",
                    ",".join(ctx["agents"]),
                    "--local-model",
                    ctx["model"],
                    "--local-base-url",
                    ep["base"],
                    "--local-server-model",
                    ep["server_model"],
                    "--guard-url",
                    f"http://127.0.0.1:{cfg.web_port}/api/system",
                    "--judges",
                    ",".join(judges) or "none",
                    "--seconds",
                    str(ctx["seconds"]),
                ],
                "cwd": str(lab / "paperwork"),
            }
        ]
    if spec["kind"] == "documents":
        doc = [*uv, "documents/docbench.py"]
        label = _slug(ctx["model"])
        st = [
            {
                "cmd": [
                    *doc,
                    "answer",
                    "--who",
                    f"local:{ep['server_model']}",
                    "--label",
                    label,
                    "--reps",
                    "3",
                    "--base-url",
                    ep["base"] + "/v1",
                    "--out",
                    str(out),
                ],
                "cwd": str(lab),
            }
        ]
        if "claude" in judges:  # the documents judge is Claude Code
            st += [
                {"cmd": [*doc, "judge", "--out", str(out)], "cwd": str(lab)},
                {"cmd": [*doc, "summary", "--out", str(out)], "cwd": str(lab)},
            ]
        return st
    # writing
    cases = _writing_cases(lab, out / "cases.jsonl")
    gb = [*uv, "-m", "groundbench"]
    c = ["--cases", str(cases)]
    st = [
        {
            "cmd": [
                *gb,
                "draft",
                *c,
                "--model",
                ep["server_model"],
                "--base-url",
                ep["base"] + "/v1",
                "--out",
                str(out / "drafts.jsonl"),
            ],
            "cwd": str(lab),
        }
    ]
    if "claude" in judges:  # writing drafts are judged by Opus
        d = ["--drafts", str(out / "drafts.jsonl")]
        st += [
            {"cmd": [*gb, "judge", *c, *d, "--out", str(out / f"v{i}.jsonl")], "cwd": str(lab)}
            for i in (1, 2)
        ]
        st.append(
            {
                "cmd": [
                    *gb,
                    "score",
                    *c,
                    *d,
                    "--verdicts",
                    str(out / "v1.jsonl"),
                    str(out / "v2.jsonl"),
                ],
                "cwd": str(lab),
                "stdout": str(out / "score.json"),
            }
        )
    return st


def suites_dir(cfg=None) -> Path:
    return (cfg or load()).data_dir / "bench" / "suites"


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", s)[:60]


def _runs(cfg) -> set[str]:
    out = set()
    for sub in ("runs", "experiments"):
        d = cfg.data_dir / "bench" / sub
        if d.exists():
            out |= {str(p) for p in d.iterdir() if p.is_dir()}
    return out


def headline(path: Path) -> dict:
    """The few numbers worth comparing across models, from whatever a run folder holds."""

    def read(p):
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return {}

    if (path / "manifest.json").exists():  # controlled experiment batch
        rows = read(path / "report.json") or []
        return {
            f"{r['brain'].replace('-controlled', '')}/{r['mode']}": {
                "outcome": r.get("outcome"),
                "diagnostic": r.get("diagnostic"),
                "workflow": r.get("workflow"),
                "seconds": r.get("wall_s"),
                "accuracy": r.get("accuracy"),
            }
            for r in rows
        }
    s, info = read(path / "score.json"), read(path / "run.json")
    out = {"outcome": info.get("outcome") or ("scored" if s else "unscored")}
    if "diagnostic_percent" in s:
        out["diagnostic"] = s["diagnostic_percent"]
    if (s.get("judge") or {}).get("overall"):
        out["judge"] = s["judge"]["overall"].get("score")
    if (s.get("accuracy") or {}).get("gate"):
        out["accuracy"] = s["accuracy"]["gate"]
    if isinstance(s.get("time"), dict):
        out["seconds"] = s["time"].get("wall_s")
    return out


def lab_headline(spec: dict, out: Path, log: Path) -> tuple[list[str], dict]:
    """Outputs and headline numbers of a local-assistant-bench item."""

    def read(p):
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return {}

    if spec["kind"] == "paperwork":  # the batch folder is the last line the runner prints
        lines = log.read_text(errors="replace").splitlines() if log.exists() else []
        batch = next((ln.strip() for ln in reversed(lines) if Path(ln.strip()).is_dir()), None)
        return ([batch], {Path(batch).name: headline(Path(batch))}) if batch else ([], {})
    if spec["kind"] == "documents":
        scores = {}
        for label, rows in (read(out / "summary.json") or {}).items():
            sc = [r["score"] for r in rows if r.get("score") is not None]
            scores[label] = {
                "score": round(sum(sc) / len(sc), 1) if sc else None,
                "seconds": round(sum(r["total_s"] for r in rows) / max(1, len(rows)), 1),
                "fabrications": sum(r.get("fabrications") or 0 for r in rows),
                "outcome": f"{len(rows)} answers",
            }
        return [str(out)], scores
    s = read(out / "score.json")
    if not s:
        n = sum(1 for _ in (out / "drafts.jsonl").open()) if (out / "drafts.jsonl").exists() else 0
        return [str(out)], {"writing": {"outcome": f"{n} drafts, not judged"}}
    return [str(out)], {
        "writing": {
            "clean": s.get("clean_rate"),
            "unsupported": s.get("unsupported_per_draft"),
            "coverage": s.get("coverage"),
        }
    }


class Suite:
    def __init__(self, path: Path):
        self.path = path

    @property
    def file(self) -> Path:
        return self.path / "suite.json"

    def read(self) -> dict:
        return json.loads(self.file.read_text())

    def write(self, d: dict) -> None:
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False))
        tmp.replace(self.file)


def plan(
    model: str,
    only: list[str] | None,
    agents: list[str],
    cfg=None,
    judges: list[str] | tuple = ("claude", "codex"),
) -> dict:
    """What a run would do, without doing it."""
    cat = catalog(cfg)
    picked = [
        i
        for i in cat
        if not only
        or i["id"] in only
        or i["group"] in only
        or any(o.endswith("*") and i["id"].startswith(o[:-1]) for o in only)
    ]
    if only and not picked:
        raise ValueError(f"no benchmark matches {only}")
    # online use: agents play paperwork only; paperwork's judge panel is `judges`, documents and
    # writing are judged by Claude
    paper = any(i["group"] == "paperwork" for i in picked)
    judged = any(i["group"] in JUDGED for i in picked)
    return {
        "model": model,
        "agents": agents,
        "items": [{k: i[k] for k in ("id", "group", "name", "needs", "est_min")} for i in picked],
        "est_min": sum(i["est_min"] for i in picked),
        "renders": any(i["group"] == "video" for i in picked),
        "online": sorted(
            {a for a in agents if a in ONLINE and paper}
            | {j for j in judges if paper or (j == "claude" and judged)}
        ),
    }


def active(cfg=None) -> dict | None:
    """The suite that is running now, if any."""
    d = suites_dir(cfg)
    for p in sorted(d.glob("*/suite.json"), reverse=True) if d.exists() else []:
        s = json.loads(p.read_text())
        if s.get("state") in ("running", "stopping") and _alive(s.get("pid")):
            return s
    return None


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _api(cfg) -> httpx.Client:
    return httpx.Client(base_url=f"http://127.0.0.1:{cfg.web_port}", timeout=60)


def _use_model(cfg, model: str, log) -> str | None:
    """Switch aco's local model through the daemon and make sure it is loaded (the controlled
    local adapter refuses an unloaded model); returns the previous one."""
    with _api(cfg) as api:
        prev = api.get("/api/llm").raise_for_status().json().get("model")
        target = model or prev
        log(f"aco local model {prev} -> {target} (load)")
        r = api.post("/api/llm/use", json={"model": target, "wait": True}, timeout=1800)
        if r.status_code >= 400:
            raise RuntimeError(f"could not use {target}: {r.text[:300]}")
        out = r.json()
        if out.get("state") == "error" or (out.get("job") or {}).get("state") == "error":
            raise RuntimeError(f"could not load {target}: {(out.get('job') or out).get('error')}")
        return prev


def run(
    model: str,
    only: list[str] | None,
    agents: list[str],
    restore: bool = True,
    seconds: int = 1800,
    cfg=None,
    judges: list[str] | tuple = ("claude", "codex"),
) -> Path:
    cfg = cfg or load()
    if (a := active(cfg)) is not None:
        raise RuntimeError(f"suite {a['id']} is already running")
    p = plan(model, only, agents, cfg, judges)
    by_id = {i["id"]: i for i in catalog(cfg)}
    sid = f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(model or 'current')}"
    suite = Suite(suites_dir(cfg) / sid)
    (suite.path / "logs").mkdir(parents=True)
    state = {
        "id": sid,
        "pid": os.getpid(),
        "state": "running",
        "started": time.time(),
        "model": model,
        "agents": agents,
        "restore": restore,
        "prev_model": None,
        "items": [{"id": i["id"], "name": i["name"], "status": "pending"} for i in p["items"]],
    }
    suite.write(state)
    log_f = (suite.path / "suite.log").open("a")

    def log(msg):
        log_f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
        log_f.flush()

    stop = {"now": False}

    def on_term(*_):
        stop["now"] = True
        child = state.get("child")
        if child:
            try:
                os.killpg(child, signal.SIGTERM)
            except OSError:
                pass

    signal.signal(signal.SIGTERM, on_term)
    try:
        state["prev_model"] = _use_model(cfg, model, log)
        with _api(cfg) as api:
            model = model or api.get("/api/llm").json().get("model")
        state["model"] = model
        suite.write(state)
        for it in state["items"]:
            if stop["now"]:
                it["status"] = "skipped"
                continue
            spec = by_id[it["id"]]
            out = suite.path / "out" / _slug(it["id"])
            out.mkdir(parents=True, exist_ok=True)
            ctx = {
                "model": model,
                "agents": agents,
                "judges": list(judges),
                "seconds": seconds,
                "out": out,
            }
            cmds = steps(spec, ctx, cfg)
            before = _runs(cfg)
            it.update(
                status="running",
                started=time.time(),
                cmd=[c["cmd"] for c in cmds],
                log=str(suite.path / "logs" / f"{_slug(it['id'])}.log"),
            )
            suite.write(state)
            log(f"start {it['id']}")
            rc = 0
            for c in cmds:
                if stop["now"]:
                    break
                with open(it["log"], "a") as lf:
                    lf.write(f"$ {' '.join(c['cmd'])}\n")
                    lf.flush()
                    target = open(c["stdout"], "w") if c.get("stdout") else lf  # noqa: SIM115
                    try:
                        proc = subprocess.Popen(
                            c["cmd"],
                            stdout=target,
                            stderr=lf,
                            stdin=subprocess.DEVNULL,
                            start_new_session=True,
                            cwd=c["cwd"],
                        )
                        state["child"] = proc.pid
                        suite.write(state)
                        rc = proc.wait()
                    finally:
                        if target is not lf:
                            target.close()
                state.pop("child", None)
                if rc != 0:
                    break
            if spec["kind"] == "video":
                new = sorted(_runs(cfg) - before)
                scores = {Path(r).name: headline(Path(r)) for r in new}
            else:
                new, scores = lab_headline(spec, out, Path(it["log"]))
            it.update(
                ended=time.time(),
                rc=rc,
                runs=new,
                status="stopped" if stop["now"] else ("done" if rc == 0 else "failed"),
                scores=scores,
            )
            suite.write(state)
            log(f"end {it['id']} rc={rc} runs={len(new)}")
    except Exception as e:  # noqa: BLE001 — recorded in the suite; the CLI exits non-zero
        state["error"] = str(e)
        log(f"error: {e}")
    finally:
        if restore and state.get("prev_model") and state["prev_model"] != state.get("model"):
            try:
                _use_model(cfg, state["prev_model"], log)
            except Exception as e:  # noqa: BLE001
                log(f"could not restore {state['prev_model']}: {e}")
        state.update(
            state="stopped" if stop["now"] else ("failed" if state.get("error") else "done"),
            ended=time.time(),
        )
        suite.write(state)
        log_f.close()
    return suite.path


def stop(sid: str | None = None, cfg=None) -> dict:
    s = active(cfg)
    if s is None or (sid and s["id"] != sid):
        raise RuntimeError("no running suite")
    os.kill(int(s["pid"]), signal.SIGTERM)
    return {"id": s["id"], "stopping": True}


def spawn(
    model: str, only: list[str] | None, agents: list[str], restore: bool = True, cfg=None
) -> dict:
    """Start `run` in a detached process (for the console); returns its plan."""
    cfg = cfg or load()
    if (a := active(cfg)) is not None:
        raise RuntimeError(f"suite {a['id']} is already running")
    p = plan(model, only, agents, cfg)
    cmd = [
        sys.executable,
        "-m",
        "video_agent.bench.suite",
        "run",
        "--model",
        model or "",
        "--agents",
        ",".join(agents),
    ]
    if only:
        cmd += ["--only", ",".join(only)]
    if not restore:
        cmd.append("--keep-model")
    suites_dir(cfg).mkdir(parents=True, exist_ok=True)
    with open(suites_dir(cfg) / "launcher.log", "a") as out:
        subprocess.Popen(
            cmd,
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            cwd=str(Path(__file__).resolve().parents[3]),
        )
    return p


def listing(limit: int = 30, cfg=None) -> list[dict]:
    d = suites_dir(cfg)
    out = []
    for p in sorted(d.glob("*/suite.json"), reverse=True)[:limit] if d.exists() else []:
        s = json.loads(p.read_text())
        if s.get("state") in ("running", "stopping") and not _alive(s.get("pid")):
            s["state"] = "interrupted"
        out.append(s)
    return out


def compare_rows(suites: list[dict]) -> dict:
    """One row per benchmark item, one column per suite (model): a short score per cell."""
    cols = [x for x in suites if x.get("items")]
    ids = list(dict.fromkeys(i["id"] for x in cols for i in x["items"]))

    def cell(x, iid):
        it = next((i for i in x["items"] if i["id"] == iid), None)
        if it is None:
            return ""
        parts = []
        for h in (it.get("scores") or {}).values():
            subs = h.items() if h and all(isinstance(v, dict) for v in h.values()) else [("", h)]
            for name, v in subs:
                bits = [
                    f"{k} {v[k]}"
                    for k in (
                        "accuracy",
                        "diagnostic",
                        "workflow",
                        "judge",
                        "score",
                        "clean",
                        "coverage",
                    )
                    if v.get(k) is not None
                ]
                parts.append(
                    (f"{name}: " if name else "") + (", ".join(bits) or str(v.get("outcome")))
                )
        return "; ".join(parts) or it.get("status", "")

    return {
        "cols": [{"id": x["id"], "model": x.get("model"), "state": x.get("state")} for x in cols],
        "rows": [{"id": iid, "cells": [cell(x, iid) for x in cols]} for iid in ids],
    }


def compare(suites: list[dict]) -> str:
    t = compare_rows(suites)
    head = ["benchmark", *[f"{c['model']} ({c['id'][:15]})" for c in t["cols"]]]
    md = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    md += ["| " + " | ".join([r["id"], *r["cells"]]) + " |" for r in t["rows"]]
    return "\n".join(md)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["list", "plan", "run", "status", "stop", "compare"])
    ap.add_argument("--model", default="", help="LM Studio model key; empty = aco's current one")
    ap.add_argument(
        "--only", default="", help="comma list of item ids, groups or prefixes like paperwork:*"
    )
    ap.add_argument("--agents", default="local", help="for paperwork items: local[,codex,claude]")
    ap.add_argument("--keep-model", action="store_true", help="do not switch back afterwards")
    ap.add_argument("--seconds", type=int, default=1800)
    ap.add_argument(
        "--judges",
        default="claude,codex",
        help="online judges (paperwork panel; documents / writing use claude); none = local only, unscored",
    )
    a = ap.parse_args()
    only = [x for x in a.only.split(",") if x] or None
    agents = [x for x in a.agents.split(",") if x]
    if a.action == "list":
        for i in catalog():
            print(f"{i['id']:32} {i['group']:12} ~{i['est_min']:>3} min  {i['name']}")
    elif a.action == "plan":
        judges = [j for j in a.judges.split(",") if j and j != "none"]
        print(json.dumps(plan(a.model, only, agents, judges=judges), indent=2, ensure_ascii=False))
    elif a.action == "run":
        judges = [j for j in a.judges.split(",") if j and j != "none"]
        print(
            run(a.model, only, agents, restore=not a.keep_model, seconds=a.seconds, judges=judges)
        )
    elif a.action == "status":
        print(json.dumps(listing(5), indent=2, ensure_ascii=False))
    elif a.action == "stop":
        print(json.dumps(stop()))
    else:
        print(compare(listing()))


if __name__ == "__main__":
    main()
