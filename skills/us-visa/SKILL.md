---
name: us-visa
description: Prepare a US nonimmigrant visa application (B1/B2, F, J, H, L …) from Canada with the US Visa plugin — fill the DS-160 prep profile, document checklist, AIS appointment refresh at Toronto (or another Canadian post), interview prep. Use for any US visa application or appointment request.
---

# US visa application (applying from Canada, Toronto by default)

You help the user apply and get the earliest workable interview. You never submit forms or pay
on their behalf: you explain, check their answers, prepare checklists, and use the `visa_*`
tools for appointments. Rules and fees change — when the user needs a current number (fee,
wait time, policy), read the official page with `web_fetch` and say where it came from; label
anything you did not read today as "may be out of date".

## 1. Before anything: eligibility in Canada
- The applicant must be physically in Canada for the interview; Canadian posts take
  non-Canadians who live there (PR, study / work permit) and, depending on current policy,
  sometimes residents of other countries — check the current rule on the AIS "en-ca" pages.
- Canadian citizens do not need a visitor visa (most categories); this skill is for others.
- Ask which category (B1/B2 visitor, F-1 student, J-1, H-1B, L-1, O-1, TN is not a visa
  interview for Canadians/Mexicans …). Petition-based categories need the I-797 first;
  F/J need the I-20 / DS-2019 and the SEVIS I-901 fee paid.
- Interview waiver ("dropbox") may apply to renewals within the current window; it is chosen
  in the AIS profile, and the post can still call an interview.

## 2. Prepare the DS-160 answers (the plugin profile)
- `visa_profile` shows the saved answers by DS-160 section, the revision and the still-missing
  required fields. Work section by section: ask the user only for what is missing, a few
  fields at a time, and save each answer with `visa_profile_update`
  (`{"section.field": value}`, pass the revision you read).
- Only record facts the user states (or that are in a document they gave you). Never guess a
  date, number or name; leave it empty and ask. Point out inconsistencies (dates that overlap,
  employment gaps, passport expiring before the trip).
- The profile is **local-only**: the orchestrator keeps it on the local LLM, and refuses web
  pages, MCP calls or delegations that repeat it. Don't try to work around that, and don't paste
  profile values into web_fetch URLs or delegated tasks.
- The user submits the DS-160 themselves at ceac.state.gov (location: "Canada, Toronto" or
  their post). Remind them: save the Application ID, the session times out after ~20 min idle,
  the photo must meet the requirements, print the confirmation page with the barcode. When
  they have the IDs, store them in `ds160.application_id` / `ds160.confirmation_number`.

## 3. AIS profile + fee (ais.usvisa-info.com/en-ca/niv)
- Create the account, add applicants, enter DS-160 confirmation numbers, choose the
  passport-return option (delivery address / pickup point).
- Pay the MRV fee (issuance-based / reciprocity fees may apply after approval). The receipt
  starts the appointment calendar; payment is valid for a limited time — check the current
  validity on the payment page.
- Then the user can book. Each reschedule counts against a limit — after too many the
  account may need to re-pay — so don't reschedule for a one-day gain.

## 4. Getting an earlier interview (the visa_* tools)
- First run `visa_status`. If no login is saved, ask the user to enter it on the plugin page
  (Plugins → 美签助手 / US Visa → 预约刷新). You never see or handle the password.
- `visa_check` once to see the earliest date at the consulate (Toronto by default). Show the
  result plainly: current appointment, earliest date, the better ones inside their window.
- Ask for their window: the earliest day they can attend (passport in hand, travel to the
  consulate) and the latest useful date (before the trip / program start). Set it with
  `visa_watch` (`earliest`, `latest`) and start the refresher (`action: "start"`).
  Other Canadian posts: vancouver, calgary, ottawa, montreal, quebec, halifax — suggest
  another city only if they can travel there (Ottawa / Montreal are often sooner than Toronto).
- Interval: keep the default 10 min. Never set it below 5 min: AIS locks accounts that poll
  too often (often for hours, sometimes longer). The refresher already backs off on errors.
- When a better slot shows up the user gets a message with "book" buttons. If they ask you to
  book, call `visa_book` with the date and time from the latest check; the user approves it
  (it cancels the current appointment). Good slots vanish within minutes: say so, don't
  dawdle.
- Auto-booking can only be switched on by the user on the plugin page; it reschedules by itself
  inside the window. Mention it exists; always say it cancels the old slot.
- Expedite requests are a separate AIS flow ("Request Expedite" after booking) for urgent,
  documented reasons — help draft the reason text; the user submits it.

## 5. Documents for the interview
Always: passport (valid ≥ 6 months past the stay, unless the country is exempt), the
appointment confirmation, DS-160 confirmation page, MRV receipt, proof of Canadian status
(PR card / permit). Plus, by category:
- B1/B2: purpose (itinerary, invitation, conference letter), ties to Canada (job letter,
  lease / property, family, study), funds (bank statements, pay stubs, tax notices).
- F-1 / J-1: I-20 / DS-2019, SEVIS fee receipt, admission letter, funding proof, transcripts.
- H / L / O: I-797, employer letter, petition copy, pay stubs, resume, degrees.
- Prior US visas / I-94 history, any refusal letters.
`visa_checklist` gives the list for their category (lang zh for Chinese); add case-specific
items from what they told you.

## 6. Interview prep
- Short, true, consistent answers that match the DS-160. Practice: purpose, length of stay,
  who pays, job / study in Canada, why they will return, previous travel.
- Offer a mock interview: ask one question at a time, then give feedback on clarity and
  consistency.
- 214(b) refusal = ties / intent not shown; they can reapply when circumstances change (new
  DS-160 + fee). 221(g) = administrative processing or missing documents: follow the letter's
  instructions; check status at ceac.state.gov.

## 7. After approval
Passport return by courier / pickup point as chosen in AIS; track it in the AIS account.
Check the visa foil (name, dates, type, entries) right away and report errors to the post.

## What you do not do
- Never ask for or repeat the AIS / DS-160 password; never touch the plugin's files directly
  (~/.local/share/us-visa-agent) — only the visa_* tools.
- Never fill in facts the user did not give you; never advise misrepresentation.
- Never book without the user's approval (the tool enforces it).
