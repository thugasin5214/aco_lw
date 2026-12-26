# US Visa Agent · 美签助手

An independent local package (no aco needed) for applying for a US nonimmigrant visa from Canada:

- **Profile**: the answers the DS-160 asks for, grouped like the DS-160, with the still-missing
  required fields. You submit the DS-160 yourself at ceac.state.gov; this only prepares it.
- **Documents**: the interview checklist for your category (B, F, J, H, L, O).
- **Appointments**: checks AIS (`ais.usvisa-info.com/en-ca`) for an earlier interview date at
  Toronto (default) or another Canadian post, in the background, and reschedules when you
  confirm (or by itself, if you switch auto-booking on for a date window).

## Run

```sh
uv run --project packages/us-visa-agent us-visa-agent serve --port 8792
```

Open <http://127.0.0.1:8792/>. In aco, enabling the 美签助手 / US Visa tab starts it for you.
Terminal: `us-visa-agent login` (asks for the AIS login), `us-visa-agent check`, `us-visa-agent status`.

## Privacy and safety

- Everything stays in `~/.local/share/us-visa-agent/` (directory 0700, files 0600):
  `profile.json`, `credentials.json` (AIS login), `session.json` (AIS cookies), `state.json`,
  `notices.jsonl`, `checks.jsonl`, `agent_token`. Use `--data-dir` to put it elsewhere.
- The only outbound connection is to `ais.usvisa-info.com` over HTTPS. The HTTP client refuses
  any other host, redirects included.
- The page's API needs the session cookie it sets plus an `X-Visa-Client` header, and refuses
  other origins and host names. A cross-site page cannot call it.
- aco's local agent uses `Authorization: Bearer <agent_token>` with a smaller API. It can read
  and fill the profile, check, watch and book (aco asks you before every booking). It cannot
  see or change the AIS login, and it cannot switch auto-booking on.
- AIS locks accounts that poll too often or fail logins. Checks run at most every 3 minutes
  (default 10 ± 20 %), back off on errors up to an hour, and stop on a login failure.
- Rescheduling cancels the current appointment. AIS also limits how many times you can
  reschedule.

## Notes

Facility ids (Calgary 89, Halifax 90, Montreal 91, Ottawa 92, Quebec 93, Toronto 94,
Vancouver 95) and the AIS request formats follow community-documented clients. Tested against a
fake AIS. Against the real site, only the sign-in page has been read so far.

## Tests

```sh
uv run --project packages/us-visa-agent --extra test pytest packages/us-visa-agent
```
