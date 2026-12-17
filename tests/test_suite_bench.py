"""One-click suite: local-assistant-bench items, their commands and headline numbers."""

import itertools
import json
from pathlib import Path

from video_agent.bench import suite
from video_agent.config import Settings


def _lab(tmp_path: Path) -> Path:
    lab = tmp_path / "lab"
    (lab / "paperwork" / "immigration").mkdir(parents=True)
    (lab / "pyproject.toml").write_text("[project]\nname='x'\n")
    imm = lab / "paperwork" / "immigration"
    (imm / "us-i90-renewal.json").write_text(json.dumps({"controlled": {"form": "x"}}))
    (imm / "self-pr.json").write_text(json.dumps({"id": "self-pr"}))  # not controlled
    (lab / "grounded" / "cases").mkdir(parents=True)
    (lab / "grounded" / "cases" / "dev.jsonl").write_text('{"id": "d1"}\n')
    return lab


def _cfg(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", bench_lab_dir=_lab(tmp_path))


def test_catalog_lists_lab_items_and_skips_a_missing_checkout(tmp_path):
    ids = [i["id"] for i in suite.catalog(_cfg(tmp_path))]
    assert ids[:4] == [
        "paperwork:parent-visitor",
        "paperwork:us-i90-renewal",
        "documents",
        "writing",
    ]
    assert "paperwork:self-pr" not in ids
    cfg = Settings(data_dir=tmp_path / "data", bench_lab_dir=tmp_path / "nowhere")
    assert not [i for i in suite.catalog(cfg) if i["group"] != "video"]


def test_paperwork_runs_in_the_lab_against_the_loaded_server_with_aco_as_guard(tmp_path):
    cfg = _cfg(tmp_path)
    spec = next(i for i in suite.catalog(cfg) if i["id"] == "paperwork:us-i90-renewal")
    ctx = {
        "model": "qwen4",
        "agents": ["local", "codex"],
        "judges": [],
        "seconds": 60,
        "out": tmp_path,
    }
    [step] = suite.steps(spec, ctx, cfg)
    cmd = step["cmd"]
    assert cmd[:4] == ["uv", "run", "--project", str(cfg.bench_lab_dir)]
    assert step["cwd"] == str(cfg.bench_lab_dir / "paperwork")
    args = dict(itertools.pairwise(cmd))
    assert args["--case"] == "us-i90-renewal" and args["--agents"] == "local,codex"
    assert args["--local-base-url"] == cfg.lms_url and args["--local-server-model"] == "qwen4"
    assert args["--guard-url"] == f"http://127.0.0.1:{cfg.web_port}/api/system"
    assert args["--judges"] == "none"


def test_documents_and_writing_are_scored_only_with_judges(tmp_path):
    cfg = _cfg(tmp_path)
    cat = {i["id"]: i for i in suite.catalog(cfg)}
    ctx = {"model": "m", "agents": ["local"], "judges": [], "seconds": 60, "out": tmp_path}
    assert len(suite.steps(cat["documents"], ctx, cfg)) == 1
    assert len(suite.steps(cat["writing"], ctx, cfg)) == 1
    ctx["judges"] = ["claude"]
    doc = suite.steps(cat["documents"], ctx, cfg)
    assert [s["cmd"][s["cmd"].index("documents/docbench.py") + 1] for s in doc] == [
        "answer",
        "judge",
        "summary",
    ]
    wr = suite.steps(cat["writing"], ctx, cfg)
    assert [s["cmd"][s["cmd"].index("groundbench") + 1] for s in wr] == [
        "draft",
        "judge",
        "judge",
        "score",
    ]
    assert wr[-1]["stdout"] == str(tmp_path / "score.json")


def test_writing_uses_the_held_out_split_when_present(tmp_path):
    cfg = _cfg(tmp_path)
    held = cfg.bench_lab_dir / "heldout" / "grounded"
    held.mkdir(parents=True)
    (held / "cases.jsonl").write_text('{"id": "a"}\n{"id": "b"}\n{"id": "c"}\n')
    (held / "split.json").write_text(json.dumps({"heldout_ids": ["a", "c"]}))
    path = suite._writing_cases(cfg.bench_lab_dir, tmp_path / "cases.jsonl")
    assert [json.loads(x)["id"] for x in path.read_text().splitlines()] == ["a", "c"]


def test_plan_names_the_online_services_it_would_use(tmp_path):
    cfg = _cfg(tmp_path)
    p = suite.plan("m", ["documents"], ["local", "codex"], cfg, judges=["claude"])
    assert p["online"] == ["claude"]  # codex only plays paperwork
    p = suite.plan("m", ["paperwork:*"], ["local", "codex"], cfg, judges=[])
    assert p["online"] == ["codex"]
    assert suite.plan("m", ["writing"], ["local"], cfg, judges=[])["online"] == []


def test_lab_headlines(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "summary.json").write_text(
        json.dumps(
            {"m": [{"score": 80, "total_s": 10, "fabrications": 1}, {"score": 60, "total_s": 30}]}
        )
    )
    _, s = suite.lab_headline({"kind": "documents"}, out, tmp_path / "log")
    assert s["m"]["score"] == 70.0 and s["m"]["seconds"] == 20.0 and s["m"]["fabrications"] == 1
    (out / "score.json").write_text(json.dumps({"clean_rate": 0.45, "coverage": 0.76}))
    _, s = suite.lab_headline({"kind": "writing"}, out, tmp_path / "log")
    assert s["writing"]["clean"] == 0.45
    batch = tmp_path / "batch"
    batch.mkdir()
    (batch / "manifest.json").write_text("{}")
    (batch / "report.json").write_text(
        json.dumps([{"brain": "local-controlled", "mode": "staged", "outcome": "completed"}])
    )
    log = tmp_path / "log"
    log.write_text(f'{{"run": "x"}}\n{batch}\n')
    runs, s = suite.lab_headline({"kind": "paperwork"}, out, log)
    assert runs == [str(batch)] and s["batch"]["local/staged"]["outcome"] == "completed"
