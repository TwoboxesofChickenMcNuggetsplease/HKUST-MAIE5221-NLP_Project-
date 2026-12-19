# Week 2 A: workspace API and consumer handoff

Updated: 2026-11-22 (America/New_York). Schema: `collab/1`.
API envelope: `workspace-api/1`.
This document describes implemented APIs, not a Raft-compatible protocol.

C's Docker executor, private workspace, file/Python handlers and isolation tests
are now present in the synchronized checkout. A composes those interfaces in an
opt-in fixed fixture host; missing C foundation code is no longer the blocker.
The [A acceptance card](week-02-member-a.md#november-22-current-handoff)
records the real backend verdict, the separate same-run rendered-view verdict,
the exact checkout/image, and the raw evidence. C's separate execution record
is not a substitute for this gate.

## Running locally

Use Python 3.11 with the project installed and `requirements-adapter.txt` plus
pytest/Ruff for verification. The task-local verified environment is
`.macp/verification/week02-a/venv/Scripts/python.exe` on this Windows checkout.
No dependency manifests or the original CLI were changed.

```powershell
& '.macp/verification/week02-a/venv/Scripts/python.exe' -m macp.workspace --help
& '.macp/verification/week02-a/venv/Scripts/python.exe' -m macp.workspace demo --provider fake
& '.macp/verification/week02-a/venv/Scripts/python.exe' -m macp.workspace serve --provider fake
```

`serve` binds `127.0.0.1:8765` by default. Options select the database, port,
control token file and execution-root boundary. First startup provisions Alice
and Bob. Their tokens are written to the control file, never printed; the file
must stay outside any agent execution workspace. Keep this file: startup does
not silently regenerate credentials for an existing database.
Windows token files use a protected current-user/SYSTEM-only DACL at creation;
reads reject unsafe ACLs. Provisioning across the database and token file is not
atomic: a crash between them requires a future credential-recovery procedure,
which this API does not provide. No token rotation is performed automatically.
Predictable database/token/WAL/lock path overlaps and execution-root placement
are rejected before provisioning. The database directory must be trusted and
owner-controlled: token-file ACL checks do not harden an existing database/WAL
directory against another local OS account. This checkout's inherited `.macp`
directory permissions are not a hostile-local-user security boundary.

Without `--fixture`, `demo` uses a temporary database and real collaboration/v1
persistence, admits one coordinator and one Coder, and uses the same authenticated `/v1/start`
control as the service to call B's single-turn adapter with a fixed fake
response. It prints IDs, replay identity, model count, concurrency,
waiting reason and the explicit missing-isolation limitation. It runs zero tools
and cannot accept a delivery. It is not a sandbox repair test.

## Fixed inclusive-sum fixture

```powershell
& '.macp/verification/week02-a/venv/Scripts/python.exe' -m macp.workspace demo --provider fake --fixture inclusive-sum
& '.macp/verification/week02-a/venv/Scripts/python.exe' -m macp.workspace serve --provider fake --fixture inclusive-sum --database .macp/fixture-workspace.sqlite3 --token-file .macp/control/fixture-member-tokens.json --execution-root .macp/fixture-workspaces
```

`--provider fake` selects scripted model responses, not fake tools. In fixture
mode, the host uses C's actual broker and file handlers and runs the fixed check
through C's Docker executor. No candidate Python or pytest runs on the host.
The default non-fixture service remains admission-only. `--image` is allowed
only with `--fixture` and defaults to `macp-sandbox:week2`; preflight requires a
usable local daemon and an existing trusted image, resolves its `sha256:` image
ID, and neither starts Docker nor builds/pulls an image. Unavailable prerequisites
produce `Fixture NOT RUN` with no host or test-double fallback.

The fixture demo is temporary by default. Pass `--retain-state NEW_LOCAL_DIR`
to retain the exact run for a rendered view: `workspace.sqlite3`, its sibling
`workspace.sqlite3.fixture-data`, `scratch` and the private
`control/member-tokens.json`. Reopen these same paths with `serve` and the
same image ID; read the existing item. Do not issue a new start or include
the token file in a shared evidence bundle.

Fixture admission uses the existing `SubmitWorkItem` DTO with this exact
objective and acceptance criteria (the criteria are also the DTO default):

```json
{
  "source_message_id": "<returned message ID>",
  "objective": "Repair inclusive_sum so that it includes every input number.",
  "acceptance_criteria": ["Provide captured checks for the requested repair."],
  "idempotency_key": "<new action key>"
}
```

Other assignments are rejected with `fixture_assignment_mismatch`. Claim and
explicit start still use the normal authenticated endpoints and current item
revision. HTTP input cannot choose a transcript, image, command, snapshot or
executor. The pinned workflow reads and writes only `calculator.py`, then runs
exactly `python -m pytest -q public_tests/test_calculator.py` with a 30-second
request limit. All six frozen Coder decisions now run: read, write, check,
`publish_artifact`, `submit_handoff`, then `report_result`. After the check,
the host compares the proposed patch byte-for-byte with the diff of the sealed
base and candidate. The exported source file and the published patch have
different IDs and hashes. The handoff targets the existing coordinator and
references only that patch and the actual Coder check. Submitting it does not
wake the parent: the final report seals B's typed handoff using the saved
submission, followed by the independent root check.

`FixtureVault` seals the initial and candidate two-file snapshots
(`calculator.py` and the hash-pinned `public_tests/test_calculator.py`). Its
host-only journal lives under `<database>.fixture-data`, separately from the
control database, credentials and disposable execution workspaces. Only those
two sealed inputs reach the check container; the port cannot write the runtime
database. Owner-thread publication verifies bytes, scope, ACL, the exact request
and observed result before recording artifacts and evidence.

For the accepted run, use the [standalone same-run reopen command](week-02-member-a.md#d-handoff-verify-the-existing-run-not-another-demo),
not the example database above. A fixture `demo` **without** `--retain-state`
removes its temporary database and vault on exit; its printed IDs cannot reopen
it. The accepted demo retained both. D reads their evidence through the
authenticated API, not through SQLite or the vault. The ignored `.macp` logs
are local evidence, not a shared artifact store; never include member tokens
in a handoff.

## Endpoints

Every request needs `Authorization: Bearer <local-member-token>`. The exact Host
must be the bound IPv4 loopback authority. POST also requires
`Content-Type: application/json` and `X-MACP-CSRF: workspace-v1`; a browser Origin,
if present, must exactly match the bound service origin. There is no cookie
authentication, CORS, HTML preview or token-issuing HTTP endpoint.

| Method and path | Request / returned data |
| --- | --- |
| `GET /v1/bootstrap` | Authorized workspace/channel/thread/member DTOs; no token field |
| `GET /v1/teammates` | Stable Coder and Reviewer profiles; Reviewer is not runnable in Week 2 |
| `GET /v1/messages?thread_id=...&after=0&limit=100` | Authorized human messages after the sequence cursor |
| `GET /v1/items` | Items visible through the member's source-thread history boundary |
| `GET /v1/item?work_item_id=...` | One authorized item with delivery, execution and cleanup states |
| `GET /v1/evidence?work_item_id=...` | Existing coding-stage handoffs/checks and artifact references; every read verifies current source visibility and each artifact's reader ACL. No snapshot capture, model/tool call or artifact byte download |
| `GET /v1/events?after=0&limit=100` | `events` and `next_cursor`; reconnect/backfill, at most 100 scanned authorized-thread records |
| `POST /v1/messages` | `PostMessage`: `thread_id`, `body`, `idempotency_key`, optional `reply_to`/`mentions` |
| `POST /v1/items` | `SubmitWorkItem`: `source_message_id`, `objective`, `idempotency_key`, optional Coder/acceptance criteria |
| `POST /v1/claims` | `ClaimWorkItem`: item ID, expected revision, key; optional bounded budget/deadline. Returns current command and immutable v1 binding, or null when a pending intent no longer permits admission |
| `POST /v1/start` | `StartWorkItem`: item ID, current expected revision, key. Claimant-only, starts the admitted Coder once; returns persisted start command (including model request count) and current item |
| `POST /v1/cancel` | `CancelWorkItem`: item ID, expected revision, key, optional reason; current state after cleanup check |

Unknown JSON fields, including forged sender/owner/grant/run fields, are rejected.
Use a new idempotency key for each different action. Retry an identical action
with the same key. POSTs cannot be embedded in ordinary chat text; `/approve`
and mentions have no control semantics. Claim admission does not invoke a model.
After a successful claim, read the current item revision before starting it.
Binding records `queued` / `explicit_start_required`; it does not remain
`binding_pending`. An identical claim retry can read its existing binding after
expiry or cancellation, but cannot restart it or acquire new authority.

`start` accepts no provider transcript, workflow, tool arguments, sender or
grant fields. It commits a separate start intent before invoking the worker.
With the default CLI/service configuration, one fake response asks for an
unconfigured isolated executor and suspends for a human. A trusted embedding
can instead supply a versioned workflow; each step prepares one fake response
from the current authorized projection, interleaved with the actual injected
executor. An unresolved tool blocks the next step. A start receipt marked
`applied` means that the control command was consumed, not that the job or
repair succeeded. Read the item's execution/waiting state and error code, and
the separate authorized evidence view for the Coder verdict. The exact same key returns the
recorded outcome without a new request; a different key cannot start that item
again. Worker-dispatch exceptions are marked uncertain. A crash or storage error
after the start intent commits may leave `dispatched` until startup reconciliation
marks it uncertain; neither state permits automatic replay. Resume/correction is
a separate Week 3 feature.

Responses wrap data in `{"api_version":"workspace-api/1","data":...}`. Errors
use a small stable code without echoing submitted data. Authentication failures
are 401, denied scope 403, revision/idempotency conflicts 409, malformed input 400
and unavailable host prerequisites 503. The CLI `request` subcommand reads the
member token from the control file and sends the required headers; tokens need
not appear in shell arguments.

## Ownership and implementation hooks

- B: `WorkspaceBridge.teammate_binding` returns accepted v1 records.
  `project_workspace_context` receives an authorized source Message and no
  extension IDs in its model reference registry. `run_fake_turn` and
  `run_fake_transcript` compose the existing SingleTurnRunner; B never dispatches
  tools directly. Task/assignee/grant mappings are immutable.
- A/B: `WorkspaceService(..., workflow=CoderWorkflowConfig(...))` pins the
  profile, ordered step descriptors and their versions at admission. Bump the
  version whenever a trusted callback changes behavior. At most 32 steps and
  the original Run budget/deadline apply. Callbacks get current bounded
  projections, resources and authorized IDs, not tokens, SQLite or future tool
  results. Supported step kinds are `call_tool`, `send_message`, `ask_human`,
  and `report_result`; `publish_artifact` and `submit_handoff` additionally
  require intake-pinned `CoderProposalHooks` and tool, export and evidence
  policies. The fixed fixture resolves B's six templates against the current
  grant and evidence. Hosts that do not enable the two new hooks keep their
  existing workflow. The final step must ask or report.
- C/A: C supplies the broker, registered handlers, private workspace and Docker
  executor. A's fixture adapter adds closed argument models, exact reference
  validators, a durable ExecutorPort journal and sealed artifact/check inputs.
  The additive `ToolRuntimeConfig` binds schemas, snapshot/ACL callbacks, a policy version and
  execution bounds. Register the same schemas in `SQLiteStore`, then inject the
  config into `WorkspaceBridge(..., tools=config)`. Configuration is fingerprinted
  at admission and rechecked on startup; it cannot silently broaden an old Run.
  The non-fixture HTTP/CLI host supplies no executor and advertises no tools. Do not
  use an upstream host command tool as a substitute for the Docker boundary.
- C/A: `WorkspaceService(..., tools=tools, exports=ExportRuntimeConfig(...))`
  enables **owner-thread registration**, not byte export from a container.
  For a completed successful job returning new artifact IDs, `resolve(binding,
  request, observed)` supplies its typed manifest; `verify_export(..., manifest)`
  checks immutable bytes, sizes and snapshot membership outside SQL.
  `authorize_current(..., manifest)` must be a cheap read-only check, including
  during commit. Each artifact must match the exact operation, attempt, grant,
  scope and permitted reader set. A commits the artifact metadata, operation
  result and private root-addressed export receipt together. The trusted host
  can use `controller.committed_exports(intake_receipt)` from its snapshot
  policy to select the output snapshot for a subsequent check. No model or HTTP
  client supplies a manifest; none of the callbacks may put artifacts in SQLite.
  A registered export without a check is not a coding verdict.
- C/D: `EvidenceRuntimeConfig` is an additional, opt-in trusted host policy.
  `capture(binding)` returns a bounded `CandidateEvidence` allowlist containing
  the fixture, base/candidate snapshots, changed paths, already-published artifact
  ID/hash pairs, required check-operation IDs and exact claim/input revisions.
  `verify_snapshot(binding, candidate)` must verify the immutable bytes, hashes
  and actual diff outside database transactions. `authorize_current` and
  `authorize_check` are cheap, non-mutating policy checks repeated at commit.
  Changing callback semantics requires changing `config_version`; both tool and
  evidence configurations are fingerprinted at admission. Model text never
  supplies these callbacks or establishes the allowlist. The generic adapter
  implements no file exporter; the fixed host supplies `FixtureVault` as its
  immutable snapshot source.
  Inject through `WorkspaceBridge(..., evidence=config)` or the trusted
  `WorkspaceService(..., tools=tool_config, evidence=config)` constructor.
  CLI defaults remain unconfigured; `--fixture inclusive-sum` installs only the
  fixed host policy. No HTTP request can install these hooks.
- D: consume API DTOs for the small views. `delivery_state` is not a v1 Task
  state; show `execution_outcome`, `waiting_reason` and `cleanup_status`
  separately. Keep `done` inaccessible without Week 3 review/evidence acceptance.
  UI refresh, polling and chat storage do not issue model requests.

## Evidence and durability contract

Claims commit in the extension before v1 intake. The same intake key recovers the
same Run after a crash. Binding commits separately before dispatch is permitted.
Budget and deadline are not recomputed during retries. New assignments get fresh
runtime identities while teammate records persist. A waiting coordinator releases
the model slot. Missing token/cost usage stays unknown; holds are conservative.
Each supported worker turn and its status/tool intent commit in one public v1
transaction. A tool submit has a durable pre-submit marker, exact operation hash,
fence and bounded request. Unknown no-job submissions do not automatically retry.
Known jobs can be inspected or cancelled through the injected port; only observed
termination permits cleanup. The fixture port durably claims before effects and
never re-executes an uncertain operation. Cancellation revokes publication
authority; C's synchronous executor does not provide immediate external kill
through this port. Unconfirmed cleanup remains unknown until an actual bounded
run/cleanup result is observed. Offline contract tests do not establish Docker
isolation or prove cleanup on this host.

Captured operation summaries feed the next authorized worker context; shared
`runtime_tool_observation` events expose only bounded status facts when tools or
evidence are configured. Neither establishes isolation acceptance. Unresolved
or unauthorized artifact references are rejected. The opt-in evidence adapter
resolves existing Artifact records, checks their producer/run/hash/base/ACL and
matches terminal operations to their exact committed execution requests and
candidate snapshot. It composes B's `assemble_handoff` and D's `score_handoff`,
then rechecks current authority and durable metadata before committing the turn,
attempt exit, handoff, child state, event and notifications together.
For the six-step fixture, the patch publication and the submitted handoff
intent each have their own completed, root-addressed receipt, not an executor
job or early child completion. The terminal report must cite the same patch
and check. The typed handoff retains the submitted summary, issues and next
action. Intermediate private payloads are not emitted to the shared thread.

A `CodingStageRecord` distinguishes accepted, rejected and inconclusive coding
checks. Failed observed checks cannot be promoted by a worker completion claim.
Its optional `check_origin` is either
`{"backend":"docker","image_id":"sha256:<64 hex digits>"}` for the actual
pinned backend, or `{"backend":"test_double","image_id":null}` for offline
tests; legacy records can omit it. A recorded Docker check still has
`isolation_acceptance: "not_established"`. The isolation suite is a separate gate.
A passing Coder stage wakes the root; it never establishes final root success.
The opt-in fixture host then authorizes a separate fixed check on the exact
candidate under the root grant, fence and original deadline. Its private
`root_checks` receipt has a distinct job and operation ID, the candidate and
source stage IDs, observed output/exit and provenance. Only an independently
observed, cleaned-up real Docker pass accepts the Run. A synthetic root
observation cannot accept it, and no root check accepts human delivery.
Without this fixture configuration the root still waits for final verification.

Shared thread events contain only stage status, not artifact IDs/hashes, check
output, changed paths or worker prose that might quote private evidence. Detailed
handoffs remain behind `GET /v1/evidence`: a human who can read the discussion
still receives scope denial when any referenced artifact lacks that human's
read permission. The endpoint reads persisted evidence and does not run the
snapshot callbacks or reevaluate a candidate. Shared stage events expose only
the bounded `check_backend` status, not the image ID or private check details.
The fixed host implements immutable candidate transfer and captures the actual
Docker observations when the engine, image and checks are available.
There is no public artifact-byte download endpoint.
Stage records are immutable facts from publication time. After cancellation or
deadline failure, use the response's current `run_state` and `root_task_state`
alongside those historical records; a recorded pending final validation cannot
override a later terminal root outcome.

The frozen positive-only model budget
contract cannot express a zero-model-call tool reservation, so this slice does
not invent tool-cost accounting or claim aggregate external compute quotas.

The host's existing owner-thread idle hook terminalizes expired work only when
there is no outstanding request/job/tool outcome. Unknown outcomes remain held.
Exhausting the fixed model-call/token allocation records a child/root failure,
without another request or a fresh budget.

Projection uses committed v1 outbox envelopes and labeled public task/attempt
snapshots. Receipt+view mutation is atomic. Cancelled or superseded input cannot
publish a late result. No raw private history, provider prompt, credentials or
untrusted active HTML is exported. Artifact download, review approval, note
editing and arbitrary external writes are intentionally not API endpoints here.

The supported tests are the four exact A-card files plus
`test_workspace_store_security.py`, `test_workspace_service.py`,
`test_workspace_claim_race.py`, `test_workspace_dispatch.py` and
`test_runtime_tool_dispatch.py`, with evidence-path coverage in
`test_runtime_evidence.py`, `test_runtime_evidence_security.py` and
`test_workspace_evidence.py`. Since the develop sync, the focused suite also
covers the historical/synchronized byte comparisons, the configured public
start, export registration, vault invariants and the composed fixture port/host.
`test_workspace_coder_pipeline.py` uses inert handlers;
`test_fixture_port.py` and offline `test_fixture_host.py` cases keep C's real
broker/file handlers but replace the final sandbox boundary. None executes the
public tests in real Docker. Run `scripts/verify_rft05_backend.py` with a
trusted local image ID for the real demo, the 14 C isolation cases and the
separately marked A fixture test. Inspect its JUnit, not just pytest's exit code.
Run
`python scripts/verify_week02_a.py --focused` for additive tests and
`python scripts/verify_week02_a.py` for the full offline regression, commands,
JUnit and raw evidence under ignored `.macp/week-02-member-a/`.
Both commands exclude `sandbox` and `live`; passing them cannot close RFT-05.

For the separate generic `python.run` report path and D's registered-ID
readback, see [the A-to-D export handoff](python-run-export-handoff.md).
