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
For a separate test instance, run
`python scripts/live_generic_server.py --port 8774` and open
[127.0.0.1:8774](http://127.0.0.1:8774/). The CLI accepts ports 1024-65535
except 8770-8772. A non-default port uses `.macp/live-generic-<port>/`
instead of `.macp/live-generic/`; its history is separate. Changing the
port **does not** switch to an offline provider.

1. Check **Model settings**. The default is **HKGAI (HKChat)** at
   `https://test-new-api.hkchat.app/v1` with model `t2_deepseek-v4-1-flash-1017_fp8_1m`.
   Enter the key in the password field or set the server process variable
   `HKCHAT_API_KEY` before starting. To use DeepSeek directly, select
   **DeepSeek** and enter its model ID and API key.
   Check the destination before entering a key. Saving updates server memory
   only, does not verify the key and does not call the model.
   For DeepSeek, select **Thinking** and **Reasoning effort** here. The
   workbench defaults to thinking enabled at low effort. To use public
   search, also review the plan and grant **DeepSeek web search** to the
   intended roles in step 4. It is a separate, optional API operation.
2. Enter the task, desired result, source material and any constraints (up to
   16 KiB UTF-8). Optionally paste or load a UTF-8 skill document (up to 24 KiB).
   [Examples](../../configs/macp/multitask/) populate editable fields without
   submitting. None selects a special runner. Include essential details now:
   the team does not ask for clarification during execution. Leave **Output
   format** on **Auto** for a model proposal, or select a file type to require
   that format. For an offline web application choose **HTML (.html)**.
3. Set **Execution limits & quality review** as needed. **Run task** normally
   starts planning and execution. To inspect the plan or grant tools, check
   **Review plan & grant tools before running** and choose **Create plan**.
   **Planning already sends the task and role information to the provider
   and can incur charges.** Free-form extraction and hybrid mode always
   require review.
4. Check the goal, criteria, team and dependency graph. Select any per-role
   permissions under **Tool access**. **Confirm & run** starts the admitted
   plan. **Edit & replan** returns to the editor; submitting again makes a
   new planning request. For an open follow-up, **Cancel & edit** closes its
   preview before editing.
5. Follow **Execution plan**, **Agent team** and **Collaboration** for
   assignments, handoffs, revisions, receipts and diagnostics. Select a graph
   node to find its step. Token counts reflect reported usage; cumulative
   durations can exceed wall time when agents work in parallel.
6. Check **Tools & evidence**, **Quality checks** and any limitations before
   using the answer. Copy or download the final file. Previews are plain text;
   downloads are inert attachments in this workbench. Review untrusted files
   before opening them elsewhere. **Partial delivery** is not full success.

## Role documents

| Mode | Input | Planning and consent |
| --- | --- | --- |
| Auto | Task alone | The model proposes a team and steps. A single agent is valid. |
| Document | Task and a structured document | The roster is locked. The planner assigns work to every role. |
| Hybrid | Structured document and **Hybrid mode** | Supplied roles stay unchanged. Review proposed additions before execution. |

Free-form Markdown is a separate extraction path: inspect every proposed
role before confirming. A document cannot grant tools or change the gateway,
host rules or execution limits.

For a structured document, choose JSON or YAML and provide a version 1
object. For example:

```yaml
version: 1
guidance: Share the route before finalizing the signs.
roles:
  - id: access
    name: Accessibility specialist
    responsibility: Specify tactile cues and flag missing information.
    capabilities: [Braille, Raised lettering]
    constraints: [Do not claim compliance without evidence.]
  - id: routes
    name: Route designer
    responsibility: Turn the supplied floor plan into clear directions.
```

Use 1-8 roles. Each requires `id`, `name` and `responsibility`.
`capabilities` and `constraints` are optional lists of strings; `guidance`
is optional shared text. IDs start with an ASCII letter and contain
up to 64 ASCII letters, digits, underscores or hyphens. They must be unique
ignoring case. The role ID `orchestrator` is reserved.

Markdown accepts a single fenced `json`, `yaml` or `yml` object with an
optional title, or role headings with optional introductory guidance and
a two-column roster. For example:

````markdown
# Access team
Flag missing dimensions and distinguish suggestions from verified facts.

| Agent ID | Role |
| --- | --- |
| access | Accessibility specialist |

## Accessibility specialist (access)
```text
Responsibilities: Specify tactile cues.
Capabilities:
- Braille
- Raised lettering
Constraints: Do not claim compliance without evidence.
```
````

Repeat the heading and body for each member. The table, if present, must
match the role IDs and names exactly. Plain descriptions are valid in place
of labeled fields. For unfenced bodies without a table, indent each body by
four spaces or a tab. Keep introductory prose before the roles. Invalid
structured blocks and inconsistent rosters are rejected locally.

## Limits and execution

| Option | Default | Allowed range |
| --- | ---: | ---: |
| `max_roles` | 8 | 1-8 agents |
| `max_steps` | 12 | 1-12 planned assignments, including additions |
| `max_rounds` | 2 | 0-3 feedback rounds |
| `max_calls` | 72 | 1-128 reserved model calls per run |
| `quality_review` | false | Boolean |
| `output_extension` | Auto (omit) | `md`, `txt`, `html`, `json`, `csv`, `tsv` or `svg` |
| `max_output_tokens` | 32,768 | 1-65,536 per model response |
| `max_request_bytes` | 262,144 | 1,024-1,048,576 serialized bytes |
| `max_context_tokens` | 131,072 | 1,024-2,000,000 tokens |
| `thinking.type` (DeepSeek only) | `enabled` | `enabled` or `disabled` |
| `reasoning_effort` (DeepSeek only) | `low` | `low`, `high` or `max` when thinking is enabled |

The first six options apply to a task. The others are provider settings,
not guarantees about a particular gateway. Check **Model settings** and use
limits the provider supports. The default request body cap is 256 KiB.

DeepSeek and HKGAI share the generic workbench's stage budgets. The API
limit (`max_tokens`) covers a whole completion, including any reasoning.
The system prompt separately limits visible text in **one reply or segment**.

| Stage | Ordinary API | Long-form API | Ordinary visible | Long-form visible |
| --- | ---: | ---: | ---: | ---: |
| Planning and review | 8,192 | 9,216 | 1,500 | 1,500 |
| Work | 12,288 | 32,768 | 1,500 | 4,500 |
| Revision | 16,384 | 40,960 | 1,000 | 2,000 |
| Synthesis | 24,576 | 49,152 | 3,000 | 6,000 |

Initial planning uses the ordinary column because there is no accepted
plan yet. Review uses the accepted plan's long-form flag. The API budget
adds 512 per complexity level above the first (up to 2,048 extra).
Continuations request twice this amount. All calls are bounded by the
configured output cap and remaining context. For example, at complexity
two with a 65,536 cap and enough context, long-form work requests 33,280
tokens; with a 16,384 cap it requests 16,384. No configured cap is raised
automatically. Extra headroom is not a minimum generation length. Restart
the generic server after a code update; settings saved in memory do not
survive a restart.

The prompt uses the smaller of this limit and the actual request budget
after accounting for context. This is a model instruction, not a cut to
the file or the API budget. The provider may count non-visible generation
against its own limit. A length stop with no usable text produces
`output_limit_no_text`; the host cannot continue an empty segment.
Low effort or disabling thinking can leave more room for visible text,
but neither guarantees a nonempty reply. The host does not retry an empty
length stop automatically. A manual **Retry step** on a DeepSeek HTTP 200
empty length stop without a checkpoint requests twice the normal stage
budget, still capped by the configured output and available context.
**Resume** does not increase the budget. The visible reply limit is unchanged.
In **Reply & receipt**, compare the output cap, completion count and finish
reason. A valid DeepSeek `reasoning_tokens` count is part of completion
usage, never added again. Missing counts are unknown. The workbench does
not store reasoning text or infer reasoning usage from a length stop.

One run can execute at a time per server. Up to three independent assignments
can run concurrently. The host checks unique IDs, assigned roles, acyclic
dependencies and optional work (leaf steps only). A role can own several
steps. Each agent receives its role definition, the task, shared brief and
direct dependencies. A product may send up to two messages of 400 characters
each to other roles' steps. The host groups feedback by target, suppresses
duplicate requests and supports checked local edits or full replacements.

With quality review enabled, the orchestrator assesses each criterion and
reports conflicts. It can add up to three corrective assignments within the
step limit, using only existing roles. If tasks are added, a second review
assesses the new work without expanding the plan again. Review is model
judgment, not independent verification. Synthesis combines the latest
available versions into one `@@FILE answer.md` ... `@@END` block.
Supported final extensions: `.md`, `.txt`, `.html`, `.json`, `.csv`, `.tsv`,
`.svg`. Structural checks do not establish correctness, safety or usability.

For a long-form plan with a specified extension, the orchestrator can
instead return a single line, `@@COPY step_id`, if the step already contains
the entire final file. The host resolves the original step ID to the latest
successful version actually read by synthesis. It checks the reply ID and
digest, then applies the usual file, format, claim and quality checks. This
cannot select a path, a prior task or a superseded reply. Omissions, evidence
gaps or unresolved review findings disable copying. The saved model reply is
the original directive. The download contains the exact product bytes.

The host only collapses identical repeated top-level `long_form` booleans
in model plans. Conflicting values and all other duplicate keys are rejected.
Skill documents, tool requests and work products retain strict key checks.
A selected `output_extension` binds both planning and final validation.
The host fills an absent or null plan extension and rejects a conflicting
one; it does not relabel the generated file.

The planner can include an optional `output` record, for example
`{"extension":"txt","min_words":80,"max_words":100}`. File extensions
use lowercase names without a dot. Either bound may be omitted; equal
bounds request an exact count. Counts are whitespace-separated words in
the entire plain text or Markdown file, including headings, not a count
of characters or an instruction about a single section. The host enforces
the admitted constraints before publishing. A mismatch can retry synthesis
without repeating the team's work. Check the plan against the user request:
the model can omit or misinterpret a constraint.

### Autonomous work and tools

Agents can ask one another questions through peer messages (`kind: "question"`).
These can trigger revisions, not a request for user input. For missing
details, agents should label reasonable assumptions. If a task or legacy
role document says "Do not assume", agents should state the gap and give
conditional alternatives without asking the user or inventing preferences.
The host rejects requests for user input as invalid work and limits repair
attempts. Plan review and tool authorization are unchanged.

- Tools are off by default. Grant specific tools to specific roles only at
  confirmation. Grants last for this run, including recovery, not the next
  task. Tool results may be sent to the model. The host limits tool requests
  to four per turn, three turns per step and 64 calls per run. After three
  turns, the prompt requests the product using existing receipts, without
  offering more tools. Another request still fails with `tool_limit`. Arguments
  are bounded to 128 KiB per call and results to 4,000 characters.
- `text.analyze`, `data.analyze` and `artifact.validate` examine supplied
  content. `file.read` and `file.write` use only a virtual run volume
  (16 files, up to 512 KiB each, no host paths or overwrites).
  An explicit claim of writing a named file requires a successful write
  receipt for that name in the relevant step's scope. Inline content and
  instructions for saving it locally are not proof of a write. The host
  checks the stored bytes against write receipts before resuming or
  continuing a session.
- `web.search` searches the text of approved pages locally, not the open
  web. `web.read` reads an excerpt. Approve up to eight distinct public
  HTTPS page URLs, one per line, without credentials, queries or fragments.
  Fetches reject private destinations, redirects and unsupported formats.
  **Retrieved** means the page was obtained, not that a claim is true.
- `deepseek.search` is a separate, opt-in public search for a DeepSeek
  preview only. No list of approved pages is required. Grant it only to
  roles allowed to send public queries to DeepSeek. **Search may incur
  separate charges.** Each call uses the same gateway credential and the
  tool-call budget, not a chat completion. It sends only the agent's query
  (up to 256 printable characters), `count: 3` and `need_content: true` to
  `POST /v1/tools/search`. It does not enable automatic model-side browsing.
  The host never follows result links, redirects or retries a failed HTTP
  request. No results is a search, not a page retrieval.
  The receipt separates raw matches from usable results and counts missing
  or unsafe URLs, missing text, duplicates and results over the output budget.
  `unsafe_url_reasons` counts rejections by rule without recording rejected
  links or text. Search citations use HTTPS with ASCII paths, omit
  in-page anchors and known tracking parameters, and retain numeric page
  or article identifiers and language codes. Other query fields and hash
  routes are rejected. These citations never authorize `web.read` or
  `web.search`. For the same page, content can replace a snippet if it fits.
  **Search snippet only** is a lead. **Page excerpt** requires nonempty
  page content returned by the provider. Check the URL, time, text and
  receipt before relying on it. Neither state independently verifies a fact.
  See the [DeepSeek Search guide](https://api-docs.deepseek.com/guides/search/).
- `python.run` and `browser.test` require Docker and a compatible host-approved
  image pinned by digest in `MACP_WORKBENCH_IMAGE`. Browser testing also
  requires Python Playwright and Chromium inside that image. The isolated
  job has no network and a 20-second limit. There is no host execution
  fallback. A browser smoke test checks for visible text and page errors,
  not whether all interactions work.
- Inspect operation IDs, step IDs, outcomes, sources and outputs in **Tools
  & evidence** or the exported record. Missing, denied or failed calls do
  not support claims of verification. Check claims against actual evidence;
  automatic claim checks cannot catch every misleading assertion.

For an optional isolated browser image, review the Dockerfile and build
only from its directory, with no project data or credentials in the build
context. The build needs network access; subsequent test jobs do not.

```powershell
docker build -t macp-live-browser:local sandbox/live-generic-browser
docker image inspect macp-live-browser:local --format '{{json .RepoDigests}}'
```

Choose the exact locally approved `name@sha256:...` entry returned by
inspection, not a tag, a digest from another build or a guessed value.
If none is available, leave execution disabled. In the shell launching a
new server set `$env:MACP_WORKBENCH_IMAGE` to that full reference. Existing
servers do not inherit it. A role still needs a separate explicit tool grant.
The repository browser fixture below exercises the workbench UI, not any
generated HTML. To assess a generated application, test its interactions
in a separate approved sandbox and check the result against the task.

The planner can set `needs_public_evidence: true` on a research step. This
is a requirement, never a grant. Plan review identifies the corresponding
role. Only authorized operations can be requested, and only a page excerpt
with an intact receipt from this step or its revision chain satisfies the
retrieval check. Without one, the host records `quality.evidence_gaps` and
marks the file partial even if model review was positive. An unrelated
step's search is not a substitute. Retrieval does not certify relevance,
accuracy or completeness. The host does not initiate paid searches by itself.
Stating that a page could not be retrieved or should be checked before
publication is not a claim of access. A claim of both searching and reading
a named page needs evidence of the search and content for that URL.

For Markdown and plain text, **Quality checks** can flag contradictory
additive equations by line number. This is a narrow advisory check, not a
spreadsheet or prose verifier. It skips fenced code and ambiguous expressions.
An example of incorrect math can be intentional: the host neither rewrites
the answer nor spends another model call on this warning.

### Sessions and data handling

**New session** starts an independent team. After a complete or partial
delivery, **Continue task** creates another task with the same roles and
agent identities. **History** reopens records and lets you select a delivered
file version. The next task always appends to the session; selecting an older
file does not roll back shared memory or the latest workspace files. Finish
or cancel open tasks first. Use the original gateway.

The host shares bounded summaries of the last four delivered tasks and up
to four recent notes or output excerpts per role. Only the corresponding
role receives its own notes in the next task. The host integrity-checks the
selected artifact and supplies its full contents, original request and any
legacy decisions to the planner and subsequent stages. These are historical
inputs, not new authorizations. A download name is not a virtual file path.
A failed or cancelled follow-up stays visible without adding memory or files.

When a file version is selected, a work step may return
`{"prior_edits":[{"find":"unique phrase","replace":"new phrase"}]}`
with optional peer messages. The host checks the base byte count and SHA-256.
All 1-16 matches must be exact, unique and non-overlapping in that original
file. Empty or ineffective change sets are invalid. No earlier replacement
can create a target for a later one. This creates an in-memory work product;
it never changes the prior file or grants write access. Downstream steps
receive the full result. Ordinary revision `edits` still apply only to the
first input of that revision.

Treat the server as a private, single-user workspace. Loopback checks and
session separation are not authentication or encryption. Local records and
exports may contain user inputs, role notes, tool outputs and prior work.
Keep secrets out of tasks, documents, URLs and reports. Do not commit the
state directory or raw exports.

### Failures, recovery and downloads

- The host records credential-screened attempts before schema validation.
  For current checkpoints, resumption and publication audits reconstruct
  accepted products from the saved raw attempts, checking reply IDs,
  digests, edit bases and revision inputs without repeating tool calls.
  It accepts a whole fenced JSON object and normalizes unambiguous trailing
  commas or literal line breaks in strings. Invalid side messages are
  diagnosed separately where valid work can be retained. Eligible schema
  failures get a targeted repair and then one local regeneration, not a
  replay of the entire plan. JSON syntax errors include the location.
- For long-form work and full revisions, a single `@@WORK` line, literal
  body and final `@@END` line avoid double-escaping source code. The host
  validates it as a text-only product. An embedded call is inert. Peer
  messages, edits and tool requests still require a JSON object.
  A malformed or nested frame cannot become a plain-text revision.
- Planning, work, revision and synthesis have different output budgets,
  adjusted for complexity, long-form output and available context. An
  observed length stop or long-form `@@MORE` marker can trigger continuation
  (up to four segments per generation). The host checks the byte offset or
  exact overlap before joining. Incomplete segments are not final files.
  After a bad join, **Resume** asks for a position-correct suffix from the
  saved prefix. **Retry step** does the same for existing assignments.
  For a failed initial plan only, **Retry step** archives the prefix and
  requests a fresh plan under the current budget. It does not bypass plan
  validation, preview or tool consent. The rejected suffix stays
  in the local history, not in the prompt. A shared punctuation mark alone
  is never enough to join two segments.
  A second file or work header inside an unfinished file cannot be fixed
  by a suffix. The host saves the rejected prefix and regenerates only
  synthesis under the existing repair and total call limits. This also
  applies on explicitly resuming an older invalid checkpoint. Unknown
  delivery still needs step-specific acknowledgment.
  A conservative context estimate or byte limit can block a call before
  sending it; required dependencies are not silently trimmed.
- Planning, repairs, continuations, tool follow-ups, reviews and synthesis
  all consume the same persisted call budget. Reservations are not billing
  records. Restarting or retrying does not restore budget. Exhaustion blocks
  confirmation, resumption and retries without discarding an existing delivery.
  An exhausted preview can still be cancelled.
- Optional assignments, revisions and advisory reviews reserve the last
  call for synthesis. If this prevents a check from finishing, the missing
  step is recorded as `synthesis_reserved` and the file is partial at best.
  Required work can still exhaust the budget. A final call does not guarantee
  a valid file or leave room for continuation. The reviewer may propose only
  as many assignments as the remaining budget could cover with one call per
  addition, another review and synthesis.
- Refresh or use **Check status** after a lost response. This reads the
  same run without replaying a POST. **Resume** resumes recoverable work;
  **Retry step** targets one failed step. Valid successful dependencies are
  reused. Only the latest task in a session can resume. Restore the same
  gateway and model after a restart.
- For an old `waiting_for_user` checkpoint, choose **Resume** manually.
  Pending questions are marked skipped with no answer. Unfinished work
  resumes using valid dependencies; opening the record alone does nothing.
- After a host upgrade, resuming also checks saved work against
  current evidence rules. An unsupported claim may reopen just that product
  before any dependent has succeeded or revision rounds have started. The
  old reply and its messages remain in the export, not in active handoffs.
  Affected steps with tool effects, uncertain sends or unfinished segments
  cannot be automatically replayed. Inspect the record before starting over.
- Unknown delivery is never automatically resent. Check the provider
  first; a step-specific retry requires acknowledgment of possible duplicate
  charges. **Cancel run** stops further work but cannot retract requests
  already in flight. Cancellation is terminal.
- Up to eight unconfirmed plans retain their provider settings in memory.
  Restarting or evicting a preview invalidates its approval: edit and replan.
  Execution checkpoints are stored on disk.
- A failed optional step or revision can leave a `partial_success` delivery
  with explicit omissions or an earlier valid result. Unresolved review
  criteria can also cause partial delivery. Inspect **Quality checks**.
  Failed, blocked and cancelled runs do not have a final download. Completed
  step outputs remain independently accessible.
- The default local record is `.macp/live-generic/<run-id>/`: `question.txt`,
  `run.json`, `events.jsonl`, `reservations.jsonl`, `reply_<id>.txt` and
  `artifact/` as available. A grant is bound to the approved team and
  destinations in `consent.json`. A segmented generation has a separate
  `segment_<id>.json` journal so its prefix survives a process exit.
  The final download checks the recorded SHA-256.
  **Export collaboration record** downloads the snapshot and event log.

## Loopback API

Use the exact `127.0.0.1:<port>` host. POST requests require the matching
`Origin` header and an `application/json` object. Send
`X-MACP-CSRF: workspace-v1` as the UI does; it is required for provider
configuration. Unknown action fields and duplicate JSON keys are rejected.

- `GET /api/examples` returns the editable examples loaded at startup.
- `GET /api/provider-config` returns public settings and a revision, never
  a key. `POST /api/provider-config` replaces the settings with `base_url`,
  `model`, `api_key` and optional provider limits. For `api.deepseek.com`
  only, the workbench also accepts and forwards these top-level fields:
  `"thinking":{"type":"enabled"},"reasoning_effort":"low"`. For direct
  answers, send `"thinking":{"type":"disabled"}` without `reasoning_effort`.
  The default HKChat model uses `"thinking":{"type":"disabled"}` and omits
  `reasoning_effort`. Other HKChat models omit both fields.
  Each preview uses its original settings through confirmation.
  See [DeepSeek Thinking Mode](https://api-docs.deepseek.com/guides/thinking_mode/).
- `GET /api/sessions` returns `sessions` with task versions and metadata.
- `POST /api/runs` takes `run_id` (32 lowercase hex characters), `question`,
  optional `skill` (`format`: `json`, `yaml` or `markdown`; `content`: text),
  optional booleans `preview` and `hybrid`, and the task options above.
  For a follow-up use a new `run_id`, existing `session_id` and optional
  positive `artifact_version`, without a skill or hybrid mode. Repeating
  an ID with identical inputs reads the existing run; changed inputs
  conflict. A new run returns HTTP 202, not a completed result.
- Send the current `provider_revision` when starting, resuming or retrying.
  A stale revision blocks new dispatch. After a timeout,
  read `GET /api/runs/<id>` before deciding whether to act again.

The following paths are relative to `/api/runs/<id>`:

| Method and path | Body or result |
| --- | --- |
| `POST /confirm` | `{}` for no tools, or e.g. `{"tool_grants":{"access":["data.analyze"]},"web_sources":[]}` for an awaiting plan. Repeated confirmation does not restart work. |
| `POST /resume` | `{"provider_revision":"<current revision>"}` to resume recoverable work without replaying unknown deliveries. |
| `POST /retry` | `step_id`; add `acknowledge_unknown: true` only after explicit acceptance of duplicate-send risk. |
| `POST /cancel` | `{}` to request cancellation. |
| `GET /steps/<step-id>` | A completed step's text. |
| `GET /files/<filename>` | A named file in this run's virtual volume. |
| `GET /download` | The current complete or partial final attachment. Check status first. |
| `GET /export` | Collaboration record as a JSON attachment. |

## Offline verification

Use the configured Python environment with pytest and pytest-asyncio. The
browser check needs Node.js, the **Node** Playwright module and a local
Chromium-compatible browser. Run from the repository root in PowerShell:

```powershell
python -m pytest -o pythonpath=src -o 'python_files=test_live_*.py' -q tests/macp/unit
$env:MIDTEST_PYTHON = (Get-Command python).Source
node scripts/check_live_generic_browser.cjs
```

For the existing Windows environment without activating it:

```powershell
$env:MIDTEST_PYTHON = (Resolve-Path .\.macp\pr24-venv\Scripts\python.exe).Path
& $env:MIDTEST_PYTHON -m pytest -o pythonpath=src -o 'python_files=test_live_*.py' -q tests/macp/unit
$env:MIDTEST_SCREENSHOTS = '.macp/multitask-workbench-e2e'
node scripts/check_live_generic_browser.cjs
```

`MIDTEST_SCREENSHOTS` is optional. If discovery fails, point
`MIDTEST_PLAYWRIGHT_MODULE` at the installed Node module and
`MIDTEST_CHROME_PATH` at the browser executable. No server or real key is
needed. The script starts its own ephemeral loopback fixture, uses scripted
model responses and blocks off-origin browser traffic. It exercises the UI,
role review, local tools, peer feedback, history, recovery, partial delivery,
downloads and model settings at desktop, tablet and mobile widths. These
checks do **not** verify credentials, provider behavior or answer quality.

## Live acceptance procedure

Only run live tests with permission to transmit the material and spend the
model budget. Use a separate test store and keep original inputs unchanged.
This checklist is not a claim that any live run passed.

1. **Six-task live test:** Start a **New session** for each task, including
   the second task for each team. Load the corresponding original role
   document each time, including the introduction and roster. Compare all
   12 IDs, names and responsibilities across the three documents. Record
   six independent version-1 outcomes. No task inherits a prior artifact.
   If a task refers to unavailable prior work, report that limitation.
2. **Separate auto-mode checks:** Test at least three unrelated tasks without
   a role document: a simple task, one with dependencies and one missing inputs.
   Inspect the rationale visible in the goal, criteria, team and steps.
   Separately check hybrid mode with a partial roster and explicit approval.
3. Inspect the actual artifact against each requirement. Exercise software
   functions and data compatibility in isolation; check citations and claims
   against retrieved sources; recompute calculations from stated inputs.
   Record failures, unchecked assumptions, missing evidence and partial
   results. A model review, HTTP 200 or a downloadable file is insufficient.
4. Report the model, run IDs, versions, status, calls, reported token usage,
   repairs and remaining gaps. Distinguish complete, partial, awaiting approval,
   failed, blocked, cancelled and untested cases. Never include credentials
   or private raw responses in a test report.

### Independent auto-mode probes

Start each as a separate session, without an example, role document or prior
context. These are test inputs only, not role templates or expected outputs.

1. **Museum label:** "Write a 45-55 word label for children aged 8-10
   about a hand-cranked wooden music box with a brass cylinder and a
   missing handle. Use only the details provided. End with one question
   that encourages observation." Count words and questions and check for
   invented dates, provenance or claims that the mechanism works.
2. **Freight reconciliation:** "Reconcile dock receipts: lot A has counts
   14, 19, 23; lot B has 7, 9, 12, 11. The manifest says A=60 and B=38.
   Deliver CSV with columns lot,observed,manifest,variance, where variance
   is observed minus manifest. Include a combined TOTAL row. Use a data
   tool for sums when available." Grant only `data.analyze` to the relevant
   worker. Independently recompute the totals, parse the downloaded CSV,
   and match each claimed calculation to its recorded operation.
3. **Theater rehearsal:** "Prepare a 90-minute rehearsal schedule for a
   community play with two actors, a warm-up, scene work, one break and
   a closing discussion. Do not assume a start time or break length. Include
   a separate props checklist." Check that the schedule uses variables or
   conditional timings, totals 90 minutes for valid break lengths and
   neither requests clarification nor invents a preference.

### Audit recorded deliveries

Use the read-only verifier on the host's local run store. For example,
for one team's two independent runs, set the PowerShell variables to the
actual IDs and input paths. Use `--require-review` if review is required.

```powershell
python -B scripts/check_live_generic_acceptance.py --root .macp/live-generic-8774 `
  --model t2_deepseek-v4-1-flash-1017_fp8_1m `
  --document $firstId $roleDocument --question $firstId $firstQuestion `
  --document $secondId $roleDocument --question $secondId $secondQuestion `
  $firstId $secondId
```

Input comparisons use whole-file UTF-8 bytes, including line endings.
Repeat for each team. Check for six distinct session IDs, each at version 1.
For separate tasks without documents, omit `--document` and use
`--require-auto`. Duplicate run IDs are rejected.

Set independent requirements for each run when an explicit format, prose
length or successful tool call is part of the task. These checks work even
if an earlier host or the planner omitted the constraint. For example:

```powershell
python -B scripts/check_live_generic_acceptance.py --root .macp/live-generic-8774 `
  --require-auto --require-review --words $labelId 45 55 `
  --extension $freightId csv --require-tool $freightId data.analyze `
  $labelId $freightId
```

Use the extension without a dot and inclusive word bounds. Repeat
`--require-tool` for multiple tools. An `output` or `tools` issue rejects
the run even if the model reported all criteria met. A tool's presence
alone does not establish that it was used for the right calculation.
Combining `--words` and `--require-tool ID text.analyze` for one run also
requires a successful count of the exact downloaded text. An earlier
draft, even one of the same length, fails with `unmeasured_text`. When
checking a revision, the earlier version must be intact, not necessarily
correct. Each version still receives its own assessment.

Use `--require-retrieved RUN_ID` to independently require at least one
distinct public page with content in the successful stages of a run.
An observed search with only snippets can pass `--require-tool` and still
fail `retrieval`. The verifier also recomputes marked research gaps from
the latest versions, whether or not the run snapshot reports them.

The verifier also checks the recorded plan and receipts for failed or
blocked runs. Check `length_stops`, `empty_length_stops`, `skipped_stages`
and `tool_failures`. Missing usage is unknown, not zero. These diagnostics
do not qualify a failed run as delivered. Inspect any `sum_conflict_lines`
even if the structural audit passed; line numbers start at one.

The verifier checks recorded HTTPS receipts, usage, plan, review, artifact
bytes and session continuity. It reconciles tool results with recorded
grants and the event journal. Compare `observed_tools` with the expected
operations. For copied files and cross-task edits, the verifier reconstructs
the products from saved replies and checks their hashes without executing
the contents. Check that new runs neither pause for clarification nor record
user decisions. Offline mocks, partial results and inconsistent evidence
do not pass. These records are local, not provider-signed attestations.

### Optional session continuity test

Test continuity separately from the six independent runs. Start a new
session for a team, deliver its first task and use **Continue task** for
its second. Confirm that the team reuses the selected artifact and original
request. For this pair only, add `--consecutive` to the first verifier
example and omit `--document $secondId $roleDocument`. List runs in task
order from v1, each selecting the immediately preceding artifact. A branch
from an older version does not count as a consecutive handoff.

Inspect functional continuity separately: create records in the first
delivered application and confirm they can be used in the next version.
Two downloaded HTML files do not necessarily share browser storage. Test
the documented migration or import flow in isolation and independently
recompute the displayed results. Passing the previous artifact to a model
does not transfer runtime data from a browser.
