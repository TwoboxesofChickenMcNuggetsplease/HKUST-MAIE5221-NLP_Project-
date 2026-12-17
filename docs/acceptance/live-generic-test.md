# Live Generic Test workbench

Use this independent workbench when a new classroom question does not fit a
course roster. It does not start, stop, proxy to, or reconfigure the Software,
Newsroom, or Fund workbenches at ports 8770–8772. No course archive or existing
Mid Test state is needed.

## Start and operate

From the front-end checkout root, run the server with Python 3.11 and the
adapter environment (`httpx` and Pydantic 2). On the classroom Windows checkout,
this is the existing interpreter used for verification:

```powershell
& .\.macp\pr24-venv\Scripts\python.exe .\scripts\live_generic_server.py
```

On a different checkout, use `python scripts/live_generic_server.py` inside a
Python 3.11 environment with those dependencies. Starting the server and opening
the page make no provider request. The process listens only on
[127.0.0.1:8773](http://127.0.0.1:8773/).

1. Configure the existing `HKGAI_API_KEY` process environment variable or the
   `MACP/MidTest/HKGAI` generic entry in Windows Credential Manager. Do not paste
   credentials in the workbench. The server uses the fixed course model and TLS
   endpoint, with no fallback, redirects, or retry.
2. Paste the original question (UTF-8, up to 16 KiB) and click **Run test** once.
   There is one active run at a time. Follow **Handoff inputs** and expand the
   plain-text stage replies to show how the roles used the earlier replies.
3. When **Run complete** appears, use **Download final candidate**. The file is
   the Integrator's output; it is not a verified answer. The MVP delivers one
   text file (`.md`, `.txt`, `.html`, `.json`, `.csv`, `.tsv`, or `.svg`). HTML is
   a download only, not an in-page preview. No generated content is executed.
4. If the run is blocked or the status is unconfirmed, check the displayed
   receipt or use **Check status**. Never submit the same work again just
   because a request timed out. Refreshing the tab checks the original run ID
   and makes no new model call. Stop this server with `Ctrl+C` when finished.

## Run evidence

Each run writes to `.macp/live-generic/<run-id>/`. `question.txt` preserves the
UTF-8 question received by the server without trimming or rewriting. `run.json`
contains the last published snapshot. `events.jsonl` records role assignments,
the role and ID of each preceding reply, sanitized HKGAI receipts, issues, and
any final filename and hash. Stage replies are retained as `*-reply.txt`. Only
a successful Integrator export is downloadable under `artifact/`. A blocked or
failed run retains its completed replies but has no final download. An incomplete
run seen after a restart is marked blocked and does not replay.

Later stages receive the original question and all earlier replies from the
same run as separate labeled context. They do not use tools or prior groups.
If the exact question plus replies will not fit the transport's wire limit, the
stage fails without dropping any of the context.

## Verification boundary

The offline scenario is a tactile wayfinding guide for a community library.
The scripted HTTP transport checks the actual four request bodies, including
the original question and ordered predecessor role, reply ID, and text. It is
not model-generated output or proof of live HKGAI connectivity.

```powershell
$livePython = (Resolve-Path .\.macp\pr24-venv\Scripts\python.exe).Path
$env:PYTHONPATH = (Resolve-Path .\src).Path
& $livePython -m pytest -q tests/macp/unit/test_live_generic.py
$env:MIDTEST_PYTHON = $livePython
node scripts/check_live_generic_browser.cjs
```

The browser check requires Chromium and Playwright. It starts a test-only
fixture on an ephemeral loopback port, checks the handoffs and attachment, and
shuts the fixture down. None of these checks submit a live HKGAI question.
