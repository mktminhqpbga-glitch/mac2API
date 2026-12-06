# AGPL-3.0 integration notice: ChatGPT Web HTTP

The mac2API application embeds source code from:

- **ChatGPT2API**, https://github.com/yukkcat/chatgpt2api
- Copyright (C) 2026 yukkcat and contributors
- Upstream revision: `caa25f4708c9d672e940d8b400a254fd0b01f0a3`
- Version at pinned revision: `3.2.10`
- License: **GNU Affero General Public License version 3 only** (`AGPL-3.0-only`)

The full set of **427 Git-tracked upstream source and asset files** at the
pinned revision is included at `third_party/chatgpt2api/`; the file list is
at `third_party/chatgpt2api/UPSTREAM_FILES.txt`. The source includes the
original Vue frontend, upstream API, services, tests if tracked, build
configuration and deployment scripts. The upstream frontend/server are not
mounted or started inside mac2API; the Python transport is invoked directly.
The upstream full license is at `third_party/chatgpt2api/LICENSE` and also
`LICENSE.AGPL-3.0` at this repo's root. Its original `NOTICE` (including
attribution to MIT-licensed code from basketikun/chatgpt2api) is retained at
`third_party/chatgpt2api/NOTICE`.

**Integration modifications:** the files
`chatgpt_web_embedded.py`, `chatgpt_native_auth.py`, `chatgpt_native_backend.py`,
`app.py`, `chat_providers.py`, `admin.html`, the tests and docs connect the
AGPL Web backend to mac2API's account/HTTP interface in the same process,
without the original ChatGPT2API standalone FastAPI server. The vendored
`services/config.py`, `services/application_database.py`, and
`services/oauth_login_service.py` were modified for private runtime data,
local mac2API authentication and TLS verification.

The originally MIT-licensed mac2API code retains the original copyright
notice and license terms in `LICENSE`; the **combined AGPL-covered executable
and integration** must satisfy AGPL-3.0-only on distribution or network use,
including providing the complete corresponding source of the combined work.
Mere addition of this notice without source availability is not sufficient.

The user must review distribution obligations before publishing/deploying
this combined work. No publishing, pushing or external distribution has been
performed by this integration.
