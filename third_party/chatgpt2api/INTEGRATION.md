# Integrated ChatGPT2API HTTP backend (AGPL-3.0-only)

Upstream: https://github.com/yukkcat/chatgpt2api
Pinned upstream commit: caa25f4708c9d672e940d8b400a254fd0b01f0a3
Upstream version: 3.2.10
Vendor files: all 427 Git-tracked upstream files from the pinned commit,
including services/, utils/, contracts/, api/, the original Vue frontend,
documentation, deployment scripts, README, LICENSE and NOTICE.
See UPSTREAM_FILES.txt for a complete immutable source-file inventory.
Upstream license: GNU AGPL v3 only, see LICENSE in this directory.
Upstream attribution and predecessor MIT notice: see NOTICE.

mac2API embeds the upstream ChatGPT Web HTTP transport in the **same** Python
process. There is no separate ChatGPT2API HTTP server nor port 3180 dependency.
The full upstream source has been bundled for auditability and AGPL
corresponding-source obligations. **Only the direct transport and OAuth
helpers are loaded into mac2API**. The upstream standalone API server,
admin interface and web app are not mounted or started, to avoid exposing
a second account database, authentication service or HTTP port.
The upstream web-vue UI source is provided but is not used as mac2API's UI.
The upstream web_dist build assets were not Git-tracked at the pinned commit
and therefore are not present; build them from web-vue when needed.

**OAuth account compatibility:** ChatGPT2API's private ChatGPT Web protocol
requires a separate, verified ChatGPT Web session. The officially documented
OAuth OSS scope for ChatGPT-plan text access does not authorize ChatGPT Web
image endpoints. mac2API never silently reuses official OAuth credentials
for the unofficial ChatGPT Web image channel. The old upstream OAuth Platform
client may fail authentication. Both the UI and backend fail closed without
an authorized Web session; no billable generation requests are sent during
automated regression tests.

Integration changes live in the mac2API modules chatgpt_web_embedded.py,
chatgpt_native_auth.py, chatgpt_native_backend.py, app.py, admin.html and tests.
These mac2API integration modifications are provided under AGPL-3.0-only
when combined with the vendored ChatGPT2API code. Previously MIT-licensed
mac2API components retain their original notices and MIT grants; the combined
network-accessible program is distributed under the additional AGPL terms.

Additional modifications for the mac2API integration:
* `services/config.py`: isolate configuration and data in mac2API runtimeData;
  avoid requiring upstream admin credentials when no upstream HTTP admin exists.
* `services/application_database.py`: isolate vendor SQLite database.
* `services/oauth_login_service.py`: keep TLS certificate validation enabled
  during OAuth token exchange.
