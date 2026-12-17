"""Bench cases: a brief, what must be delivered, what a scripted user says and when, what to check.

```yaml
id: s01-red-umbrella
title: The red umbrella
brief: |                      # what the user sends first (in the user's words)
  ...
target: {episodes: 1, seconds_per_episode: 30, aspect_ratio: "9:16"}
characters:                   # for face consistency; reference optional (else the first casting image)
  - {name: Lin, reference: null}
expect:
  must_keep: ["Lin finds the umbrella", "the ending happens at the bus stop"]   # judge checklist
  loras: []                   # LoRA files the case expects to be used (substring match)
  workflows: []               # saved ComfyUI workflows that fit (substring match), for reporting
user:
  approvals: approve          # approve | decline (installs / downloads are always declined)
  answer: "Your call — go ahead."   # reply to ask_user
  pick: 1                     # which candidate to pick when a round waits for the user
  steer:                      # messages sent mid-run
    - {after: first_video, say: "Make the last shot happen at night in the rain.",
       check: "the last shot is at night, in the rain"}
limits: {hours: 6}
```

`after`: first_image | first_video | first_round | run_done | seconds:N | stage:<id>.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ..config import ROOT

CASES_DIR = ROOT / "bench" / "cases"


class Target(BaseModel):
    episodes: int = 1
    seconds_per_episode: float = 30
    aspect_ratio: str = "16:9"


class Character(BaseModel):
    name: str
    # a fixed casting image (path relative to the repo, or absolute; data/bench/refs/ for local
    # ones): identity is measured against it, and with attach it is sent with the brief so every
    # brain starts from the same person
    reference: str | None = None
    attach: bool = False


class Expect(BaseModel):
    must_keep: list[str] = []
    loras: list[str] = []
    workflows: list[str] = []
    # extra judge axes for this case (judge.EXTRA_AXES): hook (viral short-drama hook / reversal /
    # cliffhanger), appeal (how attractive and fitting the leads look)
    judge: list[str] = []


class Steer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    after: str
    say: str
    check: str = ""


class User(BaseModel):
    approvals: str = "approve"
    answer: str = "Your call — go ahead."
    # how candidates are reviewed: a number = always take that one (a fixed baseline);
    # "judge" = the online judge looks at them like a demanding user: picks the best one if it
    # scores >= accept, else rejects all with a concrete note, at most max_rejects times per item
    pick: int | Literal["judge"] = 1
    accept: int = 3
    max_rejects: int = 2
    # what the user wants from candidates (default: the brief)
    criteria: str = ""
    # scripted rejections: the first reviews are rejected with these notes, in order (tests the
    # feedback loop the same way every run)
    reject_first: list[str] = []
    steer: list[Steer] = []


class Limits(BaseModel):
    hours: float = 6


class ProductionPlan(BaseModel):
    """A plan-only case: the runner starts a production from a long source text, approves every
    planning stage, and stops at `stop_at` (left unapproved, so nothing after it is rendered).
    The brain under test writes the plan: its skill stages run on that backend."""

    model_config = ConfigDict(extra="forbid")
    workflow: str = "novel-to-series"
    source: str  # text file, relative to the repository root
    settings: dict = {}
    stop_at: str = "storyboard"


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    title: str
    source: str = "aco"  # aco | vahbench
    brief: str
    target: Target = Field(default_factory=Target)
    characters: list[Character] = []
    expect: Expect = Field(default_factory=Expect)
    user: User = Field(default_factory=User)
    limits: Limits = Field(default_factory=Limits)
    # default sampling profile of the run's renders: draft for fast iteration (identity, motion,
    # agent behaviour), standard when final image quality is what the case measures
    sampling: Literal["draft", "preview", "standard"] = "draft"
    # VAHBench's prompt folder name (prompt_01_...) for export; ours get prompt_<id>
    prompt_dir: str | None = None
    # plan-only production case (see ProductionPlan); the brief is then only shown to the judge
    production: ProductionPlan | None = None

    @property
    def folder(self) -> str:
        return self.prompt_dir or f"prompt_{self.id.replace('-', '_')}"

    def delivery_note(self) -> str:
        t = self.target
        return (
            f"\n\nDeliver {t.episodes} finished episode file(s), about {t.seconds_per_episode:g} s "
            f"each, aspect {t.aspect_ratio}. When they are done, send them to me with send_file "
            "(one file per episode, in order) and tell me what you made."
        )


def _files(extra: Path | None) -> list[Path]:
    dirs = [CASES_DIR, *([extra] if extra else [])]
    return [f for d in dirs if d.is_dir() for f in sorted(d.glob("*.yaml"))]


def load(case_id: str, extra: Path | None = None) -> Case:
    for f in _files(extra):
        data: Any = yaml.safe_load(f.read_text())
        if data and data.get("id") == case_id:
            return Case(**data)
    raise KeyError(f"no bench case {case_id}")


def all_cases(extra: Path | None = None) -> list[Case]:
    """Our cases (bench/cases) and imported ones (data/bench/cases)."""
    return [Case(**yaml.safe_load(f.read_text())) for f in _files(extra)]
