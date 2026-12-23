# aco_lw · Lightweight local video agent

中文版：[README.zh-CN.md](README.zh-CN.md)

A deterministic orchestrator drives a local ComfyUI (FLUX.2 for images, FreeVideo / MiniMax H3 for video). A local LLM (LM Studio, or an MLX server for models LM Studio can't prompt-cache) is an optional planner that wakes on demand. You review candidates in a web console or on Telegram; everything is organised into projects with sessions, a shared project memory and a versioned baseline pack.

- Operations: [`docs/runbook.md`](docs/runbook.md)

## Quick start

```sh
uv sync
cp config.example.toml config.toml        # optional: Telegram token, language, ports
uv run va daemon                          # worker + planner + Telegram + console
open http://127.0.0.1:8790                # console (English by default; EN / 中文 switch in the header)
```

Requirements today: Apple Silicon Mac, a running ComfyUI with the templates' models, and (optional) LM Studio. A one-line installer with a setup wizard is planned (phase 5).

## How it works

| Layer | Role |
|---|---|
| Orchestrator | The only component with side effects: validation, memory gate, submit, poll, collect, release, crash-safe recovery |
| Studio | Projects → rounds → tasks; review decisions (approve / redo / tweak / reject / change decision); baseline pack |
| Planner (optional) | Turns natural language into validated parameters; sessions, project memory, prompt-cache-friendly context |
| Channels | Web console and Telegram share the same actions |

## Command line

```sh
uv run va templates                                  # templates, tiers (✓ measured), parameters
uv run va round flux2-t2i -n 4 -p prompt="..."       # queue a round (executed by the daemon)
uv run va status [TASK_ID] · va project list|new|use|done · va pack · va mode
uv run va recover · va release
uv run pytest · uv run ruff check
```

Runtime data (SQLite, per-task manifests and outputs, baseline packs, uploads) lives in `data/` and is not tracked by git.

Document preparation: [scoped file, download, clock and PDF tools](docs/document-tools.md).

## Tab plugins and insurance agent

[Plugin installation and activation](docs/tab-plugins.md) · [Independent Ontario Insurance Agent](packages/insurance-agent/README.md). Real quotes come from assisted channels with per-insurer market coverage, with optional browser autofill that waits for approval at every step. Intake accepts text, images and PDFs. Enabling the Insurance tab makes ACO start its service.

## Data guard

Before running a tool call that can send data off this machine (web_fetch, MCP, delegation, network commands), the orchestrator checks it: secrets and protected paths are blocked; personal information and content read from local data need your approval. Configured under `data_guard` in `policies.yaml`, with optional hook commands. See [Data guard](docs/data-guard.md).
