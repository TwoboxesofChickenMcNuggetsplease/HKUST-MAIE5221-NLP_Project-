# Pixel Software Works · Mid Test Workbench

No build step. Static ES modules, served by `scripts/midtest_ui_server.py` so
the browser only talks to the same-origin proxy. Run both startup commands
from the `web` directory.

```powershell
# Terminal 1: Mid Test backend (state path must match the proxy)
$env:PYTHONPATH = (Resolve-Path ..\src).Path
python -m macp.workspace.midtest serve `
  --provider openai-compatible `
  --course-archive "$([Environment]::GetFolderPath('Desktop'))\Mid_Test.zip" `
  --state "$env:LOCALAPPDATA\MACP\midtest-openai-compatible"

# Terminal 2: UI proxy
python ..\scripts\midtest_ui_server.py `
  --state "$env:LOCALAPPDATA\MACP\midtest-openai-compatible" `
  --upstream http://127.0.0.1:8766 `
  --port 8770
```

Open `http://127.0.0.1:8770/`.

For the fixed HKGAI preset, use `--provider hkgai --state .macp/midtest` for the
backend and the same `--state .macp/midtest` for the proxy. The settings drawer
will show `Settings disabled`; conversation still works.

## Files

| Path | Purpose |
| --- | --- |
| `index.html` | Workbench shell, drawers, forms and accessible landmarks. |
| `css/app.css` | Cream/ink/blue/amber pixel-workbench design, responsive drawers. |
| `js/api.js` | Same-origin API adapter and normalizers for host messages, receipts and artifacts. |
| `js/state.js` | In-memory UI state, roles, status vocabulary, idempotency-key generation. |
| `js/render.js` | Role list, groups, timeline, notices, artifacts and receipts. |
| `js/settings.js` | Provider settings drawer, save flow, fixed-mode behavior. |
| `js/main.js` | Boot, group navigation, sending/answer flow, unknown-outcome handling. |
| `js/avatars.js` | Four 16×16 pixel avatars with a shared palette and ink outline. |
| `assets/fonts/` | Press Start 2P (OFL) for the brand/short labels only. |

## Deliberate UI rules

- Chat and forms use the system sans-serif stack. The pixel font is only for
  the brand and short Latin labels.
- No streaming/typewriter effect. Sending shows `Waiting for model reply…` with elapsed
  time; the reply appears only when the complete non-streaming response lands.
- One `idempotency_key` belongs to one pending turn. A determinate failure
  restores the text; an unknown outcome keeps the same key and never auto-sends.
- Provider settings are owner-only. The proxy reads the owner token from
  `member-tokens.json`; the browser never receives it. The API key is never
  stored in browser storage, URLs or logs.
- The host has no group-list endpoint. The local index stores `group_id` and
  `name` only; messages, artifacts and receipts always come from the backend.
  Search and sort apply to this local index, not a server-wide directory.
- Composer drafts live in `sessionStorage`, keyed by `group_id`. They are
  cleared on send and are never sent anywhere until the user selects **Send**.
- Fenced code blocks and inline code are escaped before display. Raw HTML from
  a model or artifact is never interpreted.
- Receipts can be filtered by role/result and exported as JSON/CSV; the export
  contains normalized receipt fields only.
- Artifact text can be copied or downloaded after the real text route returns
  it. No placeholder content is used.
- `?group_id=…`, `?tab=receipts` and `?settings=1` are navigation/deep-link
  hints. They contain no credentials.

## Verification

From the repository root:

```cmd
python -m pytest -o pythonpath=src tests\macp\unit\test_midtest_ui_server.py -q
```

The proxy tests cover static files and security headers, owner-token injection,
CSRF forwarding, same-origin enforcement, upstream error relay, missing tokens,
offline upstream and path traversal.
