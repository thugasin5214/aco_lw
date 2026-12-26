"""Data guard: a pre-tool-call hook that keeps local data from leaving this machine.

The orchestrator calls `DataGuard.check` before running any tool that can send data outside
(`data_guard.outbound` in policies.yaml: web_fetch URLs, MCP arguments, delegated tasks, network
commands...). Each finding maps to an action from `data_guard.rules`:

- block: the call is refused; the agent gets an error and you get a notice.
- ask:   you approve or decline the exact call first (bypass mode does not skip it by default).
- log:   noted in the activity log only.

Detectors:
- secret:         known secret values (aco config keys, *_KEY / *_TOKEN env vars, the FreeVideo
                  token) and common key formats (private keys, sk-..., ghp_..., AKIA...).
- protected_path: the outbound text names a protected file or directory (e.g. `curl -F f=@data/x`).
- tainted:        the text repeats content this run read from protected local files or memory
                  (8+ consecutive words, or the same email / long number).
- pii:            email, phone, SIN, card number, Canadian postal code, VIN, Ontario licence,
                  passport number, DS-160 application ID.
- local_only:     the text repeats content this run got from a `local_only` tool (the US visa
                  profile): blocked by default. Such runs also never use an online model or
                  agent (`local_only_hit`, enforced in agent.py).

External hooks (`data_guard.hooks`) are commands you configure: they get the call as JSON on
stdin and answer `{"decision": "allow|ask|block", "reason": "..."}` on stdout (or exit 2 to
block). Secret values are never put in messages, logs or hook input findings.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote_plus

ACTIONS = ("off", "log", "ask", "block")
RANK = {"allow": 0, "off": 0, "log": 1, "ask": 2, "block": 3}

SECRET_PATTERNS = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("API key (sk-)", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Telegram bot token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    (
        "credential assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|password|passwd|access[_-]?token|auth[_-]?token)"
            r"\s*[:=]\s*['\"]?[^\s'\"&]{8,}"
        ),
    ),
]
SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.IGNORECASE)


def _luhn(digits: str) -> bool:
    total, odd = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if odd:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        odd = not odd
    return total % 10 == 0


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


PII_PATTERNS: list[tuple[str, re.Pattern, Callable[[str], bool] | None]] = [
    ("email", re.compile(r"[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"), None),
    (
        "phone",
        re.compile(r"(?<![\d-])(?:\+?1[-. ]?)?\(?[2-9]\d{2}\)?[-. ]\d{3}[-. ]\d{4}(?![\d-])"),
        None,
    ),
    (
        "SIN",
        re.compile(r"(?<![\d-])\d{3}[- ]\d{3}[- ]\d{3}(?![\d-])"),
        lambda m: _luhn(_digits(m)),
    ),
    (
        "card number",
        re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)"),
        lambda m: 13 <= len(_digits(m)) <= 19 and _luhn(_digits(m)),
    ),
    (
        "postal code",
        re.compile(
            r"(?<![A-Za-z0-9])[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z][ -]?\d[ABCEGHJ-NPRSTV-Z]\d"
            r"(?![A-Za-z0-9])",
            re.IGNORECASE,
        ),
        None,
    ),
    (
        "VIN",
        re.compile(
            r"(?<![A-Za-z0-9])(?=[A-HJ-NPR-Z0-9]*\d)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])"
            r"[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])"
        ),
        None,
    ),
    (
        "passport number",
        re.compile(r"(?<![A-Za-z0-9])[A-Z]{1,2}\d{6,8}(?![A-Za-z0-9])"),
        None,
    ),
    (
        "DS-160 application ID",
        re.compile(r"(?<![A-Za-z0-9])AA[0-9A-Z]{8}(?![A-Za-z0-9])"),
        lambda m: any(c.isdigit() for c in m[2:]),
    ),
    (
        "driver's licence",
        re.compile(r"(?<![A-Za-z0-9])[A-Z]\d{4}[- ]?\d{5}[- ]?\d{5}(?![A-Za-z0-9])"),
        None,
    ),
]

NETWORK_COMMAND = re.compile(
    r"https?://|ftp://|\b(?:curl|wget|ssh|scp|sftp|rsync|nc|ncat|netcat|telnet|ftp|socat|gh|"
    r"aws|gcloud|gsutil|az|rclone|sendmail|mail|mutt|httpie|http|xh|"
    r"git\s+(?:push|clone|fetch|pull|remote|send-email)|"
    r"(?:pip|uv|npm|pnpm|yarn)\s+(?:publish|upload))\b|"
    r"\b(?:requests|urllib|httpx|aiohttp|http\.client|socket|fetch)\b"
)
URL = re.compile(r"(?:https?|ftp)://\S+")
TOKEN = re.compile(r"[a-z0-9@._%+-]+|[\u3400-\u9fff]")
SHINGLE = 8  # consecutive tokens that count as "the same content"
MAX_TAINT_CHARS = 400_000


@dataclass
class Finding:
    detector: str  # secret | protected_path | tainted | local_only | pii | hook
    action: str  # log | ask | block
    detail: str  # human-readable, never contains a secret value

    def as_dict(self) -> dict:
        return {"detector": self.detector, "action": self.action, "detail": self.detail}


@dataclass
class Verdict:
    action: str = "allow"  # allow | log | ask | block
    findings: list[Finding] = field(default_factory=list)
    outbound: str = ""  # the text that would leave this machine (for the approval message)

    def add(self, finding: Finding) -> None:
        if finding.action == "off":
            return
        self.findings.append(finding)
        if RANK.get(finding.action, 0) > RANK[self.action]:
            self.action = finding.action


def _norm_tokens(text: str) -> list[str]:
    return TOKEN.findall(text.lower())


def _shingles(tokens: list[str]) -> set[int]:
    return {hash(tuple(tokens[i : i + SHINGLE])) for i in range(len(tokens) - SHINGLE + 1)}


def _atoms(text: str) -> set[str]:
    """Distinctive values: emails and tokens with 6+ digits (IDs, account / policy numbers)."""
    out = {m.lower() for m in PII_PATTERNS[0][1].findall(text)}
    for tok in re.findall(r"[A-Za-z0-9-]{6,}", text):
        if len(_digits(tok)) >= 6:
            out.add(tok.lower())
    return out


def _is_error(content: str) -> bool:
    """A refused / failed tool result carries no data."""
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        return False
    return isinstance(data, dict) and "error" in data and len(data) <= 3


def _profile_values(source: str) -> set[str]:
    """Distinctive string values in a JSON tool result (names, numbers, addresses): any value of
    5+ characters that is not a plain word, lower-cased. Labels and keys are skipped."""
    try:
        data = json.loads(source)
    except (TypeError, ValueError):
        return set()
    out: set[str] = set()
    skip = {
        # layout and generic answers that also appear in public pages (visa types, cities...)
        "form", "label", "label_zh", "missing", "key", "section", "field",
        "visa_category", "location", "status", "sex", "marital_status", "payer",
        "photo_ok", "all_no", "length_of_stay", "issuing_country", "nationality",
        "birth_country", "languages", "occupation",
    }  # fmt: skip

    def walk(v, key=""):
        if isinstance(v, dict):
            for k, x in v.items():
                if k not in skip:
                    walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str):
            s = v.strip().lower()
            distinctive = len(s) >= 5 and (" " in s or "@" in s or any(c.isdigit() for c in s))
            name = len(s) >= 4 and key in ("surname", "given_names", "native_name", "number")
            if distinctive or name:
                out.add(s)

    walk(data)
    return out


def _flatten(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


class DataGuard:
    def __init__(
        self,
        conf: dict,
        *,
        root: Path,
        history: Callable[[str], list[dict]] | None = None,
        resolve: Callable[[str, str], Path] | None = None,
        secrets: list[str] | None = None,
    ):
        self.conf = conf or {}
        self.root = root
        self.history = history  # run id -> agent messages (assistant tool_calls + tool results)
        self.resolve = resolve  # (run id, path argument) -> absolute path
        env = [v for k, v in os.environ.items() if SECRET_ENV.search(k)]
        self.secrets = sorted({s for s in [*(secrets or []), *env] if s and len(s) >= 12})

    # ---- configuration ----
    @property
    def enabled(self) -> bool:
        return bool(self.conf.get("enabled", True))

    def rule(self, detector: str) -> str:
        default = "block" if detector == "local_only" else "ask"
        action = (self.conf.get("rules") or {}).get(detector, default)
        return action if action in ACTIONS else "ask"

    def outbound_fields(self, tool: str) -> list[str] | None:
        return (self.conf.get("outbound") or {}).get(tool)

    def protected(self) -> list[Path]:
        out = []
        for p in self.conf.get("protected_paths") or []:
            path = Path(os.path.expanduser(str(p)))
            out.append((path if path.is_absolute() else self.root / path).resolve())
        return out

    # ---- the hook ----
    def check(self, run_id: str, tool: str, args: dict) -> Verdict:
        verdict = Verdict()
        if not self.enabled:
            return verdict
        sink = (self.conf.get("local_only_sinks") or {}).get(tool)
        if sink is not None:
            # memory goes into every later system prompt, online models included: local-only
            # data must not be written there
            text = "\n".join(_flatten(args[f]) for f in sink if args.get(f) not in (None, ""))
            verdict.outbound = text
            self._local_only(run_id, unquote_plus(text), verdict)
            return verdict
        fields_ = self.outbound_fields(tool)
        if fields_ is None:
            return verdict
        if tool == "mcp_call" and args.get("server") in set(
            self.conf.get("local_mcp_servers") or []
        ):
            return verdict
        text = "\n".join(_flatten(args[f]) for f in fields_ if args.get(f) not in (None, ""))
        if tool == "run_command" and not NETWORK_COMMAND.search(text):
            return verdict  # local-only commands keep their own approval
        allowed = [v for v in self.conf.get("allow_values") or [] if v]
        decoded = unquote_plus(text)
        for value in allowed:
            decoded = decoded.replace(value, " ")
        verdict.outbound = text
        self._secrets(decoded, verdict)
        self._paths(decoded, verdict)
        self._tainted(run_id, decoded, verdict)
        self._local_only(run_id, decoded, verdict)
        self._pii(decoded, verdict)
        self._hooks(run_id, tool, args, verdict)
        return verdict

    def _secrets(self, text: str, verdict: Verdict) -> None:
        action = self.rule("secret")
        if action == "off":
            return
        if any(s in text for s in self.secrets):
            verdict.add(Finding("secret", action, "a secret value configured on this machine"))
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                verdict.add(Finding("secret", action, label))

    def _paths(self, text: str, verdict: Verdict) -> None:
        action = self.rule("protected_path")
        if action == "off":
            return
        bare = URL.sub(" ", text)  # a URL path like https://x/data/ is not a local path
        home = str(Path.home())
        for raw in self.conf.get("protected_paths") or []:
            raw = str(raw).rstrip("/")
            path = Path(os.path.expanduser(raw))
            absolute = str(path if path.is_absolute() else (self.root / path).resolve())
            forms = {absolute}
            if absolute.startswith(home + "/"):
                forms.add("~" + absolute[len(home) :])
                forms.add("$HOME" + absolute[len(home) :])
            if not path.is_absolute() and not raw.startswith("~"):
                forms.add(raw)
            for form in forms:
                if re.search(r"(?<![\w.~/-])" + re.escape(form) + r"(?=$|[/\s'\"])", bare):
                    verdict.add(Finding("protected_path", action, raw))
                    break

    def local_only_tools(self) -> set[str]:
        return set(self.conf.get("local_only") or [])

    def _local_only_texts(self, run_id: str) -> list[tuple[str, str]]:
        """(tool name, result text) of every done result this run got from a local_only tool."""
        names = self.local_only_tools()
        if not (names and self.history):
            return []
        calls: dict[str, str] = {}
        out = []
        for m in self.history(run_id):
            if m.get("role") == "assistant":
                for c in m.get("tool_calls") or []:
                    if isinstance(c, dict) and c.get("id"):
                        calls[c["id"]] = c.get("name", "")
            elif m.get("role") == "tool" and m.get("status") == "done" and m.get("content"):
                name = calls.get(m.get("tool_call_id") or "", m.get("name") or "")
                if name in names and not _is_error(m["content"]):
                    out.append((name, m["content"][:MAX_TAINT_CHARS]))
        return out

    def local_only_hit(self, run_id: str) -> bool:
        """This run holds local-only data: it must stay on the local LLM."""
        return self.enabled and bool(self._local_only_texts(run_id))

    def _local_only(self, run_id: str, text: str, verdict: Verdict) -> None:
        action = self.rule("local_only")
        if action == "off":
            return
        shingles, atoms = _shingles(_norm_tokens(text)), _atoms(text)
        for name, source in self._local_only_texts(run_id):
            values = _profile_values(source)
            hit = (shingles and shingles & _shingles(_norm_tokens(source))) or (
                atoms & _atoms(source)
            )
            low = text.lower()
            hit = hit or any(v in low for v in values)
            if hit:
                verdict.add(Finding("local_only", action, f"data from {name}"))

    def _taint_texts(self, run_id: str) -> list[tuple[str, str]]:
        """(source label, text) for every result this run got from protected local data."""
        if not self.history:
            return []
        sources = set(self.conf.get("taint_sources") or [])
        always = set(self.conf.get("taint_always") or [])
        protected = self.protected()
        calls: dict[str, tuple[str, dict]] = {}
        out = []
        for m in self.history(run_id):
            if m.get("role") == "assistant":
                for c in m.get("tool_calls") or []:
                    try:
                        calls[c["id"]] = (c["name"], json.loads(c.get("arguments") or "{}"))
                    except (KeyError, TypeError, json.JSONDecodeError):
                        continue
            elif m.get("role") == "tool" and m.get("status") == "done" and m.get("content"):
                name, a = calls.get(m.get("tool_call_id") or "", (m.get("name") or "", {}))
                if name not in sources:
                    continue
                label = name
                if name not in always:
                    path = a.get("path")
                    try:
                        resolved = self.resolve(run_id, path) if (self.resolve and path) else None
                    except (ValueError, OSError):
                        resolved = None
                    if resolved is None or not any(resolved.is_relative_to(p) for p in protected):
                        continue
                    label = f"{name} {path}"
                out.append((label, m["content"][:MAX_TAINT_CHARS]))
        return out

    def _tainted(self, run_id: str, text: str, verdict: Verdict) -> None:
        action = self.rule("tainted")
        if action == "off":
            return
        tokens = _norm_tokens(text)
        shingles = _shingles(tokens)
        atoms = _atoms(text)
        for label, source in self._taint_texts(run_id):
            source_tokens = _norm_tokens(source)
            if (shingles and shingles & _shingles(source_tokens)) or (atoms & _atoms(source)):
                verdict.add(Finding("tainted", action, label))

    def _pii(self, text: str, verdict: Verdict) -> None:
        action = self.rule("pii")
        if action == "off":
            return
        bare = URL.sub(lambda m: unquote_plus(m.group(0).split("?", 1)[-1]), text)
        counts: dict[str, int] = {}
        for label, pattern, valid in PII_PATTERNS:
            for match in pattern.findall(bare if label != "email" else text):
                if valid is None or valid(match):
                    counts[label] = counts.get(label, 0) + 1
        for label, n in counts.items():
            verdict.add(Finding("pii", action, f"{label} ×{n}"))

    def _hooks(self, run_id: str, tool: str, args: dict, verdict: Verdict) -> None:
        for hook in self.conf.get("hooks") or []:
            if not re.fullmatch(str(hook.get("match", ".*")), tool):
                continue
            on_error = hook.get("on_error", "ask")
            payload = json.dumps(
                {
                    "tool": tool,
                    "args": args,
                    "run_id": run_id,
                    "findings": [f.as_dict() for f in verdict.findings],
                },
                ensure_ascii=False,
            )
            name = hook.get("name") or str(hook.get("command", ""))[:40]
            try:
                r = subprocess.run(
                    hook["command"],
                    shell=True,
                    input=payload,
                    capture_output=True,
                    text=True,
                    timeout=float(hook.get("timeout_s", 10)),
                    cwd=self.root,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired, KeyError) as e:
                verdict.add(Finding("hook", on_error, f"{name}: failed ({type(e).__name__})"))
                continue
            if r.returncode == 2:
                reason = (r.stderr or r.stdout).strip()[:300] or "blocked"
                verdict.add(Finding("hook", "block", f"{name}: {reason}"))
                continue
            if r.returncode != 0:
                verdict.add(Finding("hook", on_error, f"{name}: exit {r.returncode}"))
                continue
            try:
                answer = json.loads(r.stdout or "{}")
            except json.JSONDecodeError:
                verdict.add(Finding("hook", on_error, f"{name}: invalid JSON answer"))
                continue
            decision = answer.get("decision", "allow")
            if decision in ("log", "ask", "block"):
                reason = str(answer.get("reason") or decision)[:300]
                verdict.add(Finding("hook", decision, f"{name}: {reason}"))
