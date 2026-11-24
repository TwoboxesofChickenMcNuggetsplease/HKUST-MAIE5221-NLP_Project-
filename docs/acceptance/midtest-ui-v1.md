# Mid Test workbench v1 — implementation note

The workbench uses the Mid Test course host from `midtest-hkgai` (`a55f911`),
including the software, newsroom, and fund rosters. See the
[workbench startup guide](../../web/README.md) for the two-terminal setup.

This is the front-end workbench for authenticated Mid Test course groups:
desktop workbench, model-settings drawer and mobile conversation. It is served
by a same-origin local proxy so the browser never holds the workspace owner
token, never calls HKGAI directly, and never persists the provider API key.

## What is wired to the real backend

| UI action | Backend route | Notes |
| --- | --- | --- |
| Read current provider settings | `GET /v1/midtest/provider-config` | Owner-only. No key is returned. |
| Save provider settings | `POST /v1/midtest/provider-config` | Owner-only. Local validation only; no provider request, no key verification. |
| Create group | `POST /v1/midtest/groups` | Sends `name`, empty `members`, and a UI-generated `idempotency_key`. No model call. |
| Open group | `GET /v1/midtest/group?group_id=…` | Group metadata and role IDs. |
| Load history | `GET /v1/midtest/history?group_id=…&after=…&limit=32` | Paged; the UI reads up to 320 messages. |
| Load receipts | `GET /v1/midtest/receipts?group_id=…&after=…&limit=32` | Paged; receipts are attached to their role replies. |
| Read artifact text | `GET /v1/midtest/artifact?group_id=…&artifact_id=…` | Loaded on demand; no artifact content is invented. |
| First or new question | `POST /v1/midtest/questions` | Body `group_id`, `role`, `text`, `idempotency_key`. The first question targets the first role in the group roster. |
| Follow-up to a role reply | `POST /v1/midtest/answers` | Body `group_id`, `reply_to`, `text`, `idempotency_key`. `reply_to` must identify a `role_reply`. |

The proxy is `scripts/midtest_ui_server.py`. It binds loopback, serves `web/`,
adds `Authorization: Bearer <owner token>` and `X-MACP-CSRF: workspace-v1`,
enforces the browser `Host`/`Origin`, and relays only JSON. It reads
`member-tokens.json` from the backend state directory (or an explicit
`--token-file`) and selects `owner` by default. It never reads the provider API
key; the key only appears in the settings POST body it forwards.

## Course scenarios

Start the backend with `--scenario software`, `--scenario newsroom`, or
`--scenario fund`. The proxy uses the same state directory as that backend.
The group and create-group responses include an ordered `data.roles` mapping.
The first role receives the opening question; later questions and receipt
filters use only roles in that group. The existing software default is
unchanged. See [how to start the workbench](../../web/README.md#run-locally-without-a-model-key).

The proxy can start before the backend or before `member-tokens.json` exists.
In that case the UI shows `Local proxy is missing the owner token` and `/v1` requests return
`owner_token_unavailable`; start the backend with the same `--state`, then use
`Refresh` or restart the proxy.

## Group identity

The host has no group-list endpoint. The UI therefore keeps a small local index
of `group_id` and `name` in `localStorage` and always reads the actual group,
history, artifacts and receipts from the backend. Nothing else is stored:
no messages, no artifacts, no token, no API key.

Use the `Open an existing group` field to open a `group_id` directly. `?group_id=…` in the
URL opens the same group after boot; the URL contains only the group ID.
`?tab=receipts` selects the receipt tab, and `?settings=1` opens the settings
drawer for visual QA. These are navigation hints, not credentials.

## Status vocabulary

| UI status | When it is shown |
| --- | --- |
| `Not configured` | Configurable provider is available and `configured` is false. |
| `Saved, not verified` | A settings POST succeeded. Saving does not check the key and does not call the provider. |
| `Call succeeded` | A receipt has `outcome: publishable_text`. |
| `Not sent` | `preflight_not_sent` / `connect_not_sent`, or the request was rejected before dispatch (`provider_not_configured`, the first question targets the wrong role, malformed input, auth/scope failure). |
| `Send outcome unknown` | `send_unknown`, transport timeout, 5xx/502, or a turn the backend has marked unresolved. The UI does not auto-resend. |
| `Call failed` | A receipt has `outcome: http_response` with an error (for example empty, filtered or truncated reply). The request was sent; this is not the same as “not sent”. |
| `Fixed mode` / `Settings disabled` | The backend returned `409 provider_configuration_disabled`. Provider settings are not available in this mode; conversation may still work. |

Missing receipt usage is rendered as `Unknown`, never `0`. Receipts show the actual
model, provider, HTTP status, `request_sent`, request attempts,
`finish_reason`, output limit, elapsed time, observation and error type.

## Idempotency and unknown outcomes

One send creates one `idempotency_key`; the pending record keeps the same key
and payload. The send button is disabled while the request is in flight. A
determinate failure clears the pending record and restores the text. An unknown
outcome keeps the key and payload and offers `Retry with the same key` plus
`Stop tracking`. If the backend returns `adapter_outcome_unknown_no_replay` or
`group_turn_unresolved`, the turn is blocked server-side; the UI removes the
retry action and tells the user to inspect the receipt. It never generates a
new key to disguise a resend.

## Pure front-end additions (no backend change)

These use only the existing routes and local browser state:

- **Group index search and sort** — filter the locally remembered groups by
  name or `group_id`, sort by most recently opened or by name. This is not a
  server-wide group search; it only covers IDs the browser already knows.
- **Per-group draft recovery** — the composer text is stored in
  `sessionStorage`, keyed by `group_id`, and restored when the same group is
  reopened in the same tab. No message content, token or API key is persisted.
- **Safe code rendering** — fenced code blocks and inline code in messages are
  escaped and displayed with a copy button. Raw HTML from a model is never
  interpreted.
- **Artifact copy/download** — after the real artifact text is loaded, it can
  be copied or downloaded as a text file. The UI does not invent file bytes.
- **Receipt filtering/export** — filter the current group's receipts by role or
  result, then export the filtered set as JSON or CSV. Exported rows contain
  only the normalized receipt fields, never the provider key.
- **Group link copy** — copies a `?group_id=…` deep link; no credentials.

No route or payload changes are required for these additions.

## Deliberately not claimed

- No streaming or typewriter effect. The backend is non-streaming; the UI shows
  a static `Waiting for model reply…` state with elapsed time.
- No mock conversation is shipped. Offline `fake`/`b-mock` backends may be used
  for local verification, but the UI labels their receipts as actual mock
  receipts and does not present them as live provider results.
- No group list, search, member management, deletion or artifact download
  beyond the real text-read route.
- No settings write when the backend reports `provider_configuration_disabled`.

## Verification

```powershell
python -m pytest -o pythonpath=src tests/macp/unit/test_midtest_ui_server.py -q
node scripts/check_midtest_ui_browser.cjs software
node scripts/check_midtest_ui_browser.cjs newsroom
node scripts/check_midtest_ui_browser.cjs fund
```

The proxy tests cover static serving, security headers, owner-token injection,
CSRF forwarding, cross-origin rejection, error-envelope relay, path traversal,
missing token, upstream outage and non-JSON upstream responses.

The automated browser check exercises the real local proxy and API using
`b-mock` for the model transport. It compares replies in the page with the
actual JSON response for each roster, and reloads history and receipts from the
backend. It does not claim live HKGAI results.

The original UI's manual verification used a `b-mock` backend for messages/receipts and an
`openai-compatible` backend for settings:

- create group, ask Lead, answer the Lead reply, ask Dev;
- history, artifacts and receipts loaded from the real routes;
- settings save returned `configured: true` with the key absent from the read
  response; an unapproved origin returned `403 provider_origin_denied`;
- desktop 1440 px, mobile 390 px via CDP device emulation
  (`scrollWidth === innerWidth === 390`), settings drawer, receipt tab and
  artifact text read.
