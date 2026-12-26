# ACO tab plugins (schema v1)

Plugins are standalone applications registered with a declarative manifest. Their runtime,
data and dependencies stay outside the ACO process. This is an external-UI extension API;
it does not yet isolate or migrate the existing video/general agent runtime into plugins.

`plugins/ontario-insurance.json` and `plugins/us-visa.json` are examples. Required fields: `schema_version=1`, stable
lowercase `id`, `version`, `name.en`, `ui_url`. `name.zh` and bilingual `description` are
optional. The only supported `permissions` value is `["external_ui"]`.
Use HTTPS or loopback HTTP; credentials, query strings, fragments and same-origin ACO UIs
are rejected. The host does not fetch manifests from URLs, proxy requests, install dependencies,
execute manifest scripts or share profile data. Iframes receive only `lang`.

Manifests never carry commands. Built-in plugins shipped in this repo may have a service that
ACO runs (`builtin_services` in `src/video_agent/plugins.py`): the Insurance plugin's service
(`uv run --project packages/insurance-agent --extra browser insurance-agent serve --port 8791`)
starts when the tab is enabled or ACO starts with it enabled, and stops when it is disabled,
uninstalled or ACO exits. It applies only while the installed manifest equals the built-in one;
a pasted look-alike manifest gets no service. If the port already answers (you started it
yourself), ACO uses it and never stops it. It also appears in the console's service panel
(start / stop / log, not editable). Its log is `data/services/ontario-insurance.log`.
The US Visa plugin works the same way (`uv run --project packages/us-visa-agent us-visa-agent
serve --port 8792`, log `data/services/us-visa.log`). It is also the only plugin aco's agent can
call: the `visa_*` tools reach its loopback API with the plugin's agent token. That token is read
in-process and never shown to the LLM. See [Data guard](data-guard.md) for how the profile is
kept local.

The Plugins tab installs pasted manifests or the built-in catalog entries (Insurance, US Visa). Installed
plugins start disabled. Activate to register a tab; deactivate to remove its frame and prevent
new navigation from this host. Uninstall deletes registration only. Independent service data,
running jobs and direct access are unaffected. SQLite registration survives host restarts.
To replace a manifest, uninstall and install the new version explicitly.

API:

- `GET /api/plugins`: catalog and installed manifests with enabled state.
- `POST /api/plugins`: validated manifest; duplicate IDs return 409.
- `PUT /api/plugins/{id}/enabled?enabled=true|false`: activate/deactivate.
- `DELETE /api/plugins/{id}`: remove registration, preserve external data.
- `POST /api/plugins/{id}/service`: start an enabled built-in plugin's service again.

Mutations require `X-Aco-Plugin-Client: local-ui` and a same-origin Origin when present.
This is browser CSRF protection, not remote-user authentication: like the existing console,
run ACO on a trusted local interface. Frames cannot navigate the top window or access host
DOM across origins. Installation must be limited to trusted apps. Each external service
is responsible for its own authentication, permissions and private data handling.

Insurance startup and feature status: [independent package README](../packages/insurance-agent/README.md).
