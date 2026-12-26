# Ontario Insurance Agent · 安省车房险助手

An independent local package: no ACO, ComfyUI, video model or ACO database required.

**Current status:** real quotes are collected through **assisted channels**: the page lists
verified Ontario quote channels with the share of the auto market each reaches, prepares the
answers from your saved profile, and imports the quote you get (screenshot recognized locally,
or numbers typed in). Optional browser autofill fills the official form one page at a time,
and only after you approve each step. The portable `../../skills/ontario-insurance/SKILL.md` guides a separately
available browser-capable agent. Preparing a handoff does not launch that agent.

## Run

From the repository root:

```sh
uv run --project packages/insurance-agent insurance-agent demo
uv run --project packages/insurance-agent insurance-agent serve --port 8791
```

Open <http://127.0.0.1:8791/>. Click **运行模拟自动询价 / Run simulated shopping**.
The simulation discovers four fictional channels, collects nine offers, records one timeout,
rejects three offers with different coverage, and compares bundles against standalone pairs.
Maple auto + Cedar home costs **fictional CAD 2,600**, versus the cheapest comparable bundle
at **fictional CAD 2,700**. These fixtures are not actuarial estimates and do not depend on
real-world prices. No personal data or network access is needed for the simulation.
To test other synthetic inputs, edit the profile and click **用此资料模拟询价**, or run
`insurance-agent demo --case-file fake-case.json`. Prices remain deterministic fixtures,
not a pricing model.

To install outside the repository:

```sh
uv pip install ./packages/insurance-agent
insurance-agent serve
```

The package can be copied or built into a wheel independently. Runtime dependencies are
FastAPI, Pydantic and Uvicorn, plus the PyObjC Vision/Quartz bridges on macOS for local image recognition. Data defaults to `~/.local/share/insurance-agent/`;
use `insurance-agent --data-dir PATH ...` to isolate it. Local files are private but not
encrypted at rest; do not commit or publicly share the case database.

## Enter your information (no chat upload needed)

The home page opens a blank six-step form: basics, drivers, vehicles, home, coverage and review.
Add/remove drivers and vehicles as needed. Unknown facts remain blank. Drafts auto-save to the
private local database and restore after reload; a revision check prevents another open tab
from silently overwriting newer changes. **Save draft** works with incomplete information.
**Save quote profile** creates a separate immutable case. Editing or importing information
invalidates the selected case and consent until the updated profile is saved again.

At the top, **用文字、图片或 PDF 辅助填写 / Fill from text, a photo or a PDF** accepts:

- Typed fields or pasted text, preferably one `label: value` per line (English or Chinese).
- PNG, JPG, HEIC/HEIF and WebP images up to 10 MB / 50 megapixels, including policy or quote screenshots.
- PDFs up to 25 MB (first 20 pages), e.g. a policy declaration, pink slip or renewal notice. The text
  layer and filled form-field values are read with PDFKit; pages without a text layer (scans) are
  rendered and OCR'd. Password-protected PDFs are refused; remove the password first.

Image and PDF reading runs on this Mac using [Apple Vision](https://developer.apple.com/documentation/vision/recognizing-text-in-images),
through PyObjC; no image/text is sent to an external recognition or model service. Originals
are transient and removed after recognition. OCR text stays in the current page until cleared
or reloaded. Only fields you confirm are saved to the draft. There is no document upload archive or cloud
OCR in this version. On non-macOS systems, use typed/pasted text.

Extraction is conservative and label-based, not arbitrary document understanding. It supports
common address, vehicle, age, date and coverage amount fields. Unknown labels, ambiguous units
(e.g. square metres vs square feet) and conflicting values must be entered manually. For tables,
OCR reading order can differ from the visual layout. Each suggestion shows its destination,
editable value, current value and source line. Existing fields are unchecked by default.
Review them and click **应用所选字段 / Apply selected fields**. Driver/vehicle suggestions target
the first entry; other household members/vehicles can be entered using the repeatable form.

Demo data is never prefilled into a new personal draft. **Load demo information** asks before
replacing the draft. **Run demo without changing my information** leaves the form intact.
Demo-marked cases cannot be handed to real providers.

## Real quotes and insurer coverage

**Quote channels & insurer coverage** lists the channels and, for the ticked ones, the share of
Ontario private auto premium they can quote. Shares are FSRA's published 2025 figures by
insurance company (`ontario_auto_market.json`, from the FSRA auto rate approvals database).
Each channel-to-company mapping carries a basis:

| Basis | Meaning | Counted in |
|---|---|---|
| `official_site` | The insurer's own site quotes Ontario online; FSRA lists that site for the company | confirmed |
| `named_partner` | The channel's public page names the insurer; the list is partial | confirmed |
| `inferred` | Brand/ownership mapping not printed by FSRA (Aviva Direct, RBC) | possible (estimate) |
| `upper_bound` | Insurers an independent broker *could* place; each brokerage has only some | possible (estimate) |

As of 2026-12-17: the nine insurer websites confirm about 49% of the market; adding Ratehub's
named partners gives about 57%; with inferred mappings and the broker upper bound, about 96%.
Most of the remainder of Intact, Aviva and Definity (Economical) is sold only through brokers.
RATESDOTCA refuses automated reading of its partner list, so it counts as 0%. No public
per-insurer share exists for Ontario home insurance; channels only mark whether they quote home.

`insurance-agent channels` and `insurance-agent coverage --channels td,belairdirect` print the
same data. To get a quote: save the profile, open **Get a real quote**, choose a channel, tick
consent and **Prepare answers** (a checklist from your profile plus the official link), fill the
official form yourself, then import the result. A quote ranks only when the total includes all
taxes and fees, conditions were checked, and its coverage matches your selected coverage;
otherwise it is stored and listed under exceptions.

## ACO tab

Run the independent service, then open **Plugins / 插件** in ACO built from this branch.
Click **Install Insurance / 安装保险助手**, then **Enable / 激活**. The Insurance tab embeds
the independent app. Use 127.0.0.1 consistently for both apps to keep the local session
cookie same-site. For another service port, install an edited `plugins/ontario-insurance.json`.
Installation registers a manifest; it does not install packages or run commands.
Disabling/uninstalling removes the host tab; it does not stop or erase the independent app.

## Actual case and quote interchange

```sh
insurance-agent template > case.json
# Replace synthetic facts and choose explicit coverage before creating a live case.
insurance-agent create case.json
insurance-agent plan CASE_ID
insurance-agent schema quote > quote.schema.json
insurance-agent import-quote CASE_ID collected-quote.json
insurance-agent compare CASE_ID
insurance-agent delete CASE_ID
```

`schema case` emits the case JSON Schema. The profile supports multiple drivers/vehicles
and flexible home/applicant facts. This version validates the envelope and Ontario postal
code, not every provider's required question. Its plan identifies missing sections, not
complete underwriting readiness. A browser agent must collect additional missing facts.
Cases are immutable snapshots: changed facts require a new case and new consent.
The UI can resume a saved case by ID; quote import is idempotent by ID within a case.

Each quote includes:

- `id`, distributor `provider`, actual `insurer`, `profile_revision`, `kind` (`auto`, `home`, `bundle`).
- `status`, `effective_date`, `term_months=12`, `currency=CAD`.
- `total_payable`: complete first-year amount including taxes, deposits and financing fees,
  without counting the deposit twice. `all_costs_confirmed` must reflect source evidence.
- `payment_plan`, `standalone`, `conditions`, `conditions_confirmed`.
- Offered `auto`/`home` coverage dictionaries, `observed_at`/`expires_at` with timezones,
  `source_url`, and `evidence` (local source reference or quoted evidence description).

Unknown expiry or incomplete costs must not be invented to satisfy the schema. Keep those
results outside the ranked quote set until verified. This version only ranks 12-month terms
and exact coverage matches; stronger or weaker coverage is reported as different, with
field-level differences. Annual-payment and monthly-payment alternatives rank separately.
This is a cost comparison within user-selected coverage, not a licensed brokerage or an
assessment of which coverage the household should buy.

## Browser autofill (approval at every step)

**Autofill in a browser window** (in **Get a real quote**) opens the channel's official quote
form in a visible Chrome window (Playwright; `uv sync --extra browser`). For each page the
panel lists every question found, the proposed value and where it came from (your profile,
an earlier answer, or *needs your answer*), plus the button that would be pressed next.
Nothing is typed, chosen or clicked on the site until you approve that step, and the approval
names the site, the number of fields and the button.

- Consent, terms and credit-check boxes are never proposed; you decide them each time.
- Purchase / payment / bind buttons are refused even with approval.
- Navigation to a host outside the channel's list is blocked until you allow that host.
- CAPTCHA, sign-in or "access denied" pages pause the run; act in the window, then re-read.
- Answers you type for questions not in the profile are remembered per case and proposed on
  other sites; **Forget remembered answers** clears them. Runs, screenshots and page text are
  kept in memory only.
- When a page looks like a quote, **Use this page as quote evidence** captures its text and a
  screenshot and suggests amounts for the import form.

Checked on 2026-12-17 by reading first pages only (no data entered): CAA, Co-operators,
RBC, belairdirect and Sonnet forms are read and prefilled; Allstate and Aviva Direct return
"Access Denied" to a headless browser (a visible Chrome may pass); Desjardins starts with a
consent step. No real quote has been completed end to end yet. `INSURANCE_AGENT_HEADLESS=1`
runs headless; `INSURANCE_AGENT_BROWSER=chromium` uses Playwright's Chromium instead of Chrome.

## Extension points and limits

`ProviderAdapter` exposes `discover(case)` and `quote(provider, case)`; `run_workflow` isolates
provider timeouts and returns events, quotes, failures and the comparison. `FakeAdapter` is
currently the sole executing adapter. The channel catalog (`providers.py`) provides verified
public quote entry links and consent-scoped task exports, not API integrations. A live adapter
must return observed coverage, source evidence and true state; it must pause for missing
facts, authentication, CAPTCHA or consent outside the user's authorization.

Next live milestone: dynamic discovery, persistent browser runs and checkpoints, a real
browser executor, and validated Ontario auto/home flows for at least two independent channels.
The current service never binds, pays, cancels, emails brokers or sends personal data to a
third party. The portable skill can be used in a browser-capable runtime for live shopping,
but that workflow has not been end-to-end validated on Ontario insurers.

## Tests

```sh
uv run --project packages/insurance-agent --extra test pytest packages/insurance-agent/tests -q
uv run pytest tests/test_plugins.py tests/test_settings.py -q
uv run --with playwright python -m playwright install chromium
uv run --with playwright --with-editable packages/insurance-agent pytest tests/test_intake_browser.py tests/test_plugins_browser.py -q
```

Browser tests start their own temporary loopback servers and databases. They exercise the
standalone UI, case persistence, ACO manifest installation, activation, iframe quote comparison,
reload, disabling and uninstalling. They never visit or submit to a real insurance company.
