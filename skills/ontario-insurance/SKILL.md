---
name: ontario-insurance
description: Shop Ontario auto and home insurance using a browser-capable agent, collect source-backed quotes, and compare equivalent coverage and bundled versus separate policies with the independent insurance-agent CLI.
---

# Ontario insurance shopping

Use the user's vehicle, driver and property facts to obtain quotes and find the cheapest
combination meeting their selected coverage. This skill needs a browser-capable runtime and
`insurance-agent` on PATH. ACO is optional. Without browser tools, report that live quoting is
unavailable; `web_fetch` alone cannot complete multi-step quote forms.

## Prepare the case

Run `insurance-agent template` to inspect the input structure. This is explicitly synthetic:
replace every sample fact for a live case. Capture unknown facts as missing, never as “no”.
Use the CLI's JSON schemas (`insurance-agent schema case` and `insurance-agent schema quote`)
for exact fields. Save an input JSON locally and run `insurance-agent create INPUT.json`.
Record the returned case ID. Keep personal data and quote evidence out of source control.

Agree the coverage scenario before quoting: liability, deductibles, collision/comprehensive,
accident benefits and endorsements for auto; replacement cost, water/sewer cover, limits,
exclusions and deductibles for home. Distinguish homeowners, condo and tenants coverage.
Verify current Ontario rules using FSRA for the intended effective date; “standard coverage”
is not a stable comparison key. Do not fill missing accident-benefit selections with defaults.

## Discover and request

Search current public sources for Ontario direct insurers and comparison/broker channels.
Check actual jurisdiction/product eligibility and quote entry points on the provider's own
site. Record insurer separately from distributor so repeated aggregator results are visible.
RATESDOTCA and Ratehub are starting points, not an exhaustive market or an API guarantee.
Include group/member discounts only if the user qualifies. Do not assume a site accepts
browser automation; respect access restrictions and record unavailable channels.

Use the user's existing authorization for the selected sites and quote-only data sharing.
If a new recipient or additional consent falls outside it, obtain that specific authorization.
Fill quote forms from the case. Ask only for unknown facts that block progress. Stop for
CAPTCHA, authentication, unexpected credit checks or broker contact submissions; record a
resumable checkpoint and continue other independent providers when possible. Do not repeatedly
submit a form after a timeout without checking whether it already produced a quote.

For each suitable carrier, request auto alone, home alone and a home+auto package where
available. A bundled component price cannot be used in a cross-carrier combination. Collect
actual first-year payable including taxes and payment-plan fees, effective/expiry dates,
conditions, quote identifier, URL and source evidence. Save page/PDF evidence using the
browser's supported mechanism. Never invent an expiry date, premium, discount or coverage;
if unavailable, retain as an incomplete result outside the ranked quote table.

## Compare and report

Import each complete quote using `insurance-agent import-quote CASE_ID QUOTE.json`.
Obtain the case's `profile_revision` using `insurance-agent plan CASE_ID`. Use the offered
coverage in `auto` and `home`, not a copy of the requested coverage unless the source confirms
it. `status=quoted` means the source showed a quote, not that coverage has been purchased.
Set `conditions_confirmed` and `all_costs_confirmed` only with supporting evidence.

Run `insurance-agent compare CASE_ID`. Its strict identical-coverage comparison conservatively
excludes differences; explain those differences and, if useful, request a revised quote for
the selected scenario rather than silently reducing coverage to win on price. Show the lowest
eligible bundle and separate combination, annual/monthly payment alternatives, remaining
conditions, failures and unsearched providers. Describe results as best among collected,
comparable quotes, not a guaranteed whole-market minimum. Quote shopping does not authorize
binding, payment, cancellation or signing.

## Synthetic testing

Run `insurance-agent demo` without personal information or network access. The deterministic
fake adapter exercises discovery, standalone and bundled quote collection, coverage rejection,
a failed provider and comparison. All results are fictional and are kept out of live cases.
This tests workflow logic; it does not prove any real insurer website is automated.
