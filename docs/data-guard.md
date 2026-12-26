# Data guard (outbound tool-call hook)

The orchestrator runs a data guard before every tool call that can send data off this machine.
It is configured in `policies.yaml` under `data_guard` (override in `data/policies.yaml`).

## What is checked

`data_guard.outbound` lists each outbound tool and the arguments that leave the machine:
`web_fetch` / `download_document` URLs, `mcp_call` server + tool + arguments, `delegate_agent` /
`delegate_freevideo` tasks, and `run_command` commands that can reach the network (curl, wget,
ssh, scp, rsync, git push, URLs, Python HTTP clients, ...). Local-only commands keep their normal
approval. MCP servers in `local_mcp_servers` are treated as local.

| Detector | Finds | Default |
|---|---|---|
| `secret` | secret values configured on this machine (aco API keys, Telegram token, `*_KEY` / `*_TOKEN` / `*_SECRET` env vars, the FreeVideo agent token) and common key formats | block |
| `protected_path` | the outbound text names a protected path (`curl -F f=@data/...`, `scp ~/.ssh/...`) | block |
| `tainted` | the text repeats content this run read from protected files or agent memory (8+ consecutive words, or the same email / 6+ digit number) | ask |
| `local_only` | the text repeats data a `local_only` tool returned (the US visa profile: names, numbers, addresses, long text) | block |
| `pii` | email, phone, SIN, card number, Canadian postal code, VIN, Ontario licence number, passport number, DS-160 application ID | ask |

Actions: `block` refuses the call (the agent gets an error, you get a notice), `ask` turns it into
an approval of that exact call showing what would be sent, `log` only records it, `off` disables
the detector. `bypass_skips_ask: false` (default) means `/permissions bypass` and "always allow"
rules do not skip data-guard approvals. Approving a flagged `run_command` / `mcp_call` covers its
normal approval too. `allow_values` lists values you are fine sending.

Secret values are compared in-process only; they never appear in messages, logs or hook input.

## Local-only data (US visa profile)

`data_guard.local_only` lists tools whose results must never leave this machine
(`visa_profile`, `visa_profile_update`). Besides the `local_only` detector above:

- A session in which such a result was returned stays on the local LLM from then on: `/model`
  online brains, `llm_fallback` and agent-CLI hand-overs are skipped, and the run waits for the
  local LLM instead (sticky per session, because earlier replies and summaries carry into later
  prompts). If the primary backend itself is online, the run waits and says why.
- These tools are refused to runs on an online model and to delegated agents (Claude Code /
  Codex over aco's MCP).
- `local_only_sinks` (`memory_write`, `propose_memory`): memory goes into every later system
  prompt, online models included, so writing local-only data there is blocked too.
- The plugin's files (`~/.local/share/us-visa-agent`) are a protected path, and commands naming
  `us-visa-agent` are refused (`toolbox.BLOCKED`): the agent reaches the profile only through the
  tools. The AIS password is never returned by the plugin's API, and the plugin's own HTTP
  client can only connect to `ais.usvisa-info.com`.

## External hooks

```yaml
data_guard:
  hooks:
    - {name: my-dlp, match: "web_fetch|mcp_call", command: "python3 ~/bin/dlp.py", timeout_s: 10, on_error: ask}
```

The command receives `{"tool", "args", "run_id", "findings"}` as JSON on stdin and answers
`{"decision": "allow|log|ask|block", "reason": "..."}` on stdout, or exits with code 2 to block
(stderr is the reason). Other exit codes, timeouts and invalid output use `on_error`.

## Limits

This is a guard on the tool calls the orchestrator executes, not a sandbox. It cannot see what an
approved command does after it starts, data hidden by encoding the agent invents (base64 of a
file is caught only via the protected path in the command), or what a delegated online agent
reads through its own tools. Pattern detectors can miss values or flag harmless ones; tune
`rules`, `protected_paths` and `allow_values` to your data.
