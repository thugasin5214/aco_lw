# ACO tab plugins (schema v1)

Plugins are standalone applications registered with a declarative manifest. Their runtime,
data and dependencies stay outside the ACO process. This is an external-UI extension API;
it does not yet isolate or migrate the existing video/general agent runtime into plugins.

`plugins/ontario-insurance.json` is an example. Required fields: `schema_version=1`, stable
lowercase `id`, `version`, `name.en`, `ui_url`. `name.zh` and bilingual `description` are
optional. The only supported `permissions` value is `["external_ui"]`.
Use HTTPS or loopback HTTP; credentials, query strings, fragments and same-origin ACO UIs
are rejected. The host does not fetch manifests from URLs, proxy requests, install dependencies,
execute manifest scripts, share profile data or spawn the service. Iframes receive only `lang`.

The Plugins tab installs pasted manifests or the built-in Insurance catalog entry. Installed
plugins start disabled. Activate to register a tab; deactivate to remove its frame and prevent
new navigation from this host. Uninstall deletes registration only. Independent service data,
running jobs and direct access are unaffected. SQLite registration survives host restarts.
To replace a manifest, uninstall and install the new version explicitly.

API:

- `GET /api/plugins`: catalog and installed manifests with enabled state.
- `POST /api/plugins`: validated manifest; duplicate IDs return 409.
- `PUT /api/plugins/{id}/enabled?enabled=true|false`: activate/deactivate.
- `DELETE /api/plugins/{id}`: remove registration, preserve external data.

Mutations require `X-Aco-Plugin-Client: local-ui` and a same-origin Origin when present.
This is browser CSRF protection, not remote-user authentication: like the existing console,
run ACO on a trusted local interface. Frames cannot navigate the top window or access host
DOM across origins. Installation must be limited to trusted apps. Each external service
is responsible for its own authentication, permissions and private data handling.

Insurance startup and feature status: [independent package README](../packages/insurance-agent/README.md).
