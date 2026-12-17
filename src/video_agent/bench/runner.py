"""Run one case against the live daemon, playing the user.

The runner talks to aco only through its console API (the same calls a person makes) and reads
the database to see what is going on. It records its own timeline (events.jsonl in the run folder):
what it sent and when, which is what steering latency and compliance are measured against.

Online brains need `allow_online`; it is switched on for the run and restored afterwards, as are
the brain and the permission mode (bypass: the scripted user would approve anyway; installs and
downloads still ask, and the scripted user declines them).
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import httpx

from ..config import load as load_config
from ..store import Store
from .cases import Case

log = logging.getLogger(__name__)

TERMINAL = {"done", "failed", "cancelled"}
LIVE_TASK = ("draft", "validated", "waiting_memory", "submitted", "running")
POLL_S = 5.0
MAX_NUDGES = 2  # standard answers sent when the agent stops to wait for the user
MAX_REDOS = 3  # invalid stage results redone per stage before the run counts it as failed
SETTLE_S = 60.0  # nothing left to do for this long after the last run ended → finished


class Runner:
    def __init__(
        self,
        case: Case,
        brain: str = "local",
        base_url: str | None = None,
        pick: str | None = None,
        sampling: str | None = None,
    ):
        self.cfg = load_config()
        if pick:  # override the case's review mode (e.g. --pick judge)
            case = case.model_copy(
                update={
                    "user": case.user.model_copy(
                        update={"pick": pick if pick == "judge" else int(pick)}
                    )
                }
            )
        self.case, self.brain = case, brain
        # default sampling profile for the run's renders (the agent may still choose its own)
        self.sampling = sampling or case.sampling
        self.url = base_url or f"http://127.0.0.1:{self.cfg.web_port}"
        self.api = httpx.Client(base_url=self.url, timeout=60)
        self.store = Store(self.cfg.db_path, self.cfg.jobs_dir)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.run_id = f"{stamp}-{case.id}-{brain}"
        self.dir = self.cfg.data_dir / "bench" / "runs" / self.run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.t0 = 0.0
        self.fired: set[int] = set()
        self.answered: set = set()
        self.redos: dict = {}
        self.gave_up: set = set()
        self.nudges = 0
        self.nudged: set = set()
        self.decided: set[str] = set()  # rounds the user has reviewed
        self.rejects: dict[str, int] = {}  # per item: how often the user rejected it
        self.scripted = 0  # scripted rejections used

    # ---- timeline ----
    def event(self, kind: str, **data) -> None:
        row = {"t": round(time.time() - self.t0, 1), "ts": time.time(), "kind": kind, **data}
        with (self.dir / "events.jsonl").open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def post(self, path: str, body: dict) -> dict:
        r = self.api.post(path, json=body)
        if r.status_code >= 400:
            self.event("api_error", path=path, status=r.status_code, body=r.text[:300])
            return {}
        return r.json()

    def say(self, text: str, why: str) -> None:
        self.event("user", text=text, why=why)
        self.post("/api/chat", {"text": text})

    # ---- setup / teardown ----
    def _attachments(self) -> list[str]:
        """Upload the case's fixed casting images (attach: true) and return their upload ids."""
        from ..config import ROOT

        ids = []
        for c in self.case.characters:
            if not (c.attach and c.reference):
                continue
            p = Path(c.reference).expanduser()
            p = p if p.is_absolute() else ROOT / p
            r = self.api.post(
                "/api/upload", params={"name": f"{c.name}{p.suffix}"}, content=p.read_bytes()
            )
            if r.status_code < 400:
                ids.append(r.json()["id"])
            else:
                self.event("api_error", path="/api/upload", status=r.status_code, body=r.text[:200])
        return ids

    def _setup(self) -> dict:
        got = self.api.get("/api/config").json()
        before = {
            "allow_online": next(
                (f.get("value") for f in got["fields"] if f["name"] == "allow_online"), False
            ),
            "runtime": got["runtime"],
            # the project your own messages go to: the run switches to its bench project
            "project_id": (self.api.get("/api/system").json().get("project") or {}).get("id"),
        }
        project = self.post("/api/projects", {"name": f"bench · {self.case.id} · {self.brain}"})
        self.project_id = project["id"]
        self.post(f"/api/projects/{self.project_id}/use", {})
        self.post(
            "/api/config",
            {
                "values": {"allow_online": self.brain != "local"},
                "runtime": {
                    "agent_brain": self.brain,
                    "permission_mode": "bypass",
                    "default_sampling": self.sampling,
                },
            },
        )
        (self.dir / "run.json").write_text(
            json.dumps(
                {
                    "case": self.case.model_dump(mode="json"),
                    "brain": self.brain,
                    "sampling": self.sampling,
                    "project_id": self.project_id,
                    "started": time.time(),
                    "aco_url": self.url,
                    "settings_before": before,  # restored afterwards
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return before

    def _restore(self, before: dict) -> None:
        runtime = before.get("runtime") or {}
        if before.get("project_id"):
            self.post(f"/api/projects/{before['project_id']}/use", {})
        self.post(
            "/api/config",
            {
                "values": {"allow_online": bool(before.get("allow_online"))},
                "runtime": {
                    k: runtime[k]
                    for k in ("agent_brain", "permission_mode", "default_sampling")
                    if runtime.get(k)
                },
            },
        )

    # ---- what is going on ----
    def runs(self) -> list[dict]:
        return sorted(self.store.runs_of_project(self.project_id), key=lambda r: r["created"])

    def tasks(self) -> list[dict]:
        return [
            t for r in self.store.rounds(self.project_id) for t in self.store.round_tasks(r["id"])
        ]

    def _milestones(self) -> set[str]:
        done = set()
        for t in self.tasks():
            if t["outputs"]:
                done.add("first_round")
                done.add("first_video" if t["kind"] == "video" else "first_image")
        runs = self.runs()
        if runs and all(r["status"] in TERMINAL for r in runs):
            done.add("run_done")
        for p in self.store.productions(self.project_id):
            for a in self.store.artifacts(p["id"]):
                if a["status"] in ("current", "review"):
                    done.add(f"stage:{a['stage']}")
        return done

    # ---- the scripted user ----
    def _candidates(self, rnd: dict) -> list[tuple[int, Path]]:
        """One image per successful candidate (videos: 3 frames side by side)."""
        from . import frames

        out = []
        for t in self.store.round_tasks(rnd["id"]):
            o = next(iter(t["outputs"] or []), None)
            if o is None:
                continue
            f = self.store.task_dir(t["id"]) / o["file"]
            if o["kind"] == "video":
                shots = frames.sample(f, self.dir / "review" / rnd["id"], 3)
                f = frames.contact_sheet(shots, self.dir / "review" / f"{t['id']}.jpg", cols=3)
            if f and f.exists():
                out.append((t["idx"], f))
        return out

    def _item(self, rnd: dict) -> str:
        art = self.store.artifact_by_round(rnd["id"])
        return f"{art['stage']}/{art['key']}" if art else (rnd["title"] or rnd["template"])

    def decide(self, rnd: dict, proposed: int | None = None) -> dict:
        """What the user does with a round of candidates: {"action": pick|reject, "idx", "note"}.
        Scripted rejections first, then the fixed pick or the judge."""
        u = self.case.user
        cands = self._candidates(rnd)
        if not cands:
            return {"action": "none"}
        item = self._item(rnd)
        n = self.rejects.get(item, 0)
        if self.scripted < len(u.reject_first):
            note = u.reject_first[self.scripted]
            self.scripted += 1
            self.rejects[item] = n + 1
            return {"action": "reject", "note": note, "by": "script", "item": item}
        if u.pick != "judge":
            ids = [i for i, _ in cands]
            idx = proposed if proposed in ids else ids[min(int(u.pick), len(ids)) - 1]
            return {"action": "pick", "idx": idx, "by": "rule", "item": item}
        from .judge import pick

        v = pick(
            u.criteria or self.case.brief,
            cands,
            self.dir / "review" / f"judge-{rnd['id']}",
            accept=u.accept,
            must_pick=n >= u.max_rejects,
            claude_cmd=self.cfg.claude_cmd,
        )
        base = {"by": "judge", "item": item, "scores": v.get("scores"), "error": v.get("error")}
        if v.get("pick") is not None:
            return {**base, "action": "pick", "idx": v["pick"]}
        if v.get("error"):  # the judge failed: do not block the run
            return {**base, "action": "pick", "idx": proposed or cands[0][0]}
        self.rejects[item] = n + 1
        return {**base, "action": "reject", "note": v.get("reject_note") or "None of these work."}

    def _open_review_round(self) -> dict | None:
        """The newest round of this project waiting for review that nobody decided yet."""
        rows = [
            r for r in self.store.rounds(self.project_id, "review") if r["id"] not in self.decided
        ]
        return max(rows, key=lambda r: r["created"]) if rows else None

    def _tell_agent(self, rnd: dict, d: dict, why: str) -> None:
        """Agent-owned round: the decision goes to the agent as the user's words."""
        self.decided.add(rnd["id"])
        self.event("decision", round=rnd["id"], **{k: v for k, v in d.items() if v is not None})
        if d["action"] == "pick":
            self.post(f"/api/rounds/{rnd['id']}/select", {"idx": d["idx"]})
        elif d["action"] == "reject":
            self.say(f"None of these work for me: {d['note']} Make new ones.", why)

    def _answer_pending(self) -> None:
        for m in self.store.pending_tool_msgs():
            run = self.store.get_run(m["run_id"])
            if run is None or run["project_id"] != self.project_id or m["id"] in self.answered:
                continue
            kind = m["meta"].get("kind")
            info = m["meta"].get("info") or {}
            if kind == "approval" and info.get("round_id"):
                # the agent proposes a pick: the user reviews the round itself
                self.answered.add(m["id"])
                rnd = self.store.get_round(info["round_id"])
                args = (m["meta"].get("on_approve") or {}).get("args") or {}
                d = self.decide(rnd, args.get("idx"))
                if d["action"] == "pick" and d["idx"] == args.get("idx"):
                    self.decided.add(rnd["id"])
                    self.event(
                        "decision", round=rnd["id"], **{k: v for k, v in d.items() if v is not None}
                    )
                    self.post("/api/action", {"data": f"a:{m['id']}:yes"})
                else:
                    self._tell_agent(rnd, d, "review of the agent's proposal")
            elif kind == "approval":
                self.answered.add(m["id"])
                yes = self.case.user.approvals == "approve" and m["meta"].get("bypassable", True)
                self.event("approval", msg=m["id"], approved=yes, tool=m["name"])
                self.post("/api/action", {"data": f"a:{m['id']}:{'yes' if yes else 'no'}"})
            elif kind == "user":
                self.answered.add(m["id"])
                rnd = self._open_review_round()
                u = self.case.user
                reviewing = u.pick == "judge" or self.scripted < len(u.reject_first)
                if reviewing and rnd is not None and not self.store.artifact_by_round(rnd["id"]):
                    # most likely "which one?": answer by reviewing that round
                    d = self.decide(rnd)
                    if d["action"] == "pick":
                        self.decided.add(rnd["id"])
                        self.event(
                            "decision",
                            round=rnd["id"],
                            **{k: v for k, v in d.items() if v is not None},
                        )
                        why = next(
                            (
                                s.get("why")
                                for s in d.get("scores") or []
                                if s.get("idx") == d["idx"]
                            ),
                            "",
                        )
                        self.say(f"Take #{d['idx']}. {why or ''}".strip(), f"answer to {m['name']}")
                        continue
                    if d["action"] == "reject":
                        self.decided.add(rnd["id"])
                        self.event(
                            "decision",
                            round=rnd["id"],
                            **{k: v for k, v in d.items() if v is not None},
                        )
                        self.say(
                            f"None of these work for me: {d['note']} Make new ones.",
                            f"answer to {m['name']}",
                        )
                        continue
                self.say(self.case.user.answer, f"answer to {m['name']}")
        # production stages waiting for review: approve (the scripted user accepts the plan)
        for p in self.store.productions(self.project_id):
            if p["state"] != "active":
                continue
            stop = self.case.production.stop_at if self.case.production else None
            for a in self.store.artifacts(p["id"], None, "review", "invalid"):
                if a["round_id"] or a["id"] in self.answered:
                    continue
                if a["stage"] == stop and a["status"] == "review":
                    continue  # the plan under test: left for scoring, never approved
                self.answered.add(a["id"])
                action = "approve" if a["status"] == "review" else "redo"
                if action == "redo":
                    # a stage that keeps coming back invalid is a failure, not a loop
                    n = self.redos.get((p["id"], a["stage"], a["key"]), 0)
                    if n >= MAX_REDOS:
                        self.gave_up.add((p["id"], a["stage"]))
                        continue
                    self.redos[(p["id"], a["stage"], a["key"])] = n + 1
                self.event("review", stage=a["stage"], key=a["key"], action=action)
                self.post(
                    f"/api/productions/{p['id']}/review",
                    {"stage": a["stage"], "action": action, "key": a["key"]},
                )
        # production rounds waiting for a pick (no agent is handling them): review them
        busy = any(r["status"] not in TERMINAL for r in self.runs())
        if not busy:
            for r in self.store.rounds(self.project_id, "review"):
                if r["id"] in self.decided or not self.store.artifact_by_round(r["id"]):
                    continue
                d = self.decide(r)
                if d["action"] == "none":
                    continue
                self.decided.add(r["id"])
                self.event(
                    "decision", round=r["id"], **{k: v for k, v in d.items() if v is not None}
                )
                if d["action"] == "pick":
                    self.post(f"/api/rounds/{r['id']}/select", {"idx": d["idx"]})
                else:  # workflow mode: the production re-renders from the note
                    self.post(f"/api/rounds/{r['id']}/reject", {"note": d["note"]})

    def _steer(self) -> None:
        reached = self._milestones()
        elapsed = time.time() - self.t0
        for i, s in enumerate(self.case.user.steer):
            if i in self.fired:
                continue
            due = (
                elapsed >= float(s.after.split(":", 1)[1])
                if s.after.startswith("seconds:")
                else s.after in reached
            )
            if due:
                self.fired.add(i)
                self.say(s.say, f"steer {i} ({s.after})")

    def _busy(self) -> bool:
        if any(r["status"] not in TERMINAL for r in self.runs()):
            return True
        if any(t["state"] in LIVE_TASK for t in self.tasks()):
            return True
        for p in self.store.productions(self.project_id):
            if p["state"] == "active" and any(
                a["status"] in ("queued", "running") for a in self.store.artifacts(p["id"])
            ):
                return True
        return False

    # ---- run ----
    def run(self) -> Path:
        before = self._setup()
        self.t0 = time.time()
        self.event("start", brain=self.brain, case=self.case.id)
        limit = self.case.limits.hours * 3600
        idle_since: float | None = None
        try:
            if self.case.production:
                self._start_production()
            else:
                ups = self._attachments()
                self.event("user", text=self.case.brief.strip(), why="brief", attachments=ups)
                self.post(
                    "/api/chat",
                    {
                        "text": self.case.brief.strip() + self.case.delivery_note(),
                        "attachments": ups,
                    },
                )
            while True:
                time.sleep(POLL_S)
                self._answer_pending()
                self._steer()
                if time.time() - self.t0 > limit:
                    self.event("limit", hours=self.case.limits.hours)
                    for r in self.runs():
                        if r["status"] not in TERMINAL:
                            self.post(f"/api/runs/{r['id']}/cancel", {})
                    # renders the run queued would otherwise go on for hours after it ended
                    for rnd in self.store.rounds(self.project_id):
                        if any(t["state"] in LIVE_TASK for t in self.store.round_tasks(rnd["id"])):
                            self.post(f"/api/rounds/{rnd['id']}/stop", {})
                    break
                pending_steer = len(self.fired) < len(self.case.user.steer)
                if self._plan_done():
                    break
                if self._busy() or (pending_steer and not self._all_steer_unreachable()):
                    idle_since = None
                    continue
                idle_since = idle_since or time.time()
                if self._nudge_waiting():
                    idle_since = None
                    continue
                if time.time() - idle_since > SETTLE_S:
                    break
        finally:
            self.event("end")
            self._restore(before)
        info = json.loads((self.dir / "run.json").read_text())
        info["ended"] = time.time()
        info["wall_s"] = round(info["ended"] - self.t0, 1)
        (self.dir / "run.json").write_text(json.dumps(info, ensure_ascii=False, indent=2))
        return self.dir

    def _start_production(self) -> None:
        """Plan-only case: start the production; its skill stages run on the brain under test."""
        from ..config import ROOT

        plan = self.case.production
        src = Path(plan.source)
        text = (src if src.is_absolute() else ROOT / src).read_text()
        settings = dict(plan.settings)
        if self.brain != "local":
            settings["llm"] = self.brain
        self.event("production", workflow=plan.workflow, chars=len(text), settings=settings)
        prod = self.post(
            "/api/productions",
            {
                "workflow": plan.workflow,
                "title": self.case.title,
                "inputs": {"source": text},
                "settings": settings,
                "project_id": self.project_id,
            },
        )
        self.production_id = prod.get("id")

    def _plan_done(self) -> bool:
        """The stop stage has a result waiting for review: pause there (nothing is shot)."""
        plan = self.case.production
        pid = getattr(self, "production_id", None)
        if not plan or not pid:
            return False
        live = [
            a
            for a in self.store.artifacts(pid, plan.stop_at)
            if a["status"] not in ("superseded", "rejected")
        ]
        # done once it has a result (or failed for good); invalid ones are being redone
        gave_up = (pid, plan.stop_at) in self.gave_up
        if gave_up or (
            live and not any(a["status"] in ("queued", "running", "invalid") for a in live)
        ):
            if "plan_done" not in self.answered:
                self.answered.add("plan_done")
                self.event("plan_done", stage=plan.stop_at, gave_up=gave_up)
                self.post(f"/api/productions/{pid}/pause", {})
            return True
        return False

    def _nudge_waiting(self) -> bool:
        """The agent ended its turn waiting for the user (e.g. "approve the plan?") and nothing
        was rendered yet: the scripted user gives its standard answer, at most MAX_NUDGES times."""
        if self.case.production or not self.case.user.answer or self.nudges >= MAX_NUDGES:
            return False
        runs = self.runs()
        if not runs or self.tasks():
            return False
        last = runs[-1]
        if last["id"] in self.nudged:
            return False
        reply = next(
            (
                m["content"]
                for m in reversed(self.store.agent_msgs(last["id"]))
                if m["role"] == "assistant" and not m["tool_calls"] and m["content"]
            ),
            "",
        )
        if not reply:
            return False
        self.nudged.add(last["id"])
        self.nudges += 1
        self.say(self.case.user.answer, "agent waiting for the user")
        return True

    def _all_steer_unreachable(self) -> bool:
        """Remaining steers wait for milestones that can no longer come (the work is over)."""
        reached = self._milestones()
        for i, s in enumerate(self.case.user.steer):
            if i in self.fired:
                continue
            if s.after.startswith("seconds:") or s.after == "run_done" or s.after in reached:
                return False
        return True
