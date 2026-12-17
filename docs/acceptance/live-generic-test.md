# Multitask: document-driven workbench

Use this workbench to run a new task with a team proposed by the model or
defined in a skill document. The three fixed-roster course demos on ports
8770-8772 remain separate. This server needs neither their state nor a course
archive.

## Start

From the repository root, use Python 3.11 with the adapter dependencies,
including Pydantic 2, PyYAML and HTTPX:

```powershell
python -m pip install -r requirements-adapter.txt httpx
python scripts/live_generic_server.py
```

On the classroom Windows checkout with the existing adapter environment:

```powershell
& .\.macp\pr24-venv\Scripts\python.exe .\scripts\live_generic_server.py
```

Open [127.0.0.1:8773](http://127.0.0.1:8773/). Stop with Ctrl+C.

1. Check **Model settings**. The default is **HKGAI (HKChat)** at
   `https://test-new-api.hkchat.app/v1` with model `t2_hkgai-v3_fp8_1m_e7`.
   Enter the key in the password field or set the server process variable
   `HKCHAT_API_KEY` before starting. The old `HKGAI_API_KEY` and Windows
   Mid Test credential are not forwarded to this gateway. Legacy HKGAI and
   DeepSeek are explicit alternatives requiring their own configuration.
   Check the destination before entering a key. Saving updates server memory
   only, does not verify the key and does not call the model.
2. Enter the task, desired result, source material and any constraints (up to
   16 KiB UTF-8). Optionally paste or load a skill document (up to 24 KiB).
   [Examples](../../configs/macp/multitask/) populate editable fields without
   submitting. None selects a special runner.
3. Choose **Run task** to plan and execute, or check **Review plan before
   running** and choose **Create plan**. Planning itself sends the task and
   role information to the selected provider and may incur charges. Review
   the goal, criteria, roles and dependencies. Choose **Confirm & run** to use
   exactly the admitted plan, or **Edit & replan** to change the inputs and
   make a new planning request. Free-form role descriptions always pause for
   review after planning.
4. Watch **Execution plan** and **Collaboration** for assignments, receipts,
   handoffs and revisions. The final answer is plain text on screen. Copy it
   or download the same content as one file. Supported extensions are `.md`,
   `.txt`, `.html`, `.json`, `.csv`, `.tsv` and `.svg`. Treat it as an
   unverified candidate. The workbench never executes generated content.

## Role documents

Leave the document blank to let the planner design a team. For a fixed team,
choose YAML or JSON and provide a version 1 object. For example, ask for a
wayfinding guide and load this YAML:

```yaml
version: 1
roles:
  - id: access
    name: Accessibility specialist
    responsibility: Specify tactile cues and flag missing information.
    capabilities: [Braille, Raised lettering]
  - id: routes
    name: Route designer
    responsibility: Turn the supplied floor plan into clear directions.
```

Use 1-8 roles. Each requires `id`, `name` and `responsibility`; `capabilities`
is an optional list of strings. IDs start with an ASCII letter and contain
up to 64 ASCII letters, digits, underscores or hyphens. They must be unique
ignoring case. The role ID `orchestrator` is reserved. The planner cannot
rename, add, remove or reassign a role's definition. It determines the steps
and must assign work to every declared role.

Markdown can contain a single fenced `json` or `yaml` object in that schema,
or a sequence of `## Name (id)` headings each followed by a fenced `text`
responsibility. Do not mix extra prose with structured blocks. For free-form
Markdown, omit the structured blocks and describe the team in ordinary
language. The model extracts roles for review. A malformed structured
document is rejected locally, not silently converted into a new team.

## Execution and recovery

- One active run per server. The host validates 1-12 steps, unique IDs,
  references and acyclic dependencies before starting workers. It creates
  one run-local agent per role and injects its definition into that agent's
  system prompt. The same agent can own multiple steps. Independent steps
  run concurrently, at most three at once. Each receives the original task,
  the shared brief and the complete outputs of its direct dependencies.
- An initial step may send up to two directed questions, feedback items or
  revision requests to other agents' steps (400 characters each). After the
  initial pass, the host groups requests by target step. Each target gets
  one revision with its prior work, inputs and the senders' products. No
  recursive discussion is scheduled. The orchestrator synthesizes the
  latest version of each step and the peer requests. At most 26 provider
  calls are possible per run, including planning and synthesis.
- Agents are text-only. They cannot browse, access local files, run code
  or change the host's provider settings. No context is silently trimmed.
  Workers get a size target based on the task and team plan. If the entire
  serialized request exceeds 64 KiB, the stage stops before sending. Shorten
  the inputs or request more concise intermediate outputs in a new task.
- Each run keeps its own provider settings, including while awaiting review.
  Up to eight paused plans are held in memory. The oldest expires at
  capacity. Restarting the server invalidates paused and interrupted runs.
  Refresh or use **Check status** to read the same run, not to repeat a
  request. The server does not retry a failed or uncertain provider call.
  In-flight work can finish; no new steps start once failure is observed.
- The server stores the original task, skill, plan, messages, sanitized
  receipts and outputs locally in `.macp/live-generic/<run-id>/`. Keep these
  private. `question.txt`, `run.json`, `events.jsonl` and `reply_<id>.txt`
  provide the local record. A successful synthesis must emit one
  `@@FILE answer.md` header, the full answer and an `@@END` line (the simple
  filename may vary). Only that file under `artifact/` is downloadable,
  after a SHA-256 check. Failed runs have no final download.

## Loopback API

Open the UI at its exact loopback address. POST requests require its matching
`Origin` header and `application/json`. No other host is accepted.

- `GET /api/examples` returns the editable examples loaded at startup.
- `GET /api/provider-config` returns public settings and a revision, never a
  key. POST to the same path with `X-MACP-CSRF: workspace-v1`, `base_url`,
  `model`, `api_key` and optional `max_output_tokens` to replace the settings.
- `POST /api/runs` takes `run_id` (32 lowercase hex characters), `question`,
  optional `skill` (`format`: `json`, `yaml` or `markdown`; `content`: text),
  optional boolean `preview`, and optional `provider_revision`. The UI always
  sends the revision; a stale selection fails before dispatch. Repeating an
  ID with identical task inputs reads the existing run; changed inputs
  conflict. A new run returns HTTP 202.
- `GET /api/runs/<id>` returns the snapshot. POST `{}` to
  `/api/runs/<id>/confirm` for an `awaiting_confirmation` plan. Repeating a
  confirmation does not restart work. `GET /api/runs/<id>/download` returns
  the successful attachment only.

## Offline verification

With pytest, Node.js, Playwright and Chromium available:

```powershell
python -m pytest -o pythonpath=src -q tests/macp/unit/test_live_generic.py tests/macp/unit/test_live_generic_provider.py tests/macp/unit/test_live_plan.py
$env:MIDTEST_PYTHON = (Get-Command python).Source
node scripts/check_live_generic_browser.cjs
```

The browser script starts its own loopback fixture on an ephemeral port.
It exercises model settings, plan review, concurrent work, feedback,
refresh and inert downloads with scripted responses. The checks do not
send a real model request, verify credentials or measure answer quality.
