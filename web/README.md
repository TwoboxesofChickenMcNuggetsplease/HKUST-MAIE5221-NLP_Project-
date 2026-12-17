# Pixel Software Works · Mid Test Workbench

For the **Multitask** UI in `live-generic/`, start
`python scripts/live_generic_server.py` and open
[127.0.0.1:8773](http://127.0.0.1:8773/). It uses a dynamic team, with no
archive or proxy. See the [Multitask guide](../docs/acceptance/live-generic-test.md).
The instructions below cover only the separate fixed-roster course demos.

No build step. Static ES modules, served by `scripts/midtest_ui_server.py` so
the browser only talks to the same-origin proxy. Run both startup commands
from the repository root with a Python 3.11 environment containing the adapter
dependencies (`requirements-adapter.txt` and `httpx`).

## Run locally without a model key

```powershell
# Terminal 1: real Mid Test API with deterministic offline model transport
$env:PYTHONPATH = (Resolve-Path .\src).Path
python -m macp.workspace.midtest serve `
  --provider b-mock --scenario software --state .macp/midtest-ui-offline-software

# Terminal 2: UI proxy, using the same state directory as the backend
python scripts/midtest_ui_server.py `
  --state .macp/midtest-ui-offline-software --upstream http://127.0.0.1:8766 --port 8770
```

Open <http://127.0.0.1:8770/>, create a group, and send a question to its first
role. The reply should be `Offline mock: which acceptance criterion should the
group check?` with an `Offline mock` transport in the receipt. The browser,
proxy, host routing, and persisted group history are real; the model call is
simulated locally.

Each backend instance serves one course roster. `--scenario` accepts `software`
(default), `newsroom`, and `fund`. Use a distinct state directory for each
scenario and pass that same path to the proxy. The group API supplies the
roster; the UI shows the right opening role and enables other roles afterward.

## Run with a live provider

With the [fixed HKGAI credential](../docs/acceptance/midtest-hkgai.md#credential-configuration)
and a copy of `Mid_Test.zip`, take the same two-terminal setup and change the
backend to:

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
$midtestCourse = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Mid_Test.zip'
python -m macp.workspace.midtest serve --provider hkgai --scenario software `
  --course-archive $midtestCourse --state .macp/midtest-ui-hkgai-software
```

Change the proxy's `--state` to `.macp/midtest-ui-hkgai-software` as well. In
fixed mode the settings drawer is disabled; questions still go to HKGAI.
For owner-configurable HKGAI or DeepSeek, use `--provider openai-compatible`
with the same archive and a fresh matching state path, then save the model
settings in the browser. Saving does not call or verify the model.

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

From the repository root, run the proxy tests and the isolated Chromium check
(requires Node.js, Playwright, and a Chrome/Chromium executable):

```powershell
python -m pytest -o pythonpath=src tests/macp/unit/test_midtest_ui_server.py -q
node scripts/check_midtest_ui_browser.cjs software
node scripts/check_midtest_ui_browser.cjs newsroom
node scripts/check_midtest_ui_browser.cjs fund
```

Set `MIDTEST_PYTHON`, `MIDTEST_PLAYWRIGHT_MODULE`, or `MIDTEST_CHROME_PATH` if
the check does not find the intended interpreter, module, or browser. The
browser check starts both servers on temporary ports. It verifies the actual
HTTP response matches the page, per-role questions, follow-up, artifact reads,
history reload and receipt filtering, without using a model credential.

The proxy tests cover static files and security headers, owner-token injection,
CSRF forwarding, same-origin enforcement, upstream error relay, missing tokens,
offline upstream and path traversal.
