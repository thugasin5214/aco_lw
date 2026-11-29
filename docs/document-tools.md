# Document preparation tools

Document tasks can use scoped orchestrator tools instead of requesting an arbitrary
shell command for every local operation. This keeps ordinary command approvals intact.
All calls and results use the existing agent history, job queue, recovery and MCP paths.

| Tool | Purpose | Boundary |
| --- | --- | --- |
| `get_current_time` | UTC and server-local date/time | No network; use returned timestamps rather than inferring dates |
| `make_directory` | Create output directories | Current run workspace only |
| `search_file` | Literal, case-insensitive text search with line numbers | Existing readable roots; bounded matches; PDFs use `inspect_pdf` |
| `download_document` | Download an original Canadian government/court PDF | Official HTTPS domain allowlist, GET only, no credentials/query/fragment, every redirect checked, 25 MiB limit |
| `inspect_pdf` | Text, AcroForm fields/options, encryption and XFA detection | Local readable PDFs, 25 MiB input limit; no JavaScript/XFA execution |
| `fill_pdf` | Fill supported AcroForm text/choice/checkbox fields | Separate output in this run, exact field names/options, preserve original, reopen and verify values |

`download_document` stores a SHA-256 and actual UTC retrieval timestamp in a
`.pdf.provenance.json` sidecar. `web_fetch` now also returns `retrieved_at`.
The agent receives a trusted UTC/local date in its prompt and can call
`get_current_time` for the exact time. A second message does not imply a new day.

Both network tools respect `execution.network: false`. Per-tool `allow: false` overrides
still apply. Arbitrary hosts, package installation, general shell commands and external
agents retain their existing approval paths; the new tools do not whitelist shell prefixes.
Allowed download domains are exact entries in `document_tools.OFFICIAL_DOCUMENT_HOSTS`.
For other sources, use the existing separately approved workflow.

## PDF behavior

Install the locked dependencies with `uv sync`; `pypdf[crypto]` supplies AES support.
No runtime package installation is performed. `read_file` directs PDF input to
`inspect_pdf` instead of decoding binary bytes as text.

Start by inspecting the actual template, then pass exact field names and supported
export values to `fill_pdf`. Outputs preserve the original template, and mismatched
readback, unknown/read-only fields, radio/push buttons, populated digital signatures
complex choice display/export appearances and XFA templates fail before publishing an output file. Empty-password encrypted
forms can be read; password-protected forms are reported without trying other passwords.

`readback_verified: true` verifies stored field values only. `official_validation` is
always false: visual layout, Acrobat/XFA execution, signatures and government barcodes
are not validated. XFA can override the displayed page, so writing only its AcroForm
values would risk presenting a blank or inconsistent application. XFA templates are
therefore refused rather than labelled successfully filled.

References: [pypdf form behavior](https://pypdf.readthedocs.io/en/stable/user/forms.html),
[pypdf AES dependencies](https://pypdf.readthedocs.io/en/stable/user/installation.html).

## Files and tool history

Writes are restricted to the **current** run, including when an absolute path is used.
Sibling run directories and symlink escapes are rejected. Reads retain the established
`data/` and skill-directory scope. These are path checks, not a replacement for an OS
sandbox for arbitrary shell commands.

Long synchronous results remain valid JSON. The returned envelope includes a preview,
`result_path` and the original length. The complete result is saved in the current
workspace and retained in the history's `meta.full`, so result truncation does not destroy
the audit trail or leave the model with malformed JSON. Read/search the saved result
with a small line range if necessary.

## Checks

```sh
uv run pytest -q tests/test_document_tools.py tests/test_toolbox.py tests/test_agent.py
uv run ruff check src/video_agent/document_tools.py src/video_agent/toolbox.py src/video_agent/agent.py tests/test_document_tools.py
```

Tests include actual PDF write/readback, AES templates, XFA refusal, invalid fields,
source preservation, cross-run/symlink escapes, blocked redirects, size/type limits,
network-off policy, background execution and valid long-result history. Runtime
downloads and live smoke artifacts belong in the ignored `data/` directory.
