"""Agent runtime (A1 + A2): the LLM emits tool calls, the orchestrator executes them, results go back to the LLM when resources allow.

One run:
    your words → [LLM → tool_calls → orchestrator executes → result stored]* → final reply
Every message (user / assistant+tool_calls / tool) is stored verbatim: keeps the prefix cache extend-only and lets a run continue after a crash.

Pause and resume (a run holds no thread; all state is in the database):
- waiting_resources: all results are in, but now is not a good time to wake the LLM (a video render holds the memory) → resume when the render ends.
- waiting_event: waiting for a round to finish rendering (wait_for_round) → resume with the result when that round enters review.
- waiting_user: waiting for your approval (pick / lock / unmeasured video tier) or an answer → resume when you press a button or reply.

Tool classes: read-only (immediate), action (via Studio, with idempotency records), wait (woken by events), needs approval (buttons).
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import jsonschema

from .assets import LoraCatalog
from .freevideo import FreeVideoError
from .i18n import tr
from .mcp_client import MCPError
from .planner import AGENT_CLIS, ONLINE_APIS, load_rules
from .policy import Policies, classify_round, still_running
from .production import ProductionError
from .render import ParamError
from .studio import StudioError

log = logging.getLogger("aco_lw.agent")
TERMINAL_RUN = {"done", "failed", "cancelled"}
MAX_RESULT_CHARS = 4000
FREEVIDEO_ENV = (
    "## FreeVideo agent\nYou are the FreeVideo agent for this request: make the video with the "
    "`freevideo` MCP tools (read its guide / schema first; plan before generating; prefer drafts "
    "before long or high-quality renders). FreeVideo queues and runs generation itself. Use the "
    "aco_lw tools to talk to the user: `send_file` for results to look at, `ask_user` for "
    "decisions, `run_command` / `load_skill` / `mcp_call` for downloads and research. Finish with "
    "a short report: what you made, where it is (FreeVideo library / project) and what to decide next."
)


def _json_args(raw: str | None) -> str:
    """Tool-call arguments as a JSON object string; anything else becomes "{}" (old truncated calls)."""
    try:
        if isinstance(json.loads(raw or ""), dict):
            return raw
    except json.JSONDecodeError:
        pass
    return "{}"


# ---------------- tool definitions ----------------
@dataclass
class Done:
    result: dict


@dataclass
class Pending:
    kind: str  # event | approval | user
    key: str  # round:<id> | approval:<msg id filled in by the runtime> | ask:<run id>
    message: str | None = None  # message sent to you (approval / question)
    buttons: list | None = None
    on_approve: dict | None = None  # action to run once approved {"tool": ..., "args": ...}
    info: dict = field(default_factory=dict)
    # background work started only after the waiting message is stored (so an early result is not
    # lost)
    start: Callable[[], None] | None = None
    # the "always allow" rule for this approval (e.g. cmd:ffmpeg, mcp:exa.web_search_exa)
    rule: str | None = None
    # whether bypass mode may skip it (installing nodes / downloading models may not: hard rule,
    # always asks)
    bypassable: bool = True


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    kind: str  # read | act | wait | approval | user
    handler: Callable


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


S = {"type": "string"}
I = {"type": "integer"}
N = {"type": "number"}
B = {"type": "boolean"}

LLM_CMD = re.compile(r"\b(?:lms\s+load|va\s+llm\s+(?:use|load|reload))\s+([^\s;&|]+)?")


def command_estimate(cmd: str, a: dict, need_gib=None) -> dict:
    """Memory the command will use: the agent's own estimate (memory_gib / exclusive), or — for
    loading an LLM — the model size (more reliable). `va llm` switches are gated by the daemon itself."""
    est = {
        "gib": float(a.get("memory_gib") or 0),
        "exclusive": bool(a.get("exclusive")),
        "minutes": a.get("minutes"),
        "source": "agent" if a.get("memory_gib") or a.get("exclusive") else None,
        "gate": True,
    }
    m = LLM_CMD.search(cmd)
    if m:
        if "va" in m.group(0).split()[0]:
            est["gate"] = False  # LLMControl checks memory, waits for answers, unloads the old one
        if need_gib and m.group(1):
            # unknown model: keep the agent's estimate
            with contextlib.suppress(Exception):
                est["gib"], est["source"] = need_gib(m.group(1)), "model size"
    return est


def need_gib_fn(rt):
    ctl = getattr(rt, "llm_control", None)
    return (lambda name: ctl.need_gib(ctl.resolve(name))) if ctl else None


def gated_command(rt, ctx, a, key):
    """An approved command: wait until resources allow (by its estimate), run it, release."""
    tb, rm = rt.toolbox, rt.studio.orch.resources
    timeout = int(a.get("timeout_s") or 600)
    est = command_estimate(a["command"], a, need_gib_fn(rt))
    if not est["gate"] or not (est["gib"] or est["exclusive"]):
        return tb.run_command(ctx["run_id"], a["command"], timeout)
    label = a["command"].strip().splitlines()[0][:60]
    gate = rm.admit_command(key, est["gib"], est["exclusive"], label)
    info = {**{k: v for k, v in est.items() if k != "gate"}, **gate}
    if not gate["ok"]:
        return {"error": f"not started: {gate['reason']}", "resources": info}
    try:
        out = tb.run_command(ctx["run_id"], a["command"], timeout)
    finally:
        rm.command_done(key)
    return {**out, "resources": info}


def _round_view(store, rnd: dict) -> dict:
    tasks = store.round_tasks(rnd["id"])
    return {
        "round_id": rnd["id"],
        "state": rnd["state"],
        "template": rnd["template"],
        "tier": rnd["tier"],
        "title": rnd["title"],
        "decision": rnd["decision"] or None,
        "prompt": (rnd["base_params"].get("prompt") or "")[:600],
        "candidates": [
            {
                "idx": t["idx"],
                "task_id": t["id"],
                "state": t["state"],
                "outputs": [o["kind"] for o in t["outputs"]],
                "error": t["error"],
                "exec_s": (t["metrics"] or {}).get("exec_s"),
                "seed": t["params"].get("seed"),
            }
            for t in tasks
        ],
    }


VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v")


# the same call (same tool, same arguments) in this many assistant turns in a row is refused: a
# local model can loop on one command until the step budget is gone
REPEAT_LIMIT = 3
REPEAT_ERROR = (
    "not run: you made this exact call 3 times in a row and the result will not change. "
    "Try a different approach, or tell the user what is missing."
)
# after this many refused repeats in one run the agent is stuck: it gets one more turn to judge for
# itself and tell the user (ask for help, or say it cannot be done); then the run ends
STUCK_LIMIT = 3
STUCK_NOTE = (
    "## Stop: you are stuck\n"
    "Your repeated calls were refused {n} times; more attempts will not help. Do not call any "
    "tool now. Reply to the user: what you were trying to do, what you tried, why it is not "
    "working, and then either ask them for exactly what you need, or say plainly that you cannot "
    "do this with the tools you have."
)


def attachment_note(attachments: list[dict] | None) -> str:
    """How uploads the user attached are shown to the LLM: the exact @upload id to use."""
    out = ""
    for a in attachments or []:
        name = a.get("name", "")
        kind = "video" if name.lower().endswith(VIDEO_EXT) else "image"
        out += f"\n[attached {kind} @upload:{a['id']} {name}]"
    return out


STEERABLE = ("running", "waiting_event", "waiting_resources", "waiting_user")
NEW_REQUEST = ("新需求", "新任务", "new request", "new task")


def steer_key(run_id: str) -> str:
    return f"steer:{run_id}"


def still_running_view(store, rnd: dict) -> dict:
    tasks = store.round_tasks(rnd["id"])
    elapsed = [round(time.time() - t["created"]) for t in tasks if still_running(t)]
    return {
        **_round_view(store, rnd),
        "outcome": "still_running",
        "elapsed_s": max(elapsed) if elapsed else None,
        "hint": "Our watch timed out but ComfyUI is still rendering this. wait_for_round again to "
        "keep waiting (you are woken when it lands), or stop_round to stop it and change plan.",
    }


def _tier_view(tier) -> dict:
    """A tier for the agent: its values plus orientation and seconds, so it can match the
    requested aspect ratio and length."""
    v = dict(tier.values())
    w, h = v.get("width"), v.get("height")
    if isinstance(w, int) and isinstance(h, int):
        v["orientation"] = "portrait" if h > w else "landscape" if w > h else "square"
    return {**v, "measured": tier.verified}


def park_reason(why: str) -> str:
    """llm_admit's internal reason → one human-readable sentence."""
    if "film" in why:
        return tr("park_film")
    if "render" in why:
        return tr("park_render")
    if "pressure" in why:
        return tr("park_pressure")
    return why


def explicit_pick(text: str, idx: int) -> bool:
    """You named which candidate to pick / lock explicitly in your message (e.g. "就用 #2", "2号锁成角色")."""
    t = text.lower()
    named = re.search(rf"(#\s*{idx}\b|{idx}\s*号|no\.?\s*{idx}\b|number\s*{idx}\b)", t)
    verbs = ("选", "锁", "用", "就要", "pick", "lock", "use", "choose", "select")
    return bool(named) and any(v in t for v in verbs)


def stage_key(production_id: str, stage: str) -> str:
    """Event key an agent run waits on while a production stage is running."""
    return f"stage:{production_id}:{stage}"


def production_key(production_id: str) -> str:
    """Event key an agent run waits on until the production needs someone (review, failure,
    a confirm stage) or is done — i.e. until no stage is running."""
    return f"production:{production_id}"


def production_busy(plan: dict) -> bool:
    return any(s["state"] == "active" for s in plan["stages"])


def production_result(plan: dict) -> dict:
    """What a waiting agent gets back once nothing runs in the production any more."""
    return {
        "production_id": plan["production"]["id"],
        "state": plan["production"]["state"],
        "next_action": plan["next_action"],
        "done": plan["done"],
        "stages": [
            {"id": s["id"], "state": s["state"]}
            | (
                {"problems": [i.get("note") for i in s["items"] if i.get("note")][:3]}
                if s["state"] in ("failed", "invalid")
                else {}
            )
            for s in plan["stages"]
        ],
    }


def stage_result(plan: dict, stage: str) -> dict:
    """What a waiting agent gets back when a stage stops running: its state, the problem if any,
    and the plan's next action."""
    s = next((x for x in plan["stages"] if x["id"] == stage), None) or {}
    problems = [
        {k: i.get(k) for k in ("key", "state", "note") if i.get(k)}
        for i in s.get("items", [])
        if i.get("state") in ("failed", "invalid", "rejected")
    ]
    return {
        "production_id": plan["production"]["id"],
        "stage": stage,
        "state": s.get("state"),
        "counts": s.get("counts"),
        "problems": problems,
        "next_action": plan["next_action"],
        "stages": [{"id": x["id"], "state": x["state"]} for x in plan["stages"]],
    }


def build_tools(rt: AgentRuntime) -> dict[str, Tool]:
    studio, store = rt.studio, rt.studio.store

    def get_status(ctx, a):
        rm = studio.orch.resources
        snap = rm.snap()
        plan = rm.plan(store.by_state("draft"))[:6]
        return Done(
            {
                "memory_free_gib": snap["avail_gib"],
                "pressure": snap["pressure"],
                "render_active": rm.render_active,
                "queued": len(store.by_state("draft")),
                "queue_eta": [
                    {
                        "task_id": p["task_id"],
                        "template": p["template"],
                        "tier": p["tier"],
                        "est_s": p["exec_s"],
                    }
                    for p in plan
                ],
                "llm_mode": rt.planner.mode,
            }
        )

    def list_templates(ctx, a):
        out = []
        for t in studio.orch.registry.builtin_and_user().values():
            out.append(
                {
                    "name": t.name,
                    "kind": t.kind,
                    "title": t.title,
                    "tiers": {k: _tier_view(v) for k, v in t.tiers.items()},
                    "sampling": sorted(t.sampling),
                    "params": [n for n in t.slots if n not in ("width", "height", "seconds")],
                }
            )
        return Done({"templates": out})

    def get_project(ctx, a):
        pid = ctx["project_id"]
        pack = store.pack(pid)
        return Done(
            {
                "project": store.get_project(pid)["name"],
                "baseline_pack": {
                    r: {"task_id": x["task_id"], "kind": x["kind"]}
                    for r, x in (pack["assets"] if pack else {}).items()
                },
                "memory": [m["text"] for m in store.memories(pid, "active")],
                "rounds": [_round_view(store, r) for r in store.rounds(pid)[:6]],
            }
        )

    def get_round(ctx, a):
        rnd = store.get_round(a["round_id"])
        if rnd is None:
            return Done({"error": f"round {a['round_id']} not found"})
        return Done(_round_view(store, rnd))

    def queue_round(ctx, a):
        tpl = studio.orch.registry.template(a["template"])
        params = {"prompt": a["prompt"]} if a.get("prompt") else {}
        if a.get("image"):
            params["image"] = a["image"]
        if a.get("seed"):
            params["seed"] = a["seed"]
        params.update(a.get("params") or {})
        tier = a.get("tier") or None
        if tier and tier not in tpl.tiers:
            return Done({"error": f"unknown tier {tier}; options: {list(tpl.tiers)}"})
        unmeasured = bool(tier) and not tpl.tiers[tier].verified
        from .daemon import explicit_tier

        rule = rt.policies.approval("queue_round", "unmeasured_video")
        named = explicit_tier(ctx["origin_text"], tier) if tier else False
        est = studio.orch.resources.estimator.estimate(tpl, tier) if unmeasured else None
        # no measurement to scale from at all: the time is unknown, so it counts as over budget
        minutes = est.exec_s * (a.get("n") or 1) / 60 if est and est.source != "default" else 1e9
        # over_budget: an unmeasured tier only asks when its estimated render time is above the
        # budget (the estimate is scaled from the measured tiers of the same template)
        budget = rt.policies.tool("queue_round").get("budget_min", 20)
        if (
            tpl.kind == "video"
            and unmeasured
            and not (rule == "unless_named" and named)
            and not (rule == "over_budget" and (named or minutes <= budget))
            and rule != "never"
        ):
            return Pending(
                "approval",
                "",
                tr(
                    "agent_tier_approval",
                    t=tier,
                    tpl=tpl.name,
                    m=round(minutes) if minutes < 1e9 else "?",
                ),
                on_approve={"tool": "queue_round_approved", "args": a},
                rule=f"round:{tpl.name}",
            )
        return Done(_queue(ctx, a, params, tier, tpl.kind == "image" or unmeasured))

    def _queue(ctx, a, params, tier, allow_unverified):
        rnd = studio.start_round(
            a["template"],
            params,
            a.get("n") or None,
            tier,
            a.get("title"),
            origin=ctx["channel"],
            request=f"agent:{ctx['run_id']}:{ctx['call_id']}",
            parent_round=a.get("parent_round"),
            project_id=ctx["project_id"],
            allow_unverified=allow_unverified,
            sampling=a.get("sampling") or None,
        )
        est = studio.orch.resources.estimator.estimate(
            studio.orch.registry.template(rnd["template"]), rnd["tier"]
        )
        return {
            "round_id": rnd["id"],
            "n": rnd["n"],
            "tier": rnd["tier"],
            "estimated_seconds_each": round(est.exec_s),
        }

    def queue_round_approved(ctx, a):
        params = {"prompt": a["prompt"]} if a.get("prompt") else {}
        if a.get("image"):
            params["image"] = a["image"]
        if a.get("seed"):
            params["seed"] = a["seed"]
        params.update(a.get("params") or {})
        return Done(_queue(ctx, a, params, a.get("tier"), True))

    def wait_for_round(ctx, a):
        rnd = store.get_round(a["round_id"])
        if rnd is None:
            return Done({"error": f"round {a['round_id']} not found"})
        tasks = store.round_tasks(rnd["id"])
        late = not any(t["outputs"] for t in tasks) and any(still_running(t) for t in tasks)
        if rnd["state"] != "generating" and not late:
            return Done(_round_view(store, rnd))
        # still rendering (also after our watch timed out): woken when the result lands
        return Pending("event", f"round:{rnd['id']}")

    def redo_round(ctx, a):
        new = studio.redo(a["round_id"], origin=ctx["channel"])
        return Done({"new_round_id": new["id"], "n": new["n"]})

    def refine_candidate(ctx, a):
        new = studio.refine(
            a["round_id"], a["idx"], {"prompt": a["prompt"]}, a.get("note"), origin=ctx["channel"]
        )
        return Done({"new_round_id": new["id"], "n": new["n"], "kept_seed_of": a["idx"]})

    def stop_round(ctx, a):
        return Done(studio.stop_round(a["round_id"], bool(a.get("delete"))))

    def reject_round(ctx, a):
        rnd = studio.reject(a["round_id"], a.get("note"), origin=ctx["channel"])
        return Done({"round_id": rnd["id"], "state": rnd["state"]})

    def propose_selection(ctx, a):
        rnd = store.get_round(a["round_id"])
        if rnd is None or rnd["state"] != "review":
            return Done({"error": "round is not waiting for review"})
        role = a.get("role") or None
        rule = rt.policies.approval("propose_selection")
        if rule == "never" or (
            rule == "unless_named" and explicit_pick(ctx["origin_text"], a["idx"])
        ):
            # policy allows it / you named it in your message → counts as approved
            return Done(_select(ctx, a))
        txt = tr(
            "agent_select_approval",
            idx=a["idx"],
            t=rnd["title"] or rnd["template"],
            r=(tr("log_lock_suffix", r=role) if role else ""),
            why=a.get("reason") or "",
        )
        return Pending(
            "approval",
            "",
            txt,
            on_approve={"tool": "select_approved", "args": a},
            info={"round_id": rnd["id"]},
        )

    def _select(ctx, a):
        rnd = studio.select(
            a["round_id"], a["idx"], role=a.get("role") or None, origin=ctx["channel"]
        )
        return {"selected": a["idx"], "locked_as": a.get("role"), "round_id": rnd["id"]}

    def select_approved(ctx, a):
        return Done(_select(ctx, a))

    def propose_memory(ctx, a):
        mems = studio.propose_memories([a["text"]], {"run": ctx["run_id"]}, ctx["project_id"])
        for m in mems:
            ctx["say"](
                tr("mem_offer", t=m["text"]),
                [
                    [
                        (tr("mem_remember"), f"m:{m['id']}:accept"),
                        (tr("mem_ignore"), f"m:{m['id']}:ignore"),
                    ]
                ],
            )
        return Done({"proposed": [m["text"] for m in mems], "note": "applies after user confirms"})

    def queue_pipeline(ctx, a):
        steps = a.get("steps") or []
        if not steps:
            return Done({"error": "steps is empty"})
        for st in steps:  # validate everything first, so we do not find a missing template halfway
            studio.orch.registry.template(st["template"])
        rnd = _queue_step(ctx, steps[0], None)
        pipe = {"steps": steps, "index": 0, "rounds": [rnd["id"]]}
        return Pending("event", f"round:{rnd['id']}", info={"pipeline": pipe})

    def _queue_step(ctx, st, prev_round):
        params = {"prompt": st["prompt"]} if st.get("prompt") else {}
        image = st.get("image")
        if image == "@prev" and prev_round:  # the first successful output of the previous step
            ok = next(t for t in store.round_tasks(prev_round) if t["outputs"])
            image = f"@task:{ok['id']}"
        if image:
            params["image"] = image
        return studio.start_round(
            st["template"],
            params,
            st.get("n") or None,
            st.get("tier") or None,
            st.get("title"),
            origin=ctx["channel"],
            request=f"pipeline:{ctx['run_id']}",
            parent_round=prev_round,
            project_id=ctx["project_id"],
            allow_unverified=True,
        )

    rt._queue_step = _queue_step

    def ask_user(ctx, a):
        return Pending("user", f"ask:{ctx['run_id']}", a["question"])

    def delegate_freevideo_approved(ctx, a):
        parent = rt.store.get_run(ctx["run_id"])
        child = rt.delegate_freevideo(
            a["task"], ctx["channel"], ctx["project_id"], parent["session_id"], start=False
        )
        return Pending(
            "event", f"run:{child['id']}", start=lambda: rt._delegate(child, "freevideo")
        )

    def delegate_agent_approved(ctx, a):
        parent = rt.store.get_run(ctx["run_id"])
        child = rt.delegate_to(
            a["agent"], a["task"], ctx["channel"], ctx["project_id"], parent["session_id"], False
        )
        return Pending("event", f"run:{child['id']}", start=lambda: rt._delegate(child, a["agent"]))

    def mcp_call_approved(ctx, a):
        tb = rt.toolbox
        key = f"job:{ctx['run_id']}:{ctx['call_id']}"
        return Pending(
            "event",
            key,
            start=lambda: tb.jobs.start(
                key, lambda: tb.mcp.call(a["server"], a["tool"], a.get("args") or {})
            ),
        )

    def guard_release(ctx, a):
        """You approved a call the data guard flagged: run it. Your approval covered the exact
        call, so the tool's own approval step (run_command, mcp_call...) is not asked again."""
        out = rt.tools[a["name"]].handler(ctx, a["args"])
        if isinstance(out, Pending) and out.kind == "approval" and out.on_approve:
            out = rt.tools[out.on_approve["tool"]].handler(ctx, out.on_approve["args"])
        return out

    def run_command_approved(ctx, a):
        key = f"job:{ctx['run_id']}:{ctx['call_id']}"
        return Pending(
            "event",
            key,
            start=lambda: rt.toolbox.jobs.start(key, lambda: gated_command(rt, ctx, a, key)),
        )

    # ---- production pipeline (stage 3): the agent only reads the plan, runs it as planned or
    # relays your review; no state machine of its own ----
    def _prod():
        prod = getattr(rt, "production", None)
        if prod is None:
            raise ValueError("production engine not available (runs inside va daemon)")
        return prod

    def _plan_view(plan: dict) -> dict:
        return {
            "production_id": plan["production"]["id"],
            "title": plan["production"]["title"],
            "workflow": plan["workflow"]["name"],
            "rules": plan.get("rules"),
            "next_action": plan["next_action"],
            "stages": [
                {"id": s["id"], "state": s["state"], "counts": s["counts"], "confirm": s["confirm"]}
                for s in plan["stages"]
            ],
        }

    def list_workflows(ctx, a):
        return Done(
            {
                "workflows": [
                    {
                        "name": w.name,
                        "title": w.title,
                        "description": w.description,
                        "settings": w.settings,
                        "stages": [s.id for s in w.stages],
                    }
                    for w in _prod().workflows.values()
                ],
                "productions": [
                    {
                        "id": p["id"],
                        "title": p["title"],
                        "workflow": p["workflow"],
                        "state": p["state"],
                    }
                    for p in store.productions(ctx["project_id"])
                ][:10],
            }
        )

    def create_production(ctx, a):
        work = rt.cfg.data_dir / "agent-work" / ctx["run_id"]
        sources = []
        for src in a.get("sources") or []:
            path = src.get("path") if isinstance(src, dict) else None
            if src.get("kind") == "file" and path and not Path(path).expanduser().is_absolute():
                src = {**src, "path": str(work / path)}  # relative to this run's work dir
            sources.append(src)
        text = (a.get("source") or "").strip()
        if text and "\n" not in text and (work / text).is_file():
            # a path to a file of this run passed as the story: hand over the file, not the path
            sources.insert(0, {"kind": "file", "path": str(work / text)})
            text = ""
        source = {"text": text, "sources": sources}
        prod = _prod().create(
            a["workflow"],
            a["title"],
            {"source": source},
            a.get("settings") or {},
            ctx["project_id"],
        )
        if a.get("wait") is False:
            return Done(_plan_view(_prod().plan(prod["id"])))
        # planning stages start on their own: wait until the first one needs the user
        return _until_idle(prod["id"], {"created": prod["id"]})

    def get_production_plan(ctx, a):
        return Done(_plan_view(_prod().plan(a["production_id"])))

    def run_stage(ctx, a):
        p = _prod()
        plan = p.plan(a["production_id"])
        st = next((s for s in plan["stages"] if s["id"] == a["stage"]), None)
        if st and st["confirm"] and not a.get("user_confirmed"):
            return Done(
                {
                    "error": f"stage {a['stage']} needs the user's go-ahead (long renders); "
                    "ask them, then call again with user_confirmed=true"
                }
            )
        pid, stage = a["production_id"], a["stage"]
        if st is None:
            return Done({"error": f"no stage {stage}", "plan": _plan_view(plan)})
        key = stage_key(pid, stage)
        if st["state"] == "active":
            # already running (an LLM stage on long text takes 10-20 min): wait for it, do not
            # queue it again
            return Pending("event", key, info={"production_id": pid, "stage": stage})

        def start():
            try:
                made = p.run_stage(pid, stage, a.get("keys"), a.get("note"), "agent")
            except Exception as e:  # noqa: BLE001 — the refusal goes back to the agent
                rt.resolve(key, {"error": str(e), **stage_result(p.plan(pid), stage)})
                return
            now = p.plan(pid)
            if not made or next(x for x in now["stages"] if x["id"] == stage)["state"] != "active":
                rt.resolve(key, {"started": len(made), **stage_result(now, stage)})

        if a.get("wait") is False:
            made = p.run_stage(pid, stage, a.get("keys"), a.get("note"), "agent")
            return Done({"started": len(made), "plan": _plan_view(p.plan(pid))})
        return Pending("event", key, info={"production_id": pid, "stage": stage}, start=start)

    def _until_idle(pid: str, done: dict):
        """After an action that sets stages running: wait until the production needs someone
        (review / failure / confirm) or is done; return right away when nothing runs."""
        p = _prod()
        if not production_busy(p.plan(pid)):
            return Done({**done, **production_result(p.plan(pid))})
        key = production_key(pid)

        def recheck():  # the stage may have stopped before this wait was stored
            plan = p.plan(pid)
            if not production_busy(plan):
                rt.resolve(key, {**done, **production_result(plan)})

        return Pending("event", key, info={"production_id": pid, **done}, start=recheck)

    def wait_for_production(ctx, a):
        return _until_idle(a["production_id"], {})

    def wait_for_stage(ctx, a):
        p = _prod()
        plan = p.plan(a["production_id"])
        st = next((s for s in plan["stages"] if s["id"] == a["stage"]), None)
        if st is None:
            return Done({"error": f"no stage {a['stage']}", "plan": _plan_view(plan)})
        if st["state"] != "active":
            return Done(stage_result(plan, a["stage"]))
        key = stage_key(a["production_id"], a["stage"])
        return Pending(
            "event", key, info={"production_id": a["production_id"], "stage": a["stage"]}
        )

    def review_stage(ctx, a):
        p = _prod()
        art = p.review(
            a["production_id"],
            a["stage"],
            a["action"],
            a.get("note"),
            None,
            a.get("key") or "main",
            ctx["channel"],
        )
        reviewed = {"artifact": {k: art[k] for k in ("stage", "key", "version", "status")}}
        if a.get("wait") is False:
            return Done({**reviewed, "plan": _plan_view(p.plan(a["production_id"]))})
        # approving / redoing sets the next stages running: wait until they need the user again
        return _until_idle(a["production_id"], reviewed)

    # ---- ComfyUI exploration / building (artokun/comfyui-mcp, scheduled by the orchestrator; see
    # comfy_bridge.py) ----
    def _bridge():
        b = getattr(rt, "comfy", None)
        if b is None:
            raise ValueError("ComfyUI agent tools are not installed (data/tools/comfyui-mcp)")
        return b

    def comfy_catalog(ctx, a):
        return Done(
            {
                "tools": _bridge().catalog(),
                "note": "read = allowed; run = use run_comfy_workflow; approve = asks the user; deny = not allowed",
            }
        )

    def comfy_describe(ctx, a):
        return Done(_bridge().describe(a["tool"]))

    def _run_graph(ctx, graph: dict, title: str | None, images: dict | None = None):
        params = {"graph": json.dumps(graph), "title": title or "agent workflow"}
        if images:
            params["images"] = json.dumps(images)  # node id → local file, uploaded at submit
        rnd = studio.start_round(
            "comfy-raw",
            params,
            1,
            "trial",
            title or "agent workflow",
            origin="agent",
            request=f"comfy:{ctx['run_id']}",
            project_id=ctx["project_id"],
        )
        return {
            "queued_round": rnd["id"],
            "hint": "call wait_for_round with this round_id for the result",
        }

    def comfy(ctx, a):
        from .comfy_bridge import classify, extract_workflow

        tool, args = a["tool"], a.get("args") or {}
        if isinstance(args, str):  # some models send the nested object as a JSON string
            try:
                args = json.loads(args)
            except json.JSONDecodeError as e:
                return Done({"error": f"args is not a JSON object: {e}"})
        if not isinstance(args, dict):
            return Done({"error": "args must be an object"})
        kind = classify(tool, args)
        if kind == "read":
            return Done(_bridge().call(tool, args))
        if kind == "run":
            graph = extract_workflow(tool, args)
            if graph is None:
                return Done(
                    {
                        "error": "runs go through our orchestrator: build an API-format workflow "
                        "(create_workflow), then call run_comfy_workflow with it"
                    }
                )
            return Done(_run_graph(ctx, graph, a.get("title")))
        if kind == "approve":
            txt = tr(
                "comfy_approval",
                t=tool,
                a=json.dumps(args, ensure_ascii=False)[:600],
                why=a.get("reason") or "",
            )
            return Pending(
                "approval",
                "",
                txt,
                on_approve={"tool": "comfy_approved", "args": a},
                bypassable=False,
            )
        return Done(
            {
                "error": f"{tool} {args.get('action') or ''} is not allowed (restart / delete / queue "
                "changes / memory / settings / cloud are reserved for the user)"
            }
        )

    def comfy_approved(ctx, a):
        return Done(_bridge().call(a["tool"], a.get("args") or {}))

    # ---- your saved ComfyUI workflows (comfy_workflows.py): visible, runnable with changes ----
    def _object_info():
        return studio.orch.executors["comfy"].object_info()

    def list_comfy_workflows(ctx, a):
        rows = rt.workflow_catalog.list(_object_info())
        return Done(
            {
                "workflows": rows,
                "hint": "run one with run_comfy_workflow {name, set: {node.input: value}, images: "
                "{node: @upload:ID}}; get_comfy_workflow shows the full graph",
            }
        )

    def get_comfy_workflow(ctx, a):
        from .comfy_workflows import summary

        graph = rt.workflow_catalog.api(a["name"], _object_info(), a.get("set"))
        return Done(
            {
                **rt.workflow_catalog.entry(a["name"]),
                **summary(graph),
                "graph": graph,
            }
        )

    def run_comfy_workflow(ctx, a):
        if a.get("name"):
            graph = rt.workflow_catalog.api(a["name"], _object_info(), a.get("set"))
            title = a.get("title") or a["name"]
        else:
            graph = a.get("workflow")
            if isinstance(graph, str):
                graph = json.loads(graph)
            if not isinstance(graph, dict):
                return Done({"error": "give name (a saved workflow) or workflow (an API graph)"})
            title = a.get("title")
        images = {}
        for nid, ref in (a.get("images") or {}).items():
            if str(nid) not in graph:
                return Done({"error": f"images: no node {nid} in the workflow"})
            images[str(nid)] = str(rt.toolbox.readable(ctx["run_id"], ref))
        return Done(_run_graph(ctx, graph, title, images))

    def update_production_settings(ctx, a):
        prod = _prod().update_settings(a["production_id"], a["settings"])
        return Done({"settings": prod["settings"]})

    round_id = {"round_id": S}
    tools = [
        Tool(
            "get_status",
            "Memory, queue with ETA, active render, LLM mode.",
            _obj({}),
            "read",
            get_status,
        ),
        Tool(
            "list_templates",
            "Available templates, their tiers (resolution × duration; "
            "measured or not) and parameters.",
            _obj({}),
            "read",
            list_templates,
        ),
        Tool(
            "get_project",
            "Current project: baseline pack, confirmed memory, recent rounds with candidates.",
            _obj({}),
            "read",
            get_project,
        ),
        Tool(
            "get_round",
            "One round with its candidates.",
            _obj(round_id, ["round_id"]),
            "read",
            get_round,
        ),
        Tool(
            "queue_round",
            "Queue a round of candidates (renders in the background).",
            _obj(
                {
                    "template": S,
                    "prompt": S,
                    "image": S,
                    "tier": S,
                    "n": I,
                    "seed": I,
                    "title": S,
                    "parent_round": S,
                    "sampling": {
                        "type": "string",
                        "description": "draft (faster sampling, to judge motion / identity), "
                        "preview (FreeVideo: only the half-resolution first pass), standard "
                        "(default). See list_templates → sampling.",
                    },
                    "params": {
                        "type": "object",
                        "description": "other template slots by name, e.g. for freevideo-ref "
                        '{"ref_video": "@upload:ID", "ref_image": "@upload:ID"}',
                    },
                },
                ["template", "prompt"],
            ),
            "act",
            queue_round,
        ),
        Tool(
            "wait_for_round",
            "Wait until a round has finished rendering and get its candidates. "
            "You are paused meanwhile.",
            _obj(round_id, ["round_id"]),
            "wait",
            wait_for_round,
        ),
        Tool(
            "redo_round",
            "Discard a round under review and render it again with new seeds.",
            _obj(round_id, ["round_id"]),
            "act",
            redo_round,
        ),
        Tool(
            "refine_candidate",
            "Keep candidate idx's seed, change the prompt, new round.",
            _obj({"round_id": S, "idx": I, "prompt": S, "note": S}, ["round_id", "idx", "prompt"]),
            "act",
            refine_candidate,
        ),
        Tool(
            "reject_round",
            "Reject a round under review with a note.",
            _obj({"round_id": S, "note": S}, ["round_id"]),
            "act",
            reject_round,
        ),
        Tool(
            "propose_selection",
            "Propose selecting candidate idx (optionally locking it into the "
            "baseline pack as role). The user approves.",
            _obj({"round_id": S, "idx": I, "role": S, "reason": S}, ["round_id", "idx"]),
            "approval",
            propose_selection,
        ),
        Tool(
            "propose_memory",
            "Propose a durable project fact the user stated.",
            _obj({"text": S}, ["text"]),
            "act",
            propose_memory,
        ),
        Tool(
            "queue_pipeline",
            "Run several rounds in order without consulting you between them (per policy): each "
            'step {template, prompt, image, tier, n, title}; image "@prev" uses the previous '
            "step's first output. Returns when all steps finish or one fails.",
            _obj(
                {
                    "steps": {
                        "type": "array",
                        "items": _obj(
                            {"template": S, "prompt": S, "image": S, "tier": S, "n": I, "title": S},
                            ["template", "prompt"],
                        ),
                    }
                },
                ["steps"],
            ),
            "wait",
            queue_pipeline,
        ),
        Tool(
            "list_workflows",
            "Production workflows (e.g. novel-to-film) and this project's productions.",
            _obj({}),
            "read",
            list_workflows,
        ),
        Tool(
            "create_production",
            "Start a multi-stage production (e.g. novel → film) from a story or description, plus "
            "optional links (web pages, YouTube) and the user's pictures (e.g. their own casting "
            "photos). Planning stages start automatically; you wait until the first one needs the "
            "user's review (or fails), then get the plan — no polling.",
            _obj(
                {
                    "workflow": S,
                    "title": S,
                    "source": {
                        "type": "string",
                        "description": "the story text itself, verbatim — never a summary or your "
                        "rewrite; for long text use a {kind: file} source instead",
                    },
                    "sources": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "{kind: file, path} for a text file (e.g. a novel saved in "
                        "your work dir; read in full); {url} for a web page or YouTube link; "
                        "{kind: text, title, text} for the user's own notes / instructions; "
                        "{kind: image, upload: <upload id>, label, role: "
                        "character|location|style|prop, use: stylize|as_is, note} for pictures",
                    },
                    "settings": {
                        "type": "object",
                        "description": "e.g. fidelity (faithful = keep every scene and line), "
                        "episode_minutes, style, video_tier, image_candidates, subtitles, language",
                    },
                    "wait": {
                        "type": "boolean",
                        "description": "false: return at once (default true: you are suspended "
                        "until the production needs the user or is done)",
                    },
                },
                ["workflow", "title"],
            ),
            "act",
            create_production,
        ),
        Tool(
            "get_production_plan",
            "The authoritative plan of a production: each stage's state and the next action. "
            "Always read it instead of guessing progress.",
            _obj({"production_id": S}, ["production_id"]),
            "read",
            get_production_plan,
        ),
        Tool(
            "run_stage",
            "Run (or re-run) a production stage — by default only missing / stale / failed items. "
            "You are suspended until the stage stops running (needs review, done, failed or "
            "invalid) and then get its result — LLM stages on long text take 10-20 minutes, renders "
            "longer; do not poll. If the stage is already running you simply wait for it. "
            "Stages marked confirm (videos) need user_confirmed=true, set only when the user said so.",
            _obj(
                {
                    "production_id": S,
                    "stage": S,
                    "keys": {"type": "array", "items": S},
                    "note": S,
                    "user_confirmed": {"type": "boolean"},
                    "wait": {
                        "type": "boolean",
                        "description": "false: return right after starting (default true: wait)",
                    },
                },
                ["production_id", "stage"],
            ),
            "act",
            run_stage,
        ),
        Tool(
            "wait_for_production",
            "Wait until nothing runs in a production any more — it needs the user (a review, a "
            "failure, a confirm stage such as shooting) or is done — then get its next action.",
            _obj({"production_id": S}, ["production_id"]),
            "read",
            wait_for_production,
        ),
        Tool(
            "wait_for_stage",
            "Wait until a production stage stops running (e.g. one started automatically or by the "
            "user), then get its state, problems and the next action. You are suspended meanwhile.",
            _obj({"production_id": S, "stage": S}, ["production_id", "stage"]),
            "read",
            wait_for_stage,
        ),
        Tool(
            "review_stage",
            "Relay the user's review of a planning stage: approve, redo (with note), reject, or "
            "keep (still valid although upstream changed). A change that concerns many shots (e.g. "
            "'all shots in Mandarin') is a redo of the storyboard stage with that note; only shots "
            "whose text changes get re-rendered. Render stages are reviewed on their rounds. "
            "Afterwards you wait until the next stages have run and the production needs the "
            "user again (or is done) — no polling.",
            _obj(
                {
                    "production_id": S,
                    "stage": S,
                    "action": {"type": "string", "enum": ["approve", "redo", "reject", "keep"]},
                    "note": S,
                    "key": S,
                    "wait": {
                        "type": "boolean",
                        "description": "false: return at once (default true: you are suspended "
                        "until the production needs the user or is done)",
                    },
                },
                ["production_id", "stage", "action"],
            ),
            "act",
            review_stage,
        ),
        Tool(
            "comfy_catalog",
            "ComfyUI tools you can use to explore models, nodes, workflows and model-family guides, "
            "and to build workflows; grouped by what the policy allows.",
            _obj({}),
            "read",
            comfy_catalog,
        ),
        Tool(
            "comfy_describe",
            "Full description and argument schema of one ComfyUI tool. Read it before first use.",
            _obj({"tool": S}, ["tool"]),
            "read",
            comfy_describe,
        ),
        Tool(
            "comfy",
            "Call a ComfyUI tool from comfy_catalog with its args (e.g. {action: ...}). Reads and "
            "workflow building run directly; installs / downloads ask the user; runs go through "
            "run_comfy_workflow; restarts, deletions, queue changes and cloud are refused.",
            _obj({"tool": S, "args": {"type": "object"}, "title": S, "reason": S}, ["tool"]),
            "act",
            comfy,
        ),
        Tool(
            "stop_round",
            "Stop a round now: candidates not started are dropped, the running render is "
            "interrupted (also one whose watch timed out). delete: also delete it.",
            _obj({"round_id": S, "delete": B}, ["round_id"]),
            "act",
            stop_round,
        ),
        Tool(
            "list_comfy_workflows",
            "The user's own ComfyUI workflows (newest first): their notes, models, LoRAs and main "
            "settings. Read the notes before running one — they say what was verified.",
            _obj({}),
            "read",
            list_comfy_workflows,
        ),
        Tool(
            "get_comfy_workflow",
            "One saved ComfyUI workflow as an API graph (optionally with changes applied), with "
            "its notes, models, LoRAs and settings.",
            _obj({"name": S, "set": {"type": "object"}}, ["name"]),
            "read",
            get_comfy_workflow,
        ),
        Tool(
            "run_comfy_workflow",
            "Queue a ComfyUI workflow as a tracked render (our queue, pause and memory gates "
            'apply): either a saved one by name with changes (set: {"node.input": value}, '
            "images: {node_id: @upload:ID / @task:ID}), or an API graph you built (workflow). "
            "You decide how to verify: a short / low-resolution draft first is usually cheaper "
            "than finding out after hours.",
            _obj(
                {
                    "name": S,
                    "set": {"type": "object"},
                    "images": {"type": "object"},
                    "workflow": {"type": "object"},
                    "title": S,
                }
            ),
            "act",
            run_comfy_workflow,
        ),
        Tool(
            "update_production_settings",
            "Change a production's settings (e.g. language for dialogue, video_tier). Applies to "
            "items run from now on; approved ones are not re-rendered automatically.",
            _obj(
                {"production_id": S, "settings": {"type": "object"}}, ["production_id", "settings"]
            ),
            "act",
            update_production_settings,
        ),
        Tool(
            "ask_user",
            "Ask the user one short question and wait for the answer.",
            _obj({"question": S}, ["question"]),
            "user",
            ask_user,
        ),
    ]
    tools += general_tools(rt)
    tools += visa_tools(rt)
    hidden = [
        Tool("run_command_approved", "", _obj({}), "act", run_command_approved),
        Tool("guard_release", "", _obj({}), "act", guard_release),
        Tool("mcp_call_approved", "", _obj({}), "act", mcp_call_approved),
        Tool("delegate_freevideo_approved", "", _obj({}), "act", delegate_freevideo_approved),
        Tool("delegate_agent_approved", "", _obj({}), "act", delegate_agent_approved),
        Tool("queue_round_approved", "", _obj({}), "act", queue_round_approved),
        Tool("select_approved", "", _obj({}), "act", select_approved),
        Tool("comfy_approved", "", _obj({}), "act", comfy_approved),
    ]
    return {t.name: t for t in tools + hidden}


def command_rule(cmd: str) -> str | None:
    """A single command gets a rule by program name (cmd:ffmpeg); ones with pipes / chaining / redirects cannot be "always allowed"."""
    import re

    c = cmd.strip()
    if not c or re.search(r"[;&|`$<>]|\n", c):
        return None
    return f"cmd:{c.split()[0]}"


def general_tools(rt: AgentRuntime) -> list[Tool]:
    """Generic tools (see toolbox.py): slow ones go to the background tool queue; commands need your approval first."""
    from .document_tools import current_time
    from .toolbox import blocked

    S, I = {"type": "string"}, {"type": "integer"}

    def tb():
        return rt.toolbox

    def job(ctx, fn) -> Pending:
        key = f"job:{ctx['run_id']}:{ctx['call_id']}"
        return Pending("event", key, start=lambda: tb().jobs.start(key, fn))

    def web_fetch(ctx, a):
        if not rt.policies.data.get("execution", {}).get("network", False):
            return Done({"error": "network access is disabled by execution policy"})
        return job(ctx, lambda: tb().web_fetch(ctx["run_id"], a["url"], a.get("max_chars") or 0))

    def download_document(ctx, a):
        if not rt.policies.data.get("execution", {}).get("network", False):
            return Done({"error": "network access is disabled by execution policy"})
        return job(ctx, lambda: tb().download_document(ctx["run_id"], a["url"], a["path"]))

    def inspect_pdf(ctx, a):
        return job(ctx, lambda: tb().inspect_pdf(ctx["run_id"], a["path"], a.get("max_pages", 5)))

    def fill_pdf(ctx, a):
        return job(ctx, lambda: tb().fill_pdf(ctx["run_id"], a["path"], a["output"], a["fields"]))

    def inspect_xfa(ctx, a):
        return job(ctx, lambda: tb().inspect_xfa(ctx["run_id"], a["path"]))

    def fill_xfa(ctx, a):
        return job(ctx, lambda: tb().fill_xfa(ctx["run_id"], a["path"], a["output"], a["fields"]))

    def run_command(ctx, a):
        cmd = a["command"].strip()
        why = blocked(cmd)
        if why:
            return Done({"error": f"refused: {why}"})
        a = {**a, "command": cmd}
        if tb().auto_allowed(cmd):
            key = f"job:{ctx['run_id']}:{ctx['call_id']}"
            return Pending(
                "event",
                key,
                start=lambda: tb().jobs.start(key, lambda: gated_command(rt, ctx, a, key)),
            )
        reason = f"\n{a['reason']}" if a.get("reason") else ""
        est = command_estimate(cmd, a, need_gib_fn(rt))
        if est["gib"] or est["exclusive"]:
            reason += "\n" + tr(
                "agent_cmd_estimate",
                g=round(est["gib"], 1),
                x=tr("agent_cmd_exclusive") if est["exclusive"] else "",
                src=est["source"] or "",
            )
        return Pending(
            "approval",
            "",
            tr("agent_cmd_approval", cmd=cmd[:1500], why=reason),
            on_approve={"tool": "run_command_approved", "args": {**a, "command": cmd}},
            rule=command_rule(cmd),
        )

    def read_file(ctx, a):
        return Done(
            tb().read_file(ctx["run_id"], a["path"], a.get("offset") or 0, a.get("limit") or 400)
        )

    def write_file(ctx, a):
        return Done(tb().write_file(ctx["run_id"], a["path"], a["content"]))

    def list_skills(ctx, a):
        return Done({"skills": tb().library().list()})

    def load_skill(ctx, a):
        return Done(tb().load_skill(a["name"]))

    def memory_read(ctx, a):
        return Done(tb().memory_read(a.get("name")))

    def memory_write(ctx, a):
        return Done(tb().memory_write(a["name"], a.get("description", ""), a.get("content", "")))

    def add_media(ctx, a):
        return Done(tb().add_media(ctx["run_id"], a["path"], ctx["project_id"]))

    def mcp_list(ctx, a):
        return job(ctx, lambda: tb().mcp.catalog(a.get("server")))

    def mcp_call(ctx, a):
        server, name, args = a["server"], a["tool"], a.get("args") or {}
        rule = (rt.policies.data.get("mcp") or {}).get("servers", {}).get(server) or (
            rt.policies.data.get("mcp") or {}
        ).get("approval", "unless_read_only")
        if rule == "deny":
            return Done({"error": f"MCP server {server} is denied by policy"})
        need = rule == "always" or (
            rule == "unless_read_only" and not tb().mcp.read_only(server, name)
        )
        if not need:
            return job(ctx, lambda: tb().mcp.call(server, name, args))
        shown = json.dumps(args, ensure_ascii=False)[:1200]
        reason = f"\n{a['reason']}" if a.get("reason") else ""
        return Pending(
            "approval",
            "",
            tr("agent_mcp_approval", tool=f"{server}.{name}", args=shown, why=reason),
            on_approve={"tool": "mcp_call_approved", "args": a},
            rule=f"mcp:{server}.{name}",
        )

    def delegate_freevideo(ctx, a):
        if not rt.freevideo_online_ok():
            return Done({"error": tr("fv_offline")})
        return Pending(
            "approval",
            "",
            tr("fv_delegate_approval", task=a["task"][:1500]),
            on_approve={"tool": "delegate_freevideo_approved", "args": a},
            rule="delegate:freevideo",
        )

    def delegate_agent(ctx, a):
        if a.get("agent") not in AGENT_CLIS:
            return Done({"error": f"agent must be one of {', '.join(AGENT_CLIS)}"})
        if not rt.cfg.allow_online:
            return Done({"error": tr("agent_online_off")})
        return Pending(
            "approval",
            "",
            tr("agent_delegate_approval", agent=a["agent"], task=a["task"][:1500]),
            on_approve={"tool": "delegate_agent_approved", "args": a},
            rule=f"delegate:{a['agent']}",
        )

    def look(ctx, a):
        refs = a.get("paths") or []
        if isinstance(refs, str):
            refs = [refs]
        if not refs:
            return Done({"error": "give paths: file paths, @task:ID, @round:ID or @upload:ID"})
        return job(ctx, lambda: tb().look(ctx["run_id"], refs))

    def send_file(ctx, a):
        p = tb().readable(ctx["run_id"], a["path"])
        if not p.is_file():
            return Done({"error": f"not a file: {p}"})
        rt.send_files(ctx["channel"], [(p, a.get("caption") or p.name)])
        return Done({"sent": str(p)})

    return [
        Tool(
            "get_current_time",
            "Authoritative server UTC/local date and time. Use tool timestamps for retrieval dates; never infer them from conversation order.",
            _obj({}),
            "read",
            lambda ctx, a: Done(current_time()),
        ),
        Tool(
            "make_directory",
            "Create a directory only inside this run's workspace; no shell approval needed.",
            _obj({"path": S}, ["path"]),
            "act",
            lambda ctx, a: Done(tb().make_directory(ctx["run_id"], a["path"])),
        ),
        Tool(
            "search_file",
            "Search a readable local text file for a literal query, returning matching line numbers. Use instead of grep via shell.",
            _obj({"path": S, "query": S, "max_matches": I}, ["path", "query"]),
            "read",
            lambda ctx, a: Done(
                tb().search_file(ctx["run_id"], a["path"], a["query"], a.get("max_matches", 50))
            ),
        ),
        Tool(
            "download_document",
            "GET an original PDF from official Canada/IRCC/Federal Court/Justice HTTPS domains into this run's workspace. No query/fragment, credentials, arbitrary host or upload. All redirects checked; returns SHA256 and actual retrieval timestamp with provenance sidecar. No shell approval needed.",
            _obj({"url": S, "path": S}, ["url", "path"]),
            "wait",
            download_document,
        ),
        Tool(
            "inspect_pdf",
            "Read local PDF text and AcroForm fields/options, detect XFA/encryption; no shell approval needed. Does not execute XFA or perform official/barcode validation.",
            _obj({"path": S, "max_pages": I}, ["path"]),
            "wait",
            inspect_pdf,
        ),
        Tool(
            "fill_pdf",
            "Fill exact AcroForm text/choice/checkbox fields into an output PDF and verify values by rereading; returns every non-empty value in the output. To add fields to an earlier output pass it as both path and output (downloaded / supplied originals are never overwritten). Hybrid XFA forms (e.g. IRCC / USCIS) are supported: the XFA data is kept in step. XFA-only forms: use fill_xfa. Refuses unknown/signature fields and unsupported buttons. Not visual, official or barcode validation; no shell approval needed.",
            _obj(
                {"path": S, "output": S, "fields": {"type": "object", "additionalProperties": S}},
                ["path", "output", "fields"],
            ),
            "wait",
            fill_pdf,
        ),
        Tool(
            "inspect_xfa",
            "List the XFA data fields of a PDF form (data path, current value, caption) and whether it is hybrid (also has AcroForm fields). Use before fill_xfa.",
            _obj({"path": S}, ["path"]),
            "wait",
            inspect_xfa,
        ),
        Tool(
            "fill_xfa",
            "Write values into an XFA form's data at the exact data paths from inspect_xfa, into a separate local PDF, and verify by rereading. For XFA-only forms; hybrid forms are better filled with fill_pdf. Not visual, official or barcode validation.",
            _obj(
                {"path": S, "output": S, "fields": {"type": "object", "additionalProperties": S}},
                ["path", "output", "fields"],
            ),
            "wait",
            fill_xfa,
        ),
        Tool(
            "web_fetch",
            "Read a web page as text (no login, no JavaScript). Runs in the background; you get "
            "the text when it is done. For logged-in sites (Xiaohongshu, X, ...) or downloads, "
            "use download_document for official PDFs; other downloads still need an approved command.",
            _obj({"url": S, "max_chars": I}, ["url"]),
            "wait",
            web_fetch,
        ),
        Tool(
            "run_command",
            "Run a shell command (zsh) in this run's own working directory. The user approves "
            "every command (shown verbatim with your reason) unless policy pre-approves it; then "
            "the orchestrator runs it in the background when resources allow, and you get exit "
            "code, output tail and new files. For heavy commands give memory_gib (peak unified "
            "memory you expect it to use) and exclusive=true if nothing else big may run "
            "alongside (the LLM is unloaded meanwhile); the orchestrator waits for memory before "
            "starting it. To switch your own local model use `va llm use <name>` (`va llm list` "
            "shows models). Never use it to reach ComfyUI/FreeVideo (use the generation tools).",
            _obj(
                {
                    "command": S,
                    "reason": S,
                    "timeout_s": I,
                    "memory_gib": N,
                    "exclusive": B,
                    "minutes": N,
                },
                ["command", "reason"],
            ),
            "approval",
            run_command,
        ),
        Tool(
            "read_file",
            "Read a text file or list a directory (under data/ or a skill directory; relative "
            "paths are in this run's working directory). offset/limit are line numbers.",
            _obj({"path": S, "offset": I, "limit": I}, ["path"]),
            "read",
            read_file,
        ),
        Tool(
            "write_file",
            "Write a text file (script, prompt, notes) in this run's working directory.",
            _obj({"path": S, "content": S}, ["path", "content"]),
            "act",
            write_file,
        ),
        Tool(
            "list_skills",
            "Skills you can load (name + when to use).",
            _obj({}),
            "read",
            list_skills,
        ),
        Tool(
            "load_skill",
            "Load a skill's full instructions before doing a task it covers; follow them with "
            "your tools.",
            _obj({"name": S}, ["name"]),
            "read",
            load_skill,
        ),
        Tool(
            "memory_read",
            "Your own long-term memory: without name, the index; with name, one memory.",
            _obj({"name": S}),
            "read",
            memory_read,
        ),
        Tool(
            "memory_write",
            "Save (or with empty content, delete) one memory: a durable lesson, user preference "
            "or how-to you will need again. One fact per memory; update instead of duplicating.",
            _obj({"name": S, "description": S, "content": S}, ["name", "description", "content"]),
            "act",
            memory_write,
        ),
        Tool(
            "add_media",
            "Register a downloaded / produced image or video so generation tools can use it; "
            "returns an @upload:ID reference.",
            _obj({"path": S}, ["path"]),
            "act",
            add_media,
        ),
        Tool(
            "mcp_list",
            "MCP servers the orchestrator can use for you. Without server: each server's tools "
            "in one line; with server: that server's tools with full argument schemas (read it "
            "before the first mcp_call).",
            _obj({"server": S}),
            "wait",
            mcp_list,
        ),
        Tool(
            "mcp_call",
            "Call a tool of a configured MCP server. Read-only tools run directly; others ask "
            "the user first (per policy). Runs in the background; you get its result.",
            _obj(
                {"server": S, "tool": S, "args": {"type": "object"}, "reason": S},
                ["server", "tool"],
            ),
            "approval",
            mcp_call,
        ),
        Tool(
            "delegate_freevideo",
            "Hand a whole video task to the FreeVideo agent (Claude Code with FreeVideo's own MCP "
            "tools: films, cast cards, timeline editing, references). Use it when the task needs "
            "FreeVideo features our templates don't cover. The user approves; you get its report.",
            _obj({"task": S}, ["task"]),
            "approval",
            delegate_freevideo,
        ),
        Tool(
            "delegate_agent",
            "Hand a sub-task to a stronger online agent and wait for its report: claude_code "
            "(Claude Code) or codex (Codex, the user's ChatGPT account). Use it for hard "
            "reasoning, long research, debugging or writing code. It works through the same "
            "aco_lw tools (commands still need the user's approval). The user approves each "
            "hand-over; needs allow_online.",
            _obj(
                {"agent": {"type": "string", "enum": list(AGENT_CLIS)}, "task": S},
                ["agent", "task"],
            ),
            "act",
            delegate_agent,
        ),
        Tool(
            "look",
            "See images or videos yourself (you are a vision model): candidates you generated, "
            "reference pictures, downloaded videos (6 frames each). Use it to judge your own "
            "results against the brief / references before showing the user. Up to 8 images "
            "per call; they arrive right after this tool result.",
            _obj(
                {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "file paths, @task:ID, @round:ID (all outputs) or @upload:ID",
                    },
                },
                ["paths"],
            ),
            "wait",
            look,
        ),
        Tool(
            "send_file",
            "Send an image / video / file to the user (e.g. a contact sheet for them to judge).",
            _obj(
                {
                    "path": {
                        "type": "string",
                        "description": "a file path, @task:ID or @upload:ID",
                    },
                    "caption": S,
                },
                ["path"],
            ),
            "act",
            send_file,
        ),
    ]


def visa_tools(rt: AgentRuntime) -> list[Tool]:
    """The US visa plugin (visa_plugin.py). The applicant profile is local-only data: the data
    guard keeps it away from online models and outbound tools (policies.yaml data_guard
    local_only). Booking cancels the current appointment, so it needs your button every time
    (bypass does not skip it); the AIS login and auto-booking stay on the plugin page."""

    def job(ctx, fn) -> Pending:
        key = f"job:{ctx['run_id']}:{ctx['call_id']}"
        return Pending("event", key, start=lambda: rt.toolbox.jobs.start(key, fn))

    def visa_profile(ctx, a):
        return job(ctx, lambda: {**rt.visa.profile(), "form": rt.visa.form()["form"]})

    def visa_profile_update(ctx, a):
        updates = a.get("updates") or {}
        if not isinstance(updates, dict) or not updates:
            return Done({"error": 'updates must be an object like {"passport.number": "..."}'})
        return job(ctx, lambda: rt.visa.update_profile(updates, a.get("revision")))

    def visa_checklist(ctx, a):
        return job(ctx, lambda: rt.visa.checklist(a.get("category") or "", a.get("lang") or "en"))

    def visa_status(ctx, a):
        return job(ctx, rt.visa.status)

    def visa_check(ctx, a):
        return job(ctx, rt.visa.check)

    def visa_watch(ctx, a):
        conf = {
            k: a[k]
            for k in ("facility", "earliest", "latest", "interval_s", "min_improve_days")
            if a.get(k) not in (None, "")
        }
        return job(ctx, lambda: rt.visa.watch(a.get("action") or "config", **conf))

    def visa_book(ctx, a):
        try:
            date.fromisoformat(a["date"])
        except ValueError:
            return Done({"error": "date must be YYYY-MM-DD"})
        return Pending(
            "approval",
            "",
            tr(
                "visa_book_approval",
                d=a["date"],
                t=a.get("time") or "?",
                why=f"\n{a['reason']}" if a.get("reason") else "",
            ),
            on_approve={"tool": "visa_book_approved", "args": a},
            bypassable=False,
        )

    def visa_book_approved(ctx, a):
        return job(ctx, lambda: rt.visa.book(a["date"], a.get("time")))

    facilities = "toronto (default), vancouver, calgary, ottawa, montreal, quebec, halifax"
    return [
        Tool(
            "visa_profile",
            "Read the applicant's US visa profile from the US Visa plugin (DS-160 answers "
            "grouped by section, revision, the still-missing required fields, and the form "
            "layout). Local-only data: never send it to web pages, MCP servers or other agents.",
            _obj({}),
            "wait",
            visa_profile,
        ),
        Tool(
            "visa_profile_update",
            "Fill or correct profile fields with facts the user gave you: updates is "
            '{"section.field": value} (e.g. {"passport.number": "AB123456"}); an empty '
            "value clears a field. Pass the revision you read to avoid overwriting edits made "
            "on the plugin page meanwhile. Never invent values.",
            _obj({"updates": {"type": "object"}, "revision": I}, ["updates"]),
            "act",
            visa_profile_update,
        ),
        Tool(
            "visa_checklist",
            "Interview document checklist for a visa category (default: the profile's "
            "trip.visa_category). lang: en | zh.",
            _obj({"category": S, "lang": S}),
            "wait",
            visa_checklist,
        ),
        Tool(
            "visa_status",
            "US visa appointment refresher state: consulate, window, whether it is watching, "
            "current appointment, last check, recent bookings, whether an AIS login is saved.",
            _obj({}),
            "wait",
            visa_status,
        ),
        Tool(
            "visa_check",
            "Check AIS once now for interview dates at the configured consulate: available "
            "dates, the ones better than the current appointment inside the window, and the "
            "times of the best one.",
            _obj({}),
            "wait",
            visa_check,
        ),
        Tool(
            "visa_watch",
            "Start / stop the plugin's background refresher (it notifies the user of earlier "
            f"slots) or only change settings: facility ({facilities}), earliest / latest "
            "(YYYY-MM-DD window), interval_s (≥ 180; keep the 600 default — AIS locks accounts "
            "that poll too often).",
            _obj(
                {
                    "action": {"type": "string", "enum": ["start", "stop", "config"]},
                    "facility": S,
                    "earliest": S,
                    "latest": S,
                    "interval_s": I,
                    "min_improve_days": I,
                },
                ["action"],
            ),
            "act",
            visa_watch,
        ),
        Tool(
            "visa_book",
            "Reschedule the interview to an available date and time from the latest "
            "visa_check. It cancels the current appointment, so the user approves every time.",
            _obj({"date": S, "time": S, "reason": S}, ["date"]),
            "approval",
            visa_book,
        ),
        Tool("visa_book_approved", "", _obj({}), "act", visa_book_approved),
    ]


def _first_line(p: Pending) -> str:
    lines = [x for x in (p.message or "").splitlines() if x.strip()]
    return " ".join(lines[:2])[:300]


def tools_spec(tools: dict[str, Tool]) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
        }
        for t in tools.values()
        if t.description
    ]


# ---------------- runtime ----------------
class AgentRuntime:
    def __init__(
        self,
        studio,
        planner,
        enqueue: Callable[[Callable[[], None]], None],
        say_for: Callable[[str], Callable],
        max_steps: int = 0,
    ):
        """enqueue: put a step into the planner queue (single thread); say_for(channel): a function that sends a message to that channel."""
        self.studio, self.planner, self.store = studio, planner, studio.store
        self.enqueue, self.say_for, self.max_steps = enqueue, say_for, max_steps
        # put a step at the front of the queue (your messages steer before agent continuations);
        # the daemon injects a priority queue, plain FIFO otherwise
        self.enqueue_first: Callable[[Callable[[], None]], None] = enqueue
        self.cfg = studio.orch.cfg
        self.policies = Policies.load(studio.orch.cfg.data_dir)
        from .toolbox import Toolbox

        self.toolbox = Toolbox(self.cfg, self)
        self.guard = self._make_guard()
        self.llm_control = None  # injected by Actions (switching / loading the local LLM)
        self.loras = LoraCatalog(self.cfg, studio.orch.registry)
        from .comfy_workflows import Catalog

        self.workflow_catalog = Catalog(
            self.cfg.data_dir, getattr(self.cfg, "comfy_output_dir", "")
        )
        # sending you files (injected per channel by the daemon; by default just a message with the
        # paths)
        self.send_files: Callable[[str, list], None] = lambda ch, items: self.say_for(ch)(
            "\n".join(f"📎 {cap}: {p}" for p, cap in items)
        )
        from .visa_plugin import VisaPlugin

        # the US visa plugin (packages/us-visa-agent), reached over its loopback API
        self.visa = VisaPlugin(self.cfg)
        self.tools = build_tools(self)
        self.spec = tools_spec(self.tools)
        self._lock = threading.RLock()
        studio.orch.resources.listeners.append(self.on_resources_freed)

    def _make_guard(self):
        """The data guard hook (policies.yaml `data_guard`): checks outbound tool calls."""
        from .config import ROOT, SECRET
        from .data_guard import DataGuard
        from .freevideo import DEFAULT_ROOT

        secrets = [str(getattr(self.cfg, k, "") or "") for k in SECRET]
        token = DEFAULT_ROOT / "agent" / "token"
        with contextlib.suppress(OSError):  # read in-process only, to recognise it if it leaks
            secrets.append(token.read_text().strip())
        return DataGuard(
            self.policies.data.get("data_guard") or {"enabled": False},
            root=ROOT,
            history=self.store.agent_msgs,
            resolve=self.toolbox._resolve,
            secrets=secrets,
        )

    def guard_message(self, tool: str, verdict) -> str:
        lines = [tr("guard_ask", tool=tool)]
        lines += [
            "• " + tr(f"guard_det_{f.detector}") + ": " + f.detail
            for f in verdict.findings
            if f.action in ("ask", "block")
        ]
        lines.append(tr("guard_outbound") + "\n" + verdict.outbound[:1200])
        return "\n".join(lines)

    # ---- context (stable prefix + verbatim replay) ----
    def system_prompt(self, project_id: str, session: dict | None) -> str:
        # agent rules + the same template docs, project memory and session summary as the planner
        # (stable prefix)
        rules = load_rules("agent_rules.md", self.studio.orch.cfg.data_dir)
        from .document_tools import current_time

        clock = current_time()
        rules += (
            "\n\n## Trusted clock\nCurrent server-local date: "
            + clock["date_local"]
            + "; UTC date: "
            + clock["date_utc"]
            + ". Use get_current_time for exact time and web_fetch/download_document retrieved_at "
            "for source retrieval dates. Do not advance the date when the user sends another message."
        )
        skills = self.toolbox.skills_index()
        if skills:
            rules += "\n\n## Skills (load_skill before a task one covers)\n" + skills
        loras = self.loras.text()
        if loras:
            rules += (
                "\n\n## LoRAs installed in ComfyUI (a LoRA only works with its own base model)\n"
                + loras
            )
        try:
            flows = self.workflow_catalog.index()
        except Exception as e:  # noqa: BLE001 — a broken file must not break the prompt
            flows = f"(could not read: {e})"
        if flows:
            rules += (
                "\n\n## The user's ComfyUI workflows (list_comfy_workflows / run_comfy_workflow)\n"
                + flows
            )
        mem = self.toolbox.memory_index()
        if mem:
            rules += "\n\n## Your memory index (memory_read for details)\n" + mem
        return self.planner.system_prompt(project_id, session, rules)

    @staticmethod
    def _wire(m: dict) -> dict:
        if m["role"] == "assistant":
            out = {"role": "assistant", "content": m["content"]}
            # within this run, replay the thinking verbatim (as generated)
            if m["meta"].get("reasoning"):
                out["reasoning_content"] = m["meta"]["reasoning"]
            # a turn Claude generated: replay its raw content blocks unchanged
            if m["meta"].get("anthropic"):
                out["_anthropic"] = m["meta"]["anthropic"]
            if m["tool_calls"]:
                out["tool_calls"] = [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": _json_args(c["arguments"])},
                    }
                    for c in m["tool_calls"]
                ]
            return out
        if m["role"] == "tool":
            return {"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]}
        return {"role": m["role"], "content": m["content"]}

    def _compact(self, run: dict) -> list[dict]:
        """Finished runs are folded into two stable messages (your words + final reply).

        Measured: the model's chat template drops earlier turns' thinking once a new user message arrives, so the prefix
        cannot be extended verbatim across runs anyway; in the stable form, only the last run's two messages are recomputed and everything earlier hits the cache.
        """
        final = next(
            (
                m["content"]
                for m in reversed(self.store.agent_msgs(run["id"]))
                if m["role"] == "assistant" and not m["tool_calls"] and m["content"]
            ),
            f"(run {run['status']})",
        )
        return [
            {"role": "user", "content": f"## User\n{run['origin_text']}"},
            {"role": "assistant", "content": final},
        ]

    def messages_for(self, run: dict) -> list[dict]:
        session = self.store.get_session(run["session_id"]) if run["session_id"] else None
        msgs = [{"role": "system", "content": self.system_prompt(run["project_id"], session)}]
        upto = (session and self.store.get_kv(f"agent_upto:{session['id']}")) or 0
        for r in self.store.runs(run["session_id"]):
            if r["id"] == run["id"]:
                break
            if r["created"] <= upto:
                continue
            msgs += self._compact(r)
        pics: list[dict] = []
        for m in self.store.agent_msgs(run["id"]):
            if m["role"] != "tool" and pics:  # images go right after this group of tool results
                msgs.append({"role": "user", "content": pics})
                pics = []
            msgs.append(self._wire(m))
            if m["role"] == "tool" and m["name"] == "look" and m["status"] == "done":
                pics += self._look_parts(m["content"])
        if pics:
            msgs.append({"role": "user", "content": pics})
        return msgs

    @staticmethod
    def _look_parts(content: str) -> list[dict]:
        """look results → a vision message (OpenAI-style image_url data URLs; the Claude backend converts them)."""
        import base64

        try:
            images = json.loads(content).get("images") or []
        except (ValueError, AttributeError):
            return []
        parts: list[dict] = []
        for im in images:
            try:
                data = base64.b64encode(Path(im["file"]).read_bytes()).decode()
            except OSError:
                continue
            parts.append({"type": "text", "text": f"[look] {im['ref']}"})
            parts.append(
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}
            )
        return parts

    # ---- start ----
    def start(
        self,
        text: str,
        channel: str,
        project_id: str,
        session_id: str,
        attachments: list[dict] | None = None,
    ) -> dict:
        run = self.store.create_run(project_id, session_id, channel, text)
        att = attachment_note(attachments)
        live = self.planner.live_state(project_id)
        content = f"## Live state\n{live}\n\n## User\n{text}{att}"
        self.store.add_agent_msg(run["id"], "user", content)
        self.enqueue_first(lambda: self.step(run["id"]))  # your new request: ahead of continuations
        return run

    # ---- one step ----
    # ---- backend choice: local first; when short of resources / local unavailable, fall back to
    # online models or agent CLIs as configured ----
    def _api_backend(self, name: str):
        cache = self.__dict__.setdefault("_api_backends", {})
        if name not in cache:
            from .planner import make_named_backend

            cache[name] = make_named_backend(self.cfg, self.store, name)
        return cache[name]

    def _fallback(self, run: dict, why: str):
        """Returns ("backend", backend) | ("delegate", CLI name) | ("park", reason)."""
        chain = list(self.cfg.llm_fallback or [])
        if not chain:
            return "park", why
        if not self.cfg.allow_online:  # privacy switch off: nothing goes out
            return "park", f"{why}; online fallback is configured but allow_online is off"
        # not started yet: can be handed to a CLI as a whole
        fresh = len(self.store.agent_msgs(run["id"])) == 1
        for name in chain:
            if name in ONLINE_APIS:
                return "backend", self._api_backend(name)
            if name in ("claude_code", "codex") and fresh:
                return "delegate", name
        return "park", why

    def brain(self) -> str:
        """The brain chosen with /model: local (= the configured primary backend) | an online API | an agent CLI."""
        return self.store.get_kv("agent_brain", "local") or "local"

    def _chosen_brain(self, run: dict):
        name = self.brain()
        if name == "local":
            return None
        if not self.cfg.allow_online:  # privacy switch off: fall back to local
            return None
        # hand the whole request to the CLI; runs already started locally stay local
        if name in AGENT_CLIS:
            return ("delegate", name) if len(self.store.agent_msgs(run["id"])) == 1 else None
        try:
            return "backend", self._api_backend(name)
        except Exception as e:  # noqa: BLE001 — no key / model configured: stop and say why
            return "park", f"{name}: {e}"

    def _online_run(self, run: dict) -> bool:
        """An online model or agent sees this run's tool results."""
        if run["status"] == "delegated":
            return True
        return any(
            m["role"] == "assistant" and (m.get("meta") or {}).get("online")
            for m in self.store.agent_msgs(run["id"])
        )

    def local_only(self, run: dict) -> bool:
        """The conversation holds local-only data (data_guard.local_only, e.g. the visa profile)
        in this run or an earlier run of its session: it must stay on the local LLM. Sticky per
        session, because earlier runs' replies and summaries carry into later prompts."""
        sid = run.get("session_id")
        key = f"local_only:{sid or run['id']}"
        if self.store.get_kv(key):
            return True
        runs = self.store.runs(sid) if sid else [run]
        if any(self.guard.local_only_hit(r["id"]) for r in runs):
            self.store.set_kv(key, True)
            return True
        return False

    def _choose_local(self, run: dict):
        """Local-only conversations: the local primary backend or wait for it, never online."""
        primary = self.planner.backend
        if not getattr(primary, "local", False):
            return "park", tr("guard_local_only_no_local")
        ok, why = self.studio.orch.resources.llm_admit()
        return ("backend", primary) if ok else ("park", why)

    def _choose(self, run: dict):
        if self.local_only(run):
            return self._choose_local(run)
        picked = self._chosen_brain(run)
        if picked:
            return picked
        primary = self.planner.backend
        if not getattr(primary, "local", False):
            # the primary backend is online itself: uses no local memory, no gate needed
            return "backend", primary
        ok, why = self.studio.orch.resources.llm_admit()
        if ok:
            return "backend", primary
        return self._fallback(run, why)

    def step(self, run_id: str) -> None:
        with self._lock:
            run = self.store.get_run(run_id)
            if run is None or run["status"] in TERMINAL_RUN or run["status"] == "delegated":
                return
            if self._unresolved(run_id):
                return  # some tool results are still out; wait for the event / approval
            self._flush_steer(run_id)
            if self.max_steps and run["steps"] >= self.max_steps:  # 0: no limit
                self._finish(run, tr("agent_step_budget", n=self.max_steps), "done")
                return
            kind, what = self._choose(run)
            parked = run["status"] == "waiting_resources"
            if kind == "park":  # park the results; hand them to the LLM once resources allow
                self.store.update_run(run_id, status="waiting_resources", waiting={"reason": what})
                # tell you only once, when it starts waiting: what it waits for and what will wake
                # it
                if not parked:
                    self.say_for(run["channel"])(tr("agent_parked", why=park_reason(what)))
                return
            if kind == "delegate":
                self._delegate(run, what)
                return
            self.store.update_run(run_id, status="running", waiting={})
        backend = what
        say = self.say_for(run["channel"])
        if parked:
            say(tr("agent_resumed"))
        rm = self.studio.orch.resources
        stuck = self._refused(run_id)
        if stuck < STUCK_LIMIT:
            stuck = 0
        try:
            res = self._call(backend, run, rm, stuck)
        # local LLM error / unavailable: fall back once as configured, otherwise mark failed
        except Exception as e:
            kind, alt = (
                ("park", "local only")
                if self.local_only(run)
                else self._fallback(run, f"{backend.name} failed: {e}")
            )
            if kind == "backend" and alt is not backend:
                log.warning(
                    "agent backend %s failed, falling back to %s: %s", backend.name, alt.name, e
                )
                try:
                    backend, res = alt, self._call(alt, run, rm, stuck)
                except Exception as e2:
                    log.exception("agent fallback call failed")
                    self._finish(run, tr("planner_error", e=e2), "failed")
                    return
            elif kind == "delegate":
                self._delegate(run, alt)
                return
            else:
                log.exception("agent LLM call failed")
                self._finish(run, tr("planner_error", e=e), "failed")
                return
        if self._cancelled(run_id):
            # cancelled while the LLM was thinking: drop the answer, run none of its tool calls
            log.info("agent run %s cancelled during the LLM call; result dropped", run_id)
            return
        if backend is not self.planner.backend:
            self._log_policy(
                run, f"local LLM unavailable → this step used {res.backend or backend.name}"
            )
        calls = [self._check_args(c, res.truncated) for c in res.tool_calls]
        if stuck:  # its last turn: tool calls are not run any more
            calls = []
        extra = (
            {"anthropic": res.raw_content} if (res.backend or "").startswith("anthropic") else {}
        )
        self.store.add_agent_msg(
            run_id,
            "assistant",
            res.text or None,
            tool_calls=calls or None,
            reasoning=res.reasoning,
            online=not getattr(backend, "local", False),
            **extra,
            **res.stats(),
        )
        self.store.update_run(run_id, steps=run["steps"] + 1)
        if not calls and self.store.get_kv(steer_key(run_id)):
            # you wrote while it was answering: show this answer, then continue with your words
            if res.text:
                say(res.text)
            self.enqueue_first(lambda: self.step(run_id))
            return
        if not calls:
            self.studio.log(
                "llm",
                "out",
                res.text or "",
                run["project_id"],
                backend.name,
                run_id=run_id,
                purpose="agent",
                **res.stats(),
            )
            if stuck and not (res.text or "").strip():
                self._finish(run, tr("agent_stuck"), "done")
            else:
                self._finish(run, None, "done", say_text=res.text)
            return
        for c in calls:
            if self._cancelled(run_id):
                break
            if self._repeats(run_id, c) >= REPEAT_LIMIT:
                self._tool_done(run, c, {}, {"error": REPEAT_ERROR})
                continue
            self._execute(run, c, say)
        self._advance(run_id)

    @staticmethod
    def _call_key(c: dict) -> str:
        try:
            args = json.dumps(json.loads(c.get("arguments") or "{}"), sort_keys=True)
        except (json.JSONDecodeError, TypeError):
            args = str(c.get("arguments"))
        return f"{c.get('name')}:{args}"

    def _repeats(self, run_id: str, call: dict) -> int:
        """How many of the latest assistant turns in a row (this one included) made this same call."""
        key, n = self._call_key(call), 0
        for m in reversed(self.store.agent_msgs(run_id)):
            if m["role"] != "assistant":
                continue
            if not any(self._call_key(c) == key for c in m["tool_calls"] or []):
                break
            n += 1
        return n

    def _refused(self, run_id: str) -> int:
        """How many calls in this run the repeat guard refused."""
        return sum(
            1
            for m in self.store.agent_msgs(run_id)
            if m["role"] == "tool" and REPEAT_ERROR in (m["content"] or "")
        )

    def _call(self, backend, run: dict, rm, stuck: int = 0):
        inflight = (
            rm.llm.inference() if getattr(backend, "local", False) else contextlib.nullcontext()
        )
        msgs = self.messages_for(run)
        if stuck:
            msgs = [*msgs, {"role": "user", "content": STUCK_NOTE.format(n=stuck)}]
        with inflight:
            return backend.chat(
                msgs,
                None,
                max_tokens=self.cfg.llm_max_tokens or None,
                tools=self.spec,
            )

    # ---- hand off to a local agent CLI (Claude Code / Codex) ----
    def _delegate(self, run: dict, name: str) -> None:
        self.store.update_run(run["id"], status="delegated", waiting={"agent": name})
        self._log_policy(run, f"local LLM unavailable → whole request delegated to {name}")
        threading.Thread(
            target=self._run_cli, args=(run["id"], name), daemon=True, name=f"agent-cli-{run['id']}"
        ).start()

    def cli_prompt(self, run: dict) -> str:
        session = self.store.get_session(run["session_id"]) if run["session_id"] else None
        parts = [self.system_prompt(run["project_id"], session)]
        for r in self.store.runs(run["session_id"]):
            if r["id"] == run["id"]:
                break
            if r["status"] in TERMINAL_RUN:
                c = self._compact(r)
                parts.append(f"{c[0]['content']}\n## Your earlier answer\n{c[1]['content']}")
        parts.append(self.store.agent_msgs(run["id"])[0]["content"])
        if run["waiting"].get("agent") == "freevideo":
            parts.append(FREEVIDEO_ENV)
        parts.append(
            "## Environment\nYou run inside aco_lw. Use only the aco_lw tools (commands, "
            "files, web pages and skills go through run_command / read_file / web_fetch / "
            "load_skill, which the orchestrator executes); do not use your own shell or file "
            "tools. When finished, reply with the final message for the user (it is shown to "
            "them as-is)."
        )
        return "\n\n".join(parts)

    def _run_cli(self, run_id: str, name: str) -> None:

        run = self.store.get_run(run_id)
        url = f"http://127.0.0.1:{self.cfg.web_port}"
        try:
            runner = self.cli_runner(name)
            runner.activity = lambda: self._cli_activity(run_id)  # for the idle limit
            text, stats = runner.run(run_id, self.cli_prompt(run), url)
            status = "done"
        except Exception as e:  # CLI failed: tell you why and mark the run failed
            log.exception("agent CLI %s failed", name)
            text, stats, status = tr("planner_error", e=e), {"via": name}, "failed"
        self.store.add_agent_msg(run_id, "assistant", text, **stats)
        self.studio.log(
            "llm", "out", text, run["project_id"], name, run_id=run_id, purpose="agent", **stats
        )
        if self._cancelled(run_id):
            return
        self.store.update_run(run_id, status="running")  # leave delegated before finishing
        self._finish(self.store.get_run(run_id), None, status, say_text=text)
        self.resolve(f"run:{run_id}", {"status": status, "reply": text})  # wake runs waiting for it

    def _cli_activity(self, run_id: str) -> float | None:
        """When a delegated CLI agent last did something: now while one of its tool calls is
        still pending (a render it waits for), else its last tool call."""
        msgs = [m for m in self.store.agent_msgs(run_id) if m["role"] == "tool"]
        if any(m["status"] != "done" for m in msgs):
            return time.time()
        return max((m["created"] for m in msgs), default=None)

    def cli_runner(self, name: str):
        from .agent_cli import AgentCLI

        if name == "freevideo":
            return AgentCLI(name, self.cfg, self.freevideo_mcp())
        return AgentCLI(name, self.cfg)

    def freevideo_mcp(self) -> dict:
        """FreeVideo's own MCP launch config (/freevideo/agent/connect); the token does not pass through here."""
        from .freevideo import FreeVideo

        fv = FreeVideo(self.cfg.comfy_url)
        r = fv.http.get(
            self.cfg.comfy_url.rstrip("/") + "/freevideo/agent/connect", headers=fv._headers()
        )
        r.raise_for_status()
        return r.json()["mcp_json"]["mcpServers"]

    # ---- hand off to FreeVideo's agent (Claude Code + FreeVideo MCP) ----
    def freevideo_online_ok(self) -> bool:
        return bool(self.cfg.allow_online or getattr(self.cfg, "freevideo_agent_online", False))

    def delegate_freevideo(
        self, text: str, channel: str, project_id: str, session_id: str | None, start: bool = True
    ) -> dict:
        """Start a new run handed entirely to the FreeVideo agent; when it ends, `run:<id>` wakes runs waiting for it."""
        if not self.freevideo_online_ok():
            raise ValueError(tr("fv_offline"))
        return self.delegate_to("freevideo", text, channel, project_id, session_id, start)

    def delegate_to(
        self,
        name: str,
        text: str,
        channel: str,
        project_id: str,
        session_id: str | None,
        start: bool = True,
    ) -> dict:
        """Start a new run handed to an agent CLI (claude_code / codex / freevideo); wakes `run:<id>` when it ends."""
        run = self.store.create_run(project_id, session_id, channel, text)
        self.store.add_agent_msg(run["id"], "user", f"## User\n{text}")
        if start:
            self._delegate(run, name)
        return run

    def external_tool(self, run_id: str, name: str, args: dict, timeout: float = 1800) -> dict:
        """Tool calls from a CLI agent over MCP: same execution policy, approvals and waits, only the result is returned synchronously."""
        run = self.store.get_run(run_id)
        if run is None or run["status"] != "delegated":
            return {"error": "this run is not delegated to an external agent"}
        call = {
            "id": f"ext_{uuid.uuid4().hex[:10]}",
            "name": name,
            "arguments": json.dumps(args, ensure_ascii=False),
        }
        self._execute(run, call, self.say_for(run["channel"]))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            m = next(
                (
                    x
                    for x in self.store.agent_msgs(run_id)
                    if x["role"] == "tool" and x["tool_call_id"] == call["id"]
                ),
                None,
            )
            if m and m["status"] == "done":
                try:
                    return json.loads(m["content"])
                except (TypeError, json.JSONDecodeError):
                    return {"result": m["content"]}
            time.sleep(1)
        return {
            "pending": True,
            "note": "still waiting (render or user decision); "
            "call the same tool again to keep waiting",
        }

    def _check_args(self, call: dict, truncated: bool) -> dict:
        """Arguments that are not valid JSON (usually cut off at max_tokens) are stored as "{}" plus
        an error, so the history replays cleanly and the tool is not run with missing parameters."""
        raw = call.get("arguments") or ""
        if not truncated and not raw.strip():
            return {**call, "arguments": "{}"}
        try:
            if isinstance(json.loads(raw), dict):  # complete even if the turn was cut off later
                return call
        except json.JSONDecodeError:
            pass
        if truncated:
            err = (
                f"output hit the output cap ({self.cfg.llm_max_tokens or 'model maximum'} tokens) "
                "and the tool call was cut off "
                f"after {len(raw)} characters of arguments; nothing was run. Split large content "
                "into several smaller calls (e.g. several smaller files)."
            )
        else:
            err = f"arguments are not valid JSON ({len(raw)} characters); nothing was run"
        return {**call, "arguments": "{}", "bad_args": err}

    def _execute(self, run: dict, call: dict, say) -> None:
        if call.get("bad_args"):
            return self._tool_done(run, call, {}, {"error": call["bad_args"]})
        tool = self.tools.get(call["name"])
        ctx = {
            "run_id": run["id"],
            "call_id": call["id"],
            "channel": run["channel"],
            "project_id": run["project_id"],
            "origin_text": run["origin_text"] or "",
            "say": say,
        }
        try:
            args = json.loads(call["arguments"] or "{}")
        except json.JSONDecodeError as e:
            return self._tool_done(run, call, {}, {"error": f"arguments are not valid JSON: {e}"})
        if tool is None or not tool.description:
            return self._tool_done(run, call, args, {"error": f"unknown tool {call['name']}"})
        denied = self.policies.check(call["name"], args)
        if denied:  # execution policy: only refuses, never rewrites your parameters
            return self._tool_done(run, call, args, {"error": denied})
        if call["name"] in self.guard.local_only_tools() and self._online_run(run):
            say(tr("guard_local_only_refused", tool=call["name"]))
            return self._tool_done(
                run,
                call,
                args,
                {
                    "error": f"{call['name']} returns local-only data and may only be used by the "
                    "local LLM; this run is on an online model or agent. Ask the user to switch "
                    "/model local and ask again."
                },
            )
        # data guard hook: may block the call or turn it into an approval of this exact call
        verdict = self.guard.check(run["id"], call["name"], args)
        if verdict.findings:
            self.studio.log(
                "agent",
                "out",
                f"🛡 {call['name']} → {verdict.action}: "
                + "; ".join(f"{f.detector}:{f.detail}" for f in verdict.findings)[:300],
            )
        if verdict.action == "block":
            details = "; ".join(
                f"{f.detector}: {f.detail}" for f in verdict.findings if f.action == "block"
            )
            say(tr("guard_blocked", tool=call["name"], why=details))
            return self._tool_done(
                run,
                call,
                args,
                {
                    "error": f"blocked by the data guard ({details}). Local secrets, protected "
                    "files and data read from them must not be sent to outside services."
                },
            )
        try:
            if verdict.action == "ask":
                out = Pending(
                    "approval",
                    "approval",
                    message=self.guard_message(call["name"], verdict),
                    on_approve={
                        "tool": "guard_release",
                        "args": {"name": call["name"], "args": args},
                    },
                    bypassable=bool(self.guard.conf.get("bypass_skips_ask", False)),
                )
            else:
                out = tool.handler(ctx, args)
        except (
            StudioError,
            ParamError,
            KeyError,
            ValueError,
            ProductionError,
            FreeVideoError,
            OSError,
            MCPError,
        ) as e:
            out = Done({"error": str(e)})
        except jsonschema.ValidationError as e:
            out = Done({"error": f"schema: {e.message}"})
        # any other bug in a tool handler: report it to the agent instead of killing the step,
        # which would leave the run stuck in "running" with a call that never gets a result
        except Exception as e:
            log.exception("tool %s failed", call["name"])
            out = Done({"error": f"{type(e).__name__}: {e}"})
        if isinstance(out, Pending) and out.kind == "approval" and out.on_approve:
            how = self.auto_approval(out.rule, out.bypassable)
            # bypass mode or an "always allow" rule you set: do not ask, run the approved action
            # directly
            if how:
                say(tr("agent_auto_approved", how=tr(f"perm_how_{how}"), what=_first_line(out)))
                out = self._run_approved(ctx, out.on_approve, how)
        if isinstance(out, Done):
            return self._tool_done(run, call, args, out.result)
        mid = self.store.add_agent_msg(
            run["id"],
            "tool",
            None,
            tool_call_id=call["id"],
            name=call["name"],
            status="pending",
            kind=out.kind,
            key=out.key,
            on_approve=out.on_approve,
            info=out.info,
            rule=out.rule,
        )
        if out.kind == "approval":
            key = f"approval:{mid}"
            self.store.update_agent_msg(mid, meta={"key": key})
            row = [(tr("btn_approve"), f"a:{mid}:yes")]
            if out.rule:
                row.append((tr("btn_always", r=out.rule), f"a:{mid}:always"))
            row.append((tr("btn_decline"), f"a:{mid}:no"))
            say(out.message, [row])
        elif out.kind == "user":
            say(out.message)
        if out.start:
            out.start()
        self._log_step(run, call, args, "…")

    def _tool_done(self, run: dict, call: dict, args: dict, result: dict) -> None:
        text = json.dumps(result, ensure_ascii=False)
        # Keep a valid JSON envelope and a retrievable copy instead of slicing JSON mid-string.
        if len(text) > MAX_RESULT_CHARS:
            path = self.toolbox.writable(run["id"], f"tool-result-{uuid.uuid4().hex}.json")
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2))
            text = json.dumps(
                {
                    "truncated": True,
                    "result_path": str(path),
                    "chars": len(text),
                    "preview": text[: MAX_RESULT_CHARS // 4],
                    "note": "Full result preserved. Use read_file with small offset/limit or search_file.",
                },
                ensure_ascii=False,
            )
        self.store.add_agent_msg(
            run["id"], "tool", text, tool_call_id=call["id"], name=call["name"], full=result
        )
        self._log_step(run, call, args, text)

    def _log_step(self, run: dict, call: dict, args, result: str) -> None:
        brief = ", ".join(
            f"{k}={str(v)[:40]}" for k, v in (args or {}).items() if k not in ("prompt",)
        )
        self.studio.log(
            "agent",
            "out",
            f"🔧 {call['name']}({brief}) → {result[:160]}",
            run["project_id"],
            run_id=run["id"],
            tool=call["name"],
        )

    # ---- steering: your message reaches the run that is already working ----
    def live_run(self, session_id: str, channel: str) -> dict | None:
        runs = [r for r in self.store.runs(session_id, *STEERABLE) if r["channel"] == channel]
        return runs[-1] if runs else None

    def steer(self, run: dict, text: str, attachments: list[dict] | None = None) -> dict:
        """Hand your message to a run that is already working. It comes first: waits (renders,
        stages, approvals) are answered with "interrupted" so the LLM reads your words at its next
        step — the render itself keeps going unless the agent (or you) stops it. Background
        commands still finish first."""
        att = "".join(
            f"\n[attached image @upload:{a['id']} {a.get('name', '')}]" for a in attachments or []
        )
        key = steer_key(run["id"])
        queued = self.store.get_kv(key) or []
        self.store.set_kv(key, [*queued, f"{text}{att}"])
        interrupted = []
        for m in self._unresolved(run["id"]):
            kind, k = m["meta"].get("kind"), m["meta"].get("key") or ""
            if kind == "event":
                result = {
                    "interrupted": True,
                    "waiting_for": k,
                    "reason": "the user sent a new message; read it first",
                    "hint": "what you waited for keeps running: wait again to keep waiting, or "
                    "stop it (stop_round) if the user's message changes the plan",
                }
                if k.startswith("round:"):
                    rnd = self.store.get_round(k[len("round:") :])
                    if rnd:
                        result["round"] = _round_view(self.store, rnd)
            elif kind in ("approval", "user"):
                result = {
                    "approved": False,
                    "interrupted": True,
                    "reason": "the user wrote a message instead of answering; read it",
                }
            else:
                continue  # a background command: its result is still coming
            self.store.update_agent_msg(
                m["id"],
                content=json.dumps(result, ensure_ascii=False),
                status="done",
                meta={"full": result},
            )
            interrupted.append(k)
        if not self._unresolved(run["id"]):
            if run["status"] != "running":
                self.store.update_run(run["id"], status="running", waiting={})
            self.enqueue_first(lambda: self.step(run["id"]))
        return {"run_id": run["id"], "interrupted": interrupted, "status": run["status"]}

    def _flush_steer(self, run_id: str) -> None:
        key = steer_key(run_id)
        texts = self.store.get_kv(key)
        if not texts:
            return
        self.store.set_kv(key, None)
        live = self.planner.live_state(self.store.get_run(run_id)["project_id"])
        body = "\n\n".join(texts)
        self.store.add_agent_msg(
            run_id,
            "user",
            f"## Live state\n{live}\n\n## User (sent while you were working; this comes first)\n"
            f"{body}",
        )

    def _unresolved(self, run_id: str) -> list[dict]:
        return [
            m
            for m in self.store.agent_msgs(run_id)
            if m["role"] == "tool" and m["status"] != "done"
        ]

    def _cancelled(self, run_id: str) -> bool:
        run = self.store.get_run(run_id)
        return run is None or run["status"] == "cancelled"

    def _advance(self, run_id: str) -> None:
        run = self.store.get_run(run_id)
        if run is None or run["status"] in TERMINAL_RUN:
            return  # cancelled / finished: a late result must not bring it back to life
        if run["status"] == "delegated":
            # the CLI agent is waiting for this result itself (external_tool polling); do not queue
            # a local step
            return
        pending = self._unresolved(run_id)
        if not pending:
            self.store.update_run(run_id, status="running", waiting={})
            self.enqueue(lambda: self.step(run_id))
            return
        kinds = {m["meta"].get("kind") for m in pending}
        status = "waiting_user" if kinds & {"approval", "user"} else "waiting_event"
        self.store.update_run(
            run_id, status=status, waiting={"keys": [m["meta"].get("key") for m in pending]}
        )

    def _finish(self, run: dict, note: str | None, status: str, say_text: str | None = None):
        if self._cancelled(run["id"]):
            return  # you cancelled it: stay cancelled and say nothing more
        self.store.update_run(run["id"], status=status)
        text = say_text if say_text is not None else note
        if text:
            self.say_for(run["channel"])(text)
        if run["session_id"]:
            self.enqueue(lambda: self.prewarm(run["session_id"]))

    def prewarm(self, session_id: str) -> None:
        """Prewarm the cache for the next message.

        Measured (G0 baseline): the engine keeps a checkpoint "before the last message" of each request; a new request reuses it only if it
        matches an old request all the way up to there. Here we send [stable prefix + compacted history + placeholder user message] once,
        so your next message hits the checkpoint "before the placeholder". Skipped when resources do not allow (never competes with a render).
        """
        rm = self.studio.orch.resources
        if not rm.llm_admit()[0] or not self.planner.available():
            return
        session = self.store.get_session(session_id)
        if session is None:
            return
        msgs = [{"role": "system", "content": self.system_prompt(session["project_id"], session)}]
        upto = self.store.get_kv(f"agent_upto:{session_id}") or 0
        for r in self.store.runs(session_id):
            if r["created"] > upto and r["status"] in TERMINAL_RUN:
                msgs += self._compact(r)
        msgs.append({"role": "user", "content": "## Live state\n(warm-up)"})
        try:
            with rm.llm.inference():
                self.planner.backend.prewarm(msgs, tools=self.spec)
        except Exception:  # a failed prewarm affects no result
            log.warning("agent prewarm failed", exc_info=True)

    # ---- recovery and wake-up ----
    def resolve(self, key: str, result: dict) -> int:
        """Fill in waiting tool results (events / approvals / answers) and queue runs that can continue."""
        n = 0
        for m in self.store.pending_tool_msgs():
            if m["meta"].get("key") != key:
                continue
            self.store.update_agent_msg(
                m["id"],
                content=json.dumps(result, ensure_ascii=False),
                status="done",
                meta={"full": result},
            )
            n += 1
            self._advance(m["run_id"])
        return n

    def resolve_msg(self, m: dict, result: dict) -> None:
        self.store.update_agent_msg(
            m["id"],
            content=json.dumps(result, ensure_ascii=False),
            status="done",
            meta={"full": result},
        )
        self._advance(m["run_id"])

    def on_round_ready(self, rnd: dict) -> None:
        """A render result arrived: by continuation policy, hand it back to the LLM, auto next step, or bounded retry."""
        key = f"round:{rnd['id']}"
        for m in self.store.pending_tool_msgs():
            if m["meta"].get("key") != key:
                continue
            run = self.store.get_run(m["run_id"])
            pipe = (m["meta"].get("info") or {}).get("pipeline")
            outcome = classify_round(self.store, rnd["id"])
            if outcome == "running":
                # our watch timed out but ComfyUI is still rendering: say so instead of "failed"
                self.resolve_msg(m, still_running_view(self.store, rnd))
                continue
            retries = m["meta"].get("retries", 0)
            last = bool(pipe) and pipe["index"] >= len(pipe["steps"]) - 1
            action = self.policies.on_round(outcome, retries, bool(pipe), last)
            if action == "retry":
                new = self._retry(rnd, run)
                if pipe:
                    pipe["rounds"][-1] = new["id"]
                self.store.update_agent_msg(
                    m["id"],
                    meta={
                        "key": f"round:{new['id']}",
                        "retries": retries + 1,
                        "info": {"pipeline": pipe} if pipe else {},
                    },
                )
                self._log_policy(run, f"{outcome} → retry {retries + 1} (same parameters)")
                continue
            if action == "auto_next":
                pipe["index"] += 1
                nxt = self._queue_step(
                    {
                        "channel": run["channel"],
                        "project_id": run["project_id"],
                        "run_id": run["id"],
                    },
                    pipe["steps"][pipe["index"]],
                    rnd["id"],
                )
                pipe["rounds"].append(nxt["id"])
                self.store.update_agent_msg(
                    m["id"],
                    meta={"key": f"round:{nxt['id']}", "retries": 0, "info": {"pipeline": pipe}},
                )
                self._log_policy(
                    run,
                    f"step {pipe['index']} of {len(pipe['steps'])} done "
                    "→ next step queued (no LLM)",
                )
                continue
            if pipe:
                result = {
                    "pipeline": [
                        _round_view(self.store, self.store.get_round(r)) for r in pipe["rounds"]
                    ],
                    "finished": action == "finished",
                    "outcome": outcome,
                }
            else:
                result = {**_round_view(self.store, rnd), "outcome": outcome}
            self.resolve_msg(m, result)

    def _retry(self, rnd: dict, run: dict) -> dict:
        tasks = self.store.round_tasks(rnd["id"])
        seeds = [t["params"].get("seed") for t in tasks]
        return self.studio.start_round(
            rnd["template"],
            rnd["base_params"],
            rnd["n"],
            rnd["tier"],
            rnd["title"],
            origin=run["channel"],
            request="policy retry",
            parent_round=rnd["id"],
            project_id=rnd["project_id"],
            allow_unverified=True,
            seeds=seeds if all(isinstance(x, int) for x in seeds) else None,
        )

    def _log_policy(self, run: dict, text: str) -> None:
        self.studio.log("agent", "out", f"⚙️ policy: {text}", run["project_id"], run_id=run["id"])

    def on_stage_event(self, ev: dict) -> None:
        """A production stage changed: runs waiting on it continue once it stops running."""
        pid = ev["production"]["id"]
        key, pkey = stage_key(pid, ev["stage"]), production_key(pid)
        waiting = {m["meta"].get("key") for m in self.store.pending_tool_msgs()}
        if getattr(self, "production", None) is None or not ({key, pkey} & waiting):
            return
        # checked on the queue, not here: the engine emits before it starts the next stages
        self.enqueue(lambda: self._check_waits(pid, ev["stage"]))

    def on_production_deleted(self, pid: str) -> None:
        """A production was deleted: runs waiting on it or on one of its stages continue."""
        prefix = f"stage:{pid}:"
        for m in self.store.pending_tool_msgs():
            k = m["meta"].get("key") or ""
            if k == production_key(pid) or k.startswith(prefix):
                self.resolve_msg(
                    m,
                    {
                        "production_id": pid,
                        "deleted": True,
                        "error": "the user deleted this production",
                    },
                )

    def _check_waits(self, pid: str, stage: str) -> None:
        key, pkey = stage_key(pid, stage), production_key(pid)
        waiting = {m["meta"].get("key") for m in self.store.pending_tool_msgs()}
        if not ({key, pkey} & waiting):
            return
        plan = self.production.plan(pid)
        ev = {"stage": stage}
        st = next((s for s in plan["stages"] if s["id"] == ev["stage"]), None)
        if key in waiting and not (st is not None and st["state"] == "active"):
            self.resolve(key, stage_result(plan, ev["stage"]))
        if pkey in waiting and not production_busy(plan):
            for m in self.store.pending_tool_msgs():
                if m["meta"].get("key") == pkey:  # keep what the call itself reported
                    info = {
                        k: v
                        for k, v in (m["meta"].get("info") or {}).items()
                        if k != "production_id"
                    }
                    self.resolve_msg(m, {**info, **production_result(plan)})

    def on_round_decided(self, rnd: dict) -> None:
        """You decided with the normal review buttons: the approval request waiting on this round now has its answer."""
        d = rnd["decision"] or {}
        for m in self.store.pending_tool_msgs():
            if (
                m["meta"].get("kind") == "approval"
                and m["meta"].get("info", {}).get("round_id") == rnd["id"]
            ):
                self.resolve(
                    m["meta"]["key"],
                    {
                        "user_decision": d.get("action"),
                        "selected": d.get("idx"),
                        "role": d.get("role"),
                    },
                )
        self.on_round_ready(rnd)

    # ---- permissions: default (approve each) | bypass (no approvals); "always allow" rules ----
    def permission_mode(self) -> str:
        return self.store.get_kv("permission_mode") or getattr(
            self.cfg, "permission_mode", "default"
        )

    def allow_rules(self) -> list[str]:
        return list(self.store.get_kv("perm_allow") or [])

    def remember_rule(self, rule: str) -> None:
        rules = self.allow_rules()
        if rule not in rules:
            self.store.set_kv("perm_allow", [*rules, rule])

    def auto_approval(self, rule: str | None, bypassable: bool = True) -> str | None:
        if bypassable and self.permission_mode() == "bypass":
            return "bypass"
        if rule and rule in self.allow_rules():
            return "rule"
        return None

    def _run_approved(self, ctx: dict, act: dict, how: str):
        try:
            out = self.tools[act["tool"]].handler(ctx, act["args"])
        except (StudioError, ParamError, KeyError, ValueError, OSError, MCPError) as e:
            return Done({"approved": True, "auto": how, "error": str(e)})
        if isinstance(out, Done):
            return Done({"approved": True, "auto": how, **out.result})
        # runs in the background: noted in the message, the result comes back as usual
        out.info = {**out.info, "auto": how}
        return out

    def on_approval(self, msg_id: int, approve: bool, remember: bool = False) -> str:
        m = self.store.get_agent_msg(msg_id)
        if m is None or m["status"] == "done":
            return tr("agent_already_decided")
        run = self.store.get_run(m["run_id"])
        if approve and remember and m["meta"].get("rule"):
            self.remember_rule(m["meta"]["rule"])
        if not approve:
            self.resolve(m["meta"]["key"], {"approved": False, "note": "user declined"})
            return tr("agent_declined")
        act = m["meta"].get("on_approve") or {}
        ctx = {
            "run_id": run["id"],
            "call_id": m["tool_call_id"],
            "channel": run["channel"],
            "project_id": run["project_id"],
            "origin_text": run["origin_text"] or "",
            "say": self.say_for(run["channel"]),
        }
        try:
            out = self.tools[act["tool"]].handler(ctx, act["args"])
            # runs in the background after approval: switch to waiting for its result first, then
            # start
            if isinstance(out, Pending):
                self.store.update_agent_msg(
                    msg_id, meta={"key": out.key, "kind": out.kind, "approved": True}
                )
                self._advance(run["id"])
                if out.start:
                    out.start()
                return tr("agent_approved")
            result = {"approved": True, **out.result}
        except (StudioError, ParamError, KeyError, ValueError) as e:
            result = {"approved": True, "error": str(e)}
        self.resolve(m["meta"]["key"], result)
        return tr("agent_approved")

    def answer_pending_question(
        self, channel: str, session_id: str, text: str, attachments: list[dict] | None = None
    ) -> bool:
        answer = text + attachment_note(attachments)
        for run in self.store.runs(session_id, "waiting_user", "delegated"):
            if run["channel"] != channel:
                continue
            if self.resolve(f"ask:{run['id']}", {"answer": answer}):
                return True
        return False

    def on_resources_freed(self) -> None:
        for run in self.store.runs(None, "waiting_resources"):
            self.enqueue(lambda rid=run["id"]: self.step(rid))

    def recover(self) -> None:
        """Daemon restart: runs that can continue do; if the round a run waits for has finished, fill in the result directly."""
        for m in self.store.pending_tool_msgs():
            key = m["meta"].get("key") or ""
            if key.startswith("job:") and not self.toolbox.jobs.busy(key):
                # background tools were interrupted by the daemon restart: report that honestly and
                # let the agent decide whether to redo (commands are never rerun automatically)
                self.resolve_msg(m, {"error": "interrupted by a daemon restart; not rerun"})
                continue
            if key.startswith("round:"):
                rnd = self.store.get_round(key.split(":", 1)[1])
                if rnd and rnd["state"] != "generating":
                    self.on_round_ready(rnd)
            if key.startswith("production:") and getattr(self, "production", None) is not None:
                try:
                    plan = self.production.plan(key.split(":", 1)[1])
                except Exception as e:  # noqa: BLE001 — e.g. the production was deleted
                    self.resolve_msg(m, {"error": str(e)})
                    continue
                if not production_busy(plan):
                    info = {
                        k: v
                        for k, v in (m["meta"].get("info") or {}).items()
                        if k != "production_id"
                    }
                    self.resolve_msg(m, {**info, **production_result(plan)})
            if key.startswith("stage:") and getattr(self, "production", None) is not None:
                _, pid, stage = key.split(":", 2)
                try:
                    plan = self.production.plan(pid)
                except Exception as e:  # noqa: BLE001 — e.g. the production was deleted
                    self.resolve_msg(m, {"error": str(e)})
                    continue
                st = next((s for s in plan["stages"] if s["id"] == stage), None)
                if st is None or st["state"] != "active":
                    self.resolve_msg(m, stage_result(plan, stage))
        for run in self.store.runs(None, "running", "waiting_resources"):
            if not self._unresolved(run["id"]):
                self.enqueue(lambda rid=run["id"]: self.step(rid))

    def cancel(self, run_id: str) -> dict:
        """Stop a run for good: it stays cancelled even when an LLM call or a tool it started
        returns later, and the renders it was waiting for that have not started yet are dropped
        from the queue. Productions it started keep their state (pause or delete them there)."""
        self.store.update_run(run_id, status="cancelled")
        dropped = 0
        for m in self._unresolved(run_id):
            key = m["meta"].get("key") or ""
            if key.startswith("round:"):
                dropped += self._drop_queued(key.split(":", 1)[1])
            self.store.update_agent_msg(m["id"], content='{"cancelled": true}', status="done")
        return {"run_id": run_id, "dropped_tasks": dropped}

    def _drop_queued(self, round_id: str) -> int:
        n = 0
        for t in self.store.round_tasks(round_id):
            if t["state"] == "draft":
                self.store.transition(
                    t["id"], "failed", tr("task_cancelled_agent"), error="cancelled"
                )
                n += 1
        if n:
            self.studio.refresh_round(round_id)
        return n
