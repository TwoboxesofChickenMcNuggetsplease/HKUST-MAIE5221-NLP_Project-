# Team Execution and Acceptance Cards - v1.3

**Updated:** 2026-11-12 (America/New_York). **Status:** Week 2/3 planning amendment;
runtime work is not claimed complete. Week 1 text, commitments, implementation,
contracts, tests, and acceptance history are preserved. This revision changes
the following two weeks and their delivery gates only.

The existing Hermes mechanisms and four workstreams remain. The November 2-22
window is retained in [implementation plan v1.1, section 19](multi_agent_collaborative_platform_implementation_plan_v1.1.md#19-three-week-mvp-execution-and-team-ownership).
The [Raft-inspired Week 2/3 amendment](raft_collaboration_weeks_02_03.md) defines
the new collaboration layer, its frozen-v1 mappings, scope, and RFT acceptance IDs.
It supersedes the earlier Week 2/3 slice, not the full-platform architecture.
The [Hermes research report](research/hermes_agent_reuse_en.md) provides the detailed
analysis. Its recommendation IDs are retained below; source references are pinned
to Hermes commit `71736c9f32597bbca9d89cede5aa136e55946b2f`.

## Delivery Scope and Version Changes

The revised MVP adds a small local collaboration workspace over the existing
execution foundation: persistent Coder/Reviewer teammates, a shared development
channel and task threads, atomic task claiming, candidate-bound handoff and human
review, and explicitly confirmed teammate notes. A single v1 root Run owns each
work item; coding/review/rework use fresh depth-one child sessions and the same
root budget. The original one-child case stays as a regression baseline.

The host still uses EvoAgentX single-turn decisions, brokered file/Python tools,
private Docker execution, independent checks, and evidence-linked Markdown
handoffs. Complete that backend before connecting the small workbench. Fakes
drive repeatable checks; live calls remain explicitly configured DeepSeek/HKGAI.

Only a bounded local mixed channel and owner-confirmed notes move into this
delivery. General peer negotiation, grandchildren, autonomous memory/skills,
cloud/remote daemons, arbitrary external runtimes, reminders, web/Git writes,
production approvals, and offline evolution remain deferred. The supplied
`raft.md` is design input; its installer and daemon commands are not setup steps.
The addendum records its hash and the adopted/deferred feature mapping.

Freeze all existing Week 1 files and semantics. Implement new workspace records
and mapping in additive modules/tables, using a new `python -m macp.workspace`
entry point; do not alter existing v1 IDs, migrations, policy, CLI, or tests.
The extension has its own schema/version, but it does not replace contracts v1.
If a gap requires changing the baseline, record it and defer that behavior under
this scope instead of silently weakening a constraint. Week 1 gaps remain visible.

Unless prefixed with `src/macp/`, planned module paths below are relative to
`src/macp/`; test and documentation paths are relative to the repository root.
Use the v1.1 layout: `storage/`, `messaging/outbox.py`, `telemetry/`, and
`evaluation/scoring.py`, and `memory/experience.py`. The technical plan and
research report use these same boundaries. Add modules when their implementation
is needed, rather than creating empty scaffolding.

## Ownership and Hermes Adaptation Map

| Member | Primary ownership under `src/macp/` | Required cross-team inputs |
| --- | --- | --- |
| A - runtime and integration | Shared `contracts/`; `runtime/`; `storage/`; `messaging/broker.py` and `outbox.py`; `policy/grants.py`; artifact identity/publication; CLI wiring | B's worker decisions; C's resource-policy review and tool evidence; D's acceptance verdict |
| B - EvoAgentX and model adapter | `adapters/`; `agents/`; `messaging/context.py`; model-produced handoff assembly; later `memory/` behavior | A's contracts, authorized inputs and budget reservation; C's tool schemas/results; D's scoring contract |
| C - tools and isolation | `tools/`; `sandbox/`; resource-scope enforcement and execution cleanup | A's grant, operation ID and current generation; B's schema needs; D's fixture/output requirements |
| D - evaluation, observability and CI | `telemetry/`; `evaluation/`; fixture registry; integration/acceptance harness and CI | A's state/events; B's provider attempt/usage records; C's captured test results |

One member owns each implementation module. A owns shared schema changes; C reviews
permission/workspace boundaries; D reviews success claims and metrics. B produces
the coordinator's narrative, D's trusted evaluator determines acceptance, and A's
engine applies the resulting state transition.

| Pattern | Hermes source and reusable mechanism | MACP adaptation and accountable owner | Timing |
| --- | --- | --- | --- |
| R01 - tool registry | [ToolRegistry.register/get_definitions/dispatch][hermes-registry] separate schemas, availability and handlers | C: `tools/registry.py`, `broker.py`, `result.py`; retain EvoAgentX schemas where useful and require current grant/resource checks before every dispatch. A reviews the contract. | Weeks 1-2 |
| R02 - child isolation | [Child construction][hermes-child] and [toolset narrowing][hermes-toolsets] give children separate agent state and bounded capabilities | A: `runtime/delegation.py`, `budget.py`, `policy/grants.py`; B: `agents/registry.py`, `messaging/context.py`; C supplies private workspaces. Reserve child spend from the root ledger. | Weeks 1-2; cancel races in Week 3 |
| R03 - output contract | [Output schema validation and one correction][hermes-schema] make invalid output recoverable within a bound | B: `agents/turn_action.py`, `runner.py`, approved-provider adapter; A owns `contracts/decisions.py` and schedules any correction as a separate persisted turn. Strict validation must not repair authority fields. | Schema in Week 1; runner in Week 2; correction in Week 3 |
| R04 - durable completion | [Persisted completion, delivery claims and owner-exit recovery][hermes-async] retain results across delivery interruptions | A: `storage/sqlite_store.py`, `messaging/outbox.py`, `runtime/recovery.py`; D owns fault-injection acceptance. Treat missing terminal evidence as an uncertain outcome requiring reconciliation. | Persistence in Weeks 1-2; restart/claims in Week 3 |
| R05 - structured handoff | [Child result construction][hermes-results] reports exit reason, duration, tool trace and usage | A defines `contracts/handoff.py`; B assembles the handoff; C supplies observed results; D implements telemetry and trusted `evaluation/scoring.py`. Useful text alone does not establish success. | Contract in Week 1; end-to-end handoff in Week 2; release checks in Week 3 |
| R09 - progressive skill loading | [skills_list/skill_view][hermes-skills] expose a compact catalog before loading a selected procedure | B leads a later `memory/skills.py` and versioned Markdown catalog; A provides persistence/version references, C reviews read-only access, D measures loading and outcome effects. | After Week 3, M7 |
| R08 - layered memory | [Bounded curated notes][hermes-memory] and [session search][hermes-search] separate selected knowledge from full history | B leads `memory/experience.py`, `retrieval.py`; A owns SQLite persistence; C reviews scope enforcement; D owns frozen-snapshot memory ablations. | After Week 3, M7 |

Do not inherit Hermes's role-granted delegation exceptions, implicit MCP toolset
inheritance, fresh per-child total budgets, permissive validation fallback, or
completion-as-success semantics. Reuse the mechanisms through MACP's stricter
contracts. Preserve license/source attribution if implementation code is later
ported; this revision contains assignments and source references only.

## Shared Contracts and Handoffs

Freeze these interfaces before connecting the workstreams. The original plan's
November 4 contract-freeze checkpoint is not assumed met by this document. If the
team already froze a version, record any breaking change in an ADR with migration
and contract-test updates; otherwise record the missed checkpoint and the recovery
plan against the November 8 gate.

| Interface | Minimum contents and behavior | Producer -> consumer |
| --- | --- | --- |
| Child assignment | Profile/version, objective, acceptance criteria, authorized input artifact IDs, requested operations/resources, budget allocation and deadline. The host binds run/parent/task/session/grant IDs and generation; model-supplied identity is not authority. | A -> B and C |
| Turn decision | One discriminated `kind` plus its allowed arguments; reject extra fields, invalid IDs and unknown operations. Each Action makes one logical model request, with no internal tool loop or hidden correction call. | B -> A -> C when a tool is requested |
| Tool result | `operation_id`, `ok`, `error_code`, `stdout`, `stderr`, `exit_code`, `timed_out`, `duration_ms`, `artifact_ids`, `safe_summary`; unavailable fields remain null/empty. Infrastructure failure also updates durable recovery state. | C -> A, B and D |
| Handoff | Task/attempt/generation, artifact IDs/hashes, base snapshot, changed files, check operation IDs and observed results, unresolved issues, worker exit reason and proposed next action. The host verifies references and scope. | B + C evidence -> A's publication path -> D's evaluator |
| Completion delivery | Stable event/operation identity, originating attempt/generation, persisted payload, pending/claimed/delivered status, claim lease and consumption receipt. Commit before notifying; deduplicate consumption. | A's outbox -> parent context and D's trace |
| Usage and acceptance | Run/task/attempt/agent/request IDs, elapsed time, request attempts, provider usage when supplied, estimate provenance, root/child reservations, and trusted acceptance verdict. A worker exit reason and a task outcome are separate fields. | A/B/C -> D; D's verdict -> A |

Effective child authority is the intersection of parent delegable authority,
requested scope, profile maximum and current policy. A child has its own mutable
Agent/context/workspace; receiving an artifact or skill grants no new authority.
Waiting parents release model slots. The same root budget covers parent, child,
transport retries and decision corrections.

The host sets `succeeded` only after trusted checks accept the result. A model's
final answer, a worker's `completed` flag, or a claimed test pass is insufficient.
Partial artifacts remain available with explicit exit/validation status.

## Verification Rules for All Cards

Commands below assume the repository root, Python 3.11 and the required development
dependencies. Named runtime test modules are future deliverables, not tests already
present or passing. Record the final path if implementation naming changes. A
missing test, zero selected cases, or a skipped required case cannot satisfy a gate.

The default pytest configuration excludes `sandbox` and `live`. Mark actual Docker
checks `sandbox` and select them explicitly with `-m sandbox`; keep deterministic
fake checks unmarked. Mark real-provider checks `live`, run them separately with
explicit approved-provider configuration, and never treat fake responses as live
verification. Missing prerequisites mean **not run**; an executed assertion failure
means **fail**, not not-run. Neither passes the corresponding gate.

## Week 1: Contracts and Risk Checks (2026-11-02 to 2026-11-08)

### Member A: Runtime and Integration

- Deliver an ADR identifying the actual checkout, baseline commit and MVP scope;
  versioned Task, Attempt, AgentSession, Grant, Message, Artifact, TurnDecision and
  handoff contracts; and minimal SQLite initialization/migrations. Include stable
  operation identity, generation, parent linkage and completion-delivery fields.
- Define the transaction boundary for task transition, event, budget reservation
  and outbox work. Duplicate `client_request_id` values return the same run/task;
  reuse of an operation ID with different arguments is rejected. Reject illegal
  transitions, unknown fields and invalid IDs. Confirm package imports and CLI help.
- Deliver the grant-intersection and root-budget interfaces to B/C. B must be able
  to use a fake assignment without waiting for the scheduler; D must receive the
  event and acceptance-state schemas before building summaries.
- Verify: `python -m pytest -q tests/macp/unit/test_contracts.py tests/macp/unit/test_store.py tests/macp/unit/test_idempotency.py`; `python -m macp --help`.
- Record ADR, schema version, baseline commit, transaction tests, interface examples,
  command exit codes and CI link in `docs/acceptance/week-01.md`.

### Member B: EvoAgentX and Model Adapter

- Deliver a deterministic fake provider, pinned Agent/Action/BaseLLM integration
  check and strict TurnDecision parser. Use A's contracts rather than defining a
  second decision schema inside the adapter. Define the typed validation failure
  that A can use for a later correction turn.
- Accept valid decisions; reject missing/extra fields, unknown tools or recipients,
  invalid IDs and enums. Missing validation dependencies stop dispatch. Disable
  inherited automatic repair of security-sensitive fields. Prove one Action makes
  one logical model request with no credentials or network access in fake tests.
- Define a minimal context projection with objective, authorized inputs, profile
  version and recent observations. Record prompt/profile/schema versions. The
  child receives a fresh mutable context rather than the parent's private history.
- Verify: `python -m pytest -q tests/macp/unit/test_provider_adapter.py tests/macp/unit/test_turn_action.py`.
- Retain fixed fake responses, request counts, invalid-decision results and pinned
  interface checks. Record any upstream incompatibility and impact in an ADR.

### Member C: Tools and Isolation

- Deliver the tool registry/broker contract: schema, handler, availability probe,
  argument validation, allowed operation/resource scopes and bounded ToolResult.
  Availability is not authorization; even an advertised tool is checked at dispatch.
- Deliver a Docker feasibility record, image-build plan, private-workspace path
  policy, CPU/memory/PID/time/output/workspace limits and a short threat model.
  Keep required isolation from plan section 12.2; worktrees do not replace it.
- Authorized workspace paths pass; traversal, links/junction escapes and forbidden
  resources fail. Reject missing required isolation rather than falling back to
  host execution. Record Docker client/server availability and unresolved controls.
- Verify: `python -m pytest -q tests/macp/unit/test_path_policy.py tests/macp/unit/test_tool_registry.py`.
  Capture Docker version with `python -c "import subprocess; raise SystemExit(subprocess.call(['docker', 'version']))"`.
- Retain the threat model, schema/result examples for B/D, allowlist, environment,
  negative tests and feasibility decision. Unavailable Docker remains unverified.

### Member D: Evaluation, Observability, and CI

- Deliver at least two fixed Python repair fixtures with objectives, initial files,
  public tests and independent expected outcomes; reuse contract/package/CLI CI;
  publish metric definitions and the acceptance-verdict contract before the pilot.
- Correct solutions pass and intentionally incorrect solutions fail. A successful
  summary with a failing test must fail acceptance. Distinguish worker exit reason,
  schema validity, trusted task outcome and partial artifacts in the trace schema.
- Define elapsed-time, model-attempt, tool-exit and root-budget accounting. Unknown
  provider tokens/cost stay unavailable; estimates require a source/method. CI uses
  Python 3.11 and keeps deterministic, sandbox and live evidence separate.
- Verify: `python -m pytest -q tests/macp/unit/test_fixture_registry.py tests/macp/unit/test_packaging.py tests/macp/unit/test_acceptance_scoring.py`.
- Retain fixture hashes, scoring rules, metric/event examples, CI link and the
  observed failure of an intentionally incorrect solution.

## Week 2: Workspace-to-Execution Slice (2026-11-09 to 2026-11-15)

This amendment starts on November 12; earlier dates do not imply completed work.
Record the baseline and interface decisions by November 13, then demonstrate the
backend-first Coder path by November 15. Reviewer execution and notes are Week 3.
New module and test names below are deliverables, not assertions that files exist.

### Member A: Runtime and Integration

- Record baseline hashes and create extension schemas in `workspace/models.py`
  and `store.py`: members, teammates, channels/threads/messages, work items,
  assignments, execution bindings, commands, and projection receipts. Use additive
  `collab_*` tables and a separate migration ledger; preserve v1 files and tables.
- Implement `workspace/bridge.py` and the remaining runtime intake/dispatch.
  Atomically claim a work item by revision, persist intent, admit v1 work with a
  stable intake key, then reconcile the binding before dispatch. Follow the
  addendum's explicit transaction boundary; do not claim cross-store atomicity.
- A stable teammate maps to fresh v1 Agent/Session IDs per assignment. Plain chat
  exists without a Run. The Coder path creates one root and one child, with current
  grants, one root budget, isolated context, and maximum depth one. Persist child
  completion before waking the parent; waiting parents release model slots.
- Own `workspace/service.py` and `__main__.py`: authenticated loopback controls,
  per-member identity, typed claim/post/submit/cancel inputs, and authorized event
  DTOs for D. Serialize writes and retain the single-host lock. No second scheduler.
- Verify: `python -m pytest -q tests/macp/unit/test_workspace_contracts.py tests/macp/unit/test_workspace_claims.py tests/macp/integration/test_workspace_bridge.py tests/macp/integration/test_parent_child_flow.py`.
- Evidence: RFT-01 through RFT-05; baseline comparison, duplicate-claim rejection,
  stable intake/binding IDs, fresh sessions, denied scope, same-root reservations,
  concurrency-one trace, message receipts, API examples, and pending completions.

### Member B: EvoAgentX and Model Adapter

- Add teammate/profile mapping and a `workspace/context_adapter.py` wrapper around
  the frozen context/worker interfaces. Complete the single-turn runner in new
  modules. Register Coder and Reviewer identities; implement only Coder execution
  for this gate. A role description or mention supplies no authority.
- Project the objective, authorized thread revision, selected inputs, and tool
  results into a fresh session. Keep original workspace-message IDs as provenance
  in the extension mapping; only host-resolved v1 IDs enter v1 decisions. Test two
  work items using the same teammate without sharing mutable context or grants.
- Use existing enabled decision kinds and C's strict schemas. Assemble the handoff
  with candidate hashes, base snapshot, changed files, observed check operations,
  exit reason, and unresolved issues. The host handles tools and accepted status.
- Supply a deterministic Coder transcript for the existing repair fixture and
  typed failure cases. Report every provider attempt, timing, and available usage;
  retain full evidence outside bounded prompt previews.
- Verify: `python -m pytest -q tests/macp/unit/test_teammate_bindings.py tests/macp/unit/test_workspace_context.py tests/macp/integration/test_fake_provider_run.py`.
- Evidence: RFT-02/RFT-05; legal v1 decisions, teammate-to-session mapping, prompt
  versions, thread input revisions, denied context reads, and check-linked handoffs.

### Member C: Tools and Isolation

- Implement registry-backed file/Python tools and a mandatory broker. Validate
  arguments, operation identity, current grant, resource scope, generation and
  deadline before the handler runs. Bound errors/output and preserve typed failure
  categories; a handler failure must not crash an unrelated task.
- Implement private durable snapshots and isolated Docker jobs with non-root user,
  read-only root, bounded workspace tmpfs, disabled network, resource/time/output
  limits and cleanup. Safely export accepted files before destroying tmpfs. No
  writable host source mount or Docker socket is exposed to generated code.
- Authorized operations pass; unknown tools, malformed arguments, forbidden paths
  and stale generations cannot execute. Results capture separate streams, exit
  code, duration, timeout and artifact IDs. Reject execution when required controls
  are unavailable; do not accept a silent shared-workspace fallback.
- Verify broker logic with `python -m pytest -q tests/macp/integration/test_tool_broker.py`.
  Verify real isolation separately with `python -m pytest -q -m sandbox tests/macp/integration/test_workspace_isolation.py`.
- Retain image digest/configuration, allow/deny evidence, handler-error results,
  timeout/cleanup logs and actual sandbox test counts. Report unavailable checks
  as not run and executed failures as fail.
- Review the new workspace/API scope checks with A. A team membership, file link,
  or human clarification cannot expose host credentials, another workspace, or
  hidden tests. Transfer candidate snapshots by authorized reference; the source
  note's local CLI/daemon access does not relax the required Docker boundary.
- Evidence: RFT-03/RFT-05; original isolation requirements remain mandatory.

### Member D: Evaluation, Observability, and CI

- Own `workspace/views.py` and a small thread/task-list view over A's API after
  RFT-05 backend behavior passes. Show two teammates, authenticated sender, task
  owner, actual execution status, candidate/check references, and typed failures.
  Use polling with a sequence cursor; no separate frontend service is required.
- Keep trusted scoring and telemetry outside model/UI control. Extend traces with
  workspace/work-item/thread IDs and claim/input revisions while retaining every
  v1 run/task/attempt/agent/operation ID, retry, failure, and unknown usage value.
- Add cases for ordinary chat with no Run, two authenticated humans in a thread,
  duplicate task submission, forged sender, denied membership, model/tool failure,
  and useful prose with missing/failing test evidence. C supplies actual Docker
  observations; fake tools cannot establish isolated execution.
- Verify: `python -m pytest -q tests/macp/integration`; run implemented workspace
  view checks with `python -m pytest -q tests/macp/e2e/test_workspace_views.py`.
  Review C's explicit `-m sandbox` evidence separately.
- Evidence: RFT-03/RFT-05; event-to-view records, a small visible workbench capture,
  failure traces, fixture hashes, CI output, and new `docs/acceptance/week-02.md`.
  Never replace the Week 1 record or treat a screenshot as proof of execution.

## Week 3: Review, Continuity, and Release Evidence (2026-11-16 to 2026-11-22)

Complete Coder-to-Reviewer handoff, bounded rework, human review, and minimal notes
on November 16-18; inject failures on November 19-20; reproduce and report on
November 21-22. Carry unmet Week 2 gates explicitly instead of calling them passed.

### Member A: Runtime and Integration

- Complete the fixed pipeline under one root: bind a Reviewer child before a
  handoff targets it, release it only when candidate/check references are durable,
  and allow at most one fresh coding/review revision pair. Keep children at depth
  one; do not mutate a Task's frozen assignee/grant or reset budget at handoff.
- Add input-revision acknowledgement, delivery review tied to candidate hashes,
  and status/resume/export controls through the additive workspace entry point.
  Current trusted checks and authorized human acceptance determine delivery Done;
  worker text, a board click without valid references, or a clarification cannot.
- Reconcile extension-claim-before-intake, v1-intake-before-binding, and completion-
  before-projection crashes, in addition to original runtime outbox/receipt cases.
  Competing consumers produce one accepted state effect. Recheck authority before
  dispatch and projection; unresolved outcomes block unsafe replacement work.
- Implement cancellation fencing, late-child stop propagation, and cleanup-aware
  closure. A cancelled run never reopens on a chat message. Restart must restore
  persistent teammate identity, thread history, current ownership, and pending
  commands without restoring arbitrary process stacks or promising exactly-once IO.
- Verify: `python -m pytest -q tests/macp/integration/test_workspace_recovery.py tests/macp/integration/test_restart_recovery.py tests/macp/integration/test_cancel_fencing.py tests/macp/unit/test_completion_delivery.py`.
- Evidence: RFT-06/RFT-07/RFT-09/RFT-10; crash points, intake keys, claim/input
  revisions, task generations, receipts, late-result denials, and recovery limits.

### Member B: EvoAgentX and Model Adapter

- Implement Reviewer behavior and evidence-citing coordinator synthesis through
  existing handoff/report decisions. Supply bounded findings and candidate IDs;
  do not copy Coder's private context, grant, or mutable workspace. A review request
  for changes produces the one permitted revision pair within the same root budget.
- Consume authorized human corrections at the next eligible turn and record the
  input revision. Add `workspace/notes.py` for short human-confirmed teammate notes,
  version/hash snapshots, edits/withdrawal, and per-teammate scope. Demonstrate the
  same teammate using a confirmed note in a new session after restart. M7 learned
  experience and skills remain out of scope.
- Implement bounded error/retry mapping. An invalid decision gets at most one
  separate persisted correction turn; every request and transport retry is counted.
  Do not modify the existing Action or repair authority/recipient/tool fields.
- Verify: `python -m pytest -q tests/macp/integration/test_handoff_review.py tests/macp/unit/test_retry_policy.py tests/macp/unit/test_teammate_notes.py tests/macp/integration/test_workspace_corrections.py`.
  With valid credentials, separately run an implemented DeepSeek/HKGAI live smoke
  with `-m live`; otherwise report live verification not run.
- Evidence: RFT-06/RFT-07/RFT-08; candidate/note hashes, source references, scope
  denials, input acknowledgement, root spend, failed/partial outcomes, and distinct
  fake/live request-tool-result evidence. Review prose is not a trusted verdict.

### Member C: Tools and Isolation

- Harden malformed-input handling, workspace escape denial, output/workspace quotas,
  timeout and cancellation cleanup, and process-tree/container termination. Check
  that interrupted jobs cannot publish uncommitted or stale workspace snapshots.
- No execution process remains after timeout/cancellation cleanup. Generated code
  cannot access another agent's workspace, control-plane storage, credentials or
  evaluator-private files. Malformed input returns typed errors without leaking
  host contents. Record the container policy actually enforced.
- Verify: `python -m pytest -q -m sandbox tests/macp/integration/test_tool_timeout.py tests/macp/integration/test_tool_cancellation.py tests/macp/integration/test_workspace_escape.py tests/macp/integration/test_workspace_quota.py`.
- Retain cleanup/termination records, actual quota exhaustion, network/path denials,
  stale-snapshot rejection and isolation limitations. D must receive executed case
  counts and pass/fail/not-run status, not just a successful test command exit.
- Verify immutable candidate transfer to Reviewer, inert note/Markdown reads, and
  scope checks for workspace downloads. A UI correction or delivery acceptance
  cannot enable external writes or expose local CLI credentials. Add focused
  `tests/macp/integration/test_workspace_artifact_scope.py` cases.
- Evidence: RFT-06/RFT-08/RFT-10; notes do not replace workspace isolation and
  cancellation must stop actual tools, not merely change a task-card label.

### Member D: Evaluation, Observability, and CI

- Complete the small workbench: thread, roster, task board/list, current stage,
  artifacts/checks, human correction, cancel, and candidate-bound delivery review.
  Reconnect must backfill missed events. UI and CLI read the same persisted facts;
  untrusted text cannot execute code or impersonate an authenticated action.
- Deliver a descriptive single-agent versus fixed Coder-Reviewer pilot on the
  same fixtures, model, tools, sandbox, trusted checks, and total root budget.
  Freeze note snapshots empty/fixed. Include coordinator, review, rework, failures,
  and retries in costs. Do not claim the experiment isolates dynamic collaboration,
  memory, or UI benefits. Fake runs establish mechanics, not model performance.
- Review A/B/C raw evidence for all RFT gates and unchanged Week 1 behavior. Report
  every work-item/run ID, configuration, budget, candidate, actual outcome, timing,
  usage provenance, intervention, and failure. Missing usage is not zero cost.
- Verify: `python -m pytest -q tests/macp`; separately select actual Docker cases
  with `python -m pytest -q -m sandbox tests/macp/integration`. Exercise the real
  browser-to-host flow and capture its visible result. Run an implemented clean
  setup demo with `python -m macp.workspace demo --provider fake`.
- Evidence: RFT-01/RFT-06/RFT-11/RFT-12; every raw run, UI interaction results,
  pass/fail/not-run checklist, reproduction commands, final Markdown report, and
  `docs/acceptance/week-03.md`. Keep real-provider and Docker acceptance separate.

## Weekly Integration Gates

| Gate | Required evidence | Integration responsibility |
| --- | --- | --- |
| Week 1 - November 8 | Versioned contracts and SQLite tests; fake one-turn adapter; registry/path policy and Docker feasibility decision; fixed fixture with independent scoring | A integrates the contracts; B/C/D supply executable checks and interface examples. A failed feasibility decision is documented and the gate adjusted explicitly. |
| Week 2 - November 15 | RFT-01 through RFT-05: frozen baseline, persistent teammate/fresh sessions, authenticated channel/thread, one atomic claim, one Run/root/Coder path, actual isolated test and evidence projection; small thread/task view follows the backend | A owns bridge/API/runtime; B owns legal worker/context/handoff; C owns real tools/isolation; D owns views and evidence integration. A fake tool proves orchestration only. |
| Week 3 - November 22 | RFT-01 through RFT-12: Reviewer and bounded rework share the root budget; input/notes are versioned; delivery binds checked evidence; bridge/runtime restart and cancel races are resolved; workbench/CLI agree; pilot reports all outcomes | D assembles the release checklist and minimal UI; A owns API/control and recovery; B/C supply behavior and raw evidence. Missing required checks remain not run, not accepted. |

Integrate at least twice per week. A freezes shared contracts; review boundary
changes with C and metric/acceptance changes with D. If a gate slips, reduce optional
retry polish or pilot breadth before weakening permission, timeout or evidence
checks. Defer visual polish, extra channels, Ops-Agent, reminders, connectors,
and remote deployment first. Explicitly record a schedule revision if the required
slice cannot fit. M7 skills/learned memory are not catch-up work; the small confirmed
note feature is bounded by the addendum and does not claim those milestones.

## After the MVP: Assigned Skills and Memory Work

These assignments are scheduled after the Week 3 gate and belong to M7/later work.
They do not have an implied November 22 delivery deadline. Record a separate
scope/schedule decision before implementation begins.

### Progressive Skill Loading (R09)

- **Lead B:** add a read-only `memory/skills.py` interface and versioned Markdown
  catalog, initially containing repository repair, test-failure diagnosis and
  reviewer-handoff procedures. Show ID/name/description first; load only the selected
  skill body and record its version/hash in the run.
- **A:** provide stable version references and persistence through the shared store.
  **C:** enforce catalog path/scope checks and inert reads. **D:** evaluate catalog
  versus full-loading context size and task outcomes under the same budget.
- Reading a skill must not run embedded shell, install packages, load executable
  plugins or widen grants. All requested actions still pass through the broker.
- Accept when unused bodies stay out of the prompt, the exact selected version is
  reproducible, unauthorized reads fail, and missing/pruned instructions require
  reload before dependent actions. Add `test_skill_catalog.py` and
  `test_skill_loading.py` when this work starts. Automatic skill creation/promotion
  is a later verified workflow, not part of the first read-only catalog.

### Layered Experience Memory (R08)

- **Lead B:** implement `memory/experience.py` and `retrieval.py` for factual outcome,
  failure category, repair proposal, evidence references, verification state, source
  run and split tags. Project only a bounded verified selection into new sessions;
  full operational history stays in SQLite.
- **A:** own schema/migrations, immutable provenance and memory snapshot identity.
  **C:** review owner/project/profile/split enforcement on every query. **D:** run
  memory-off/on comparisons with collaboration, fixtures, provider, tools and root
  budget fixed; freeze memory snapshots before held-out evaluation.
- Begin with structured filters and SQLite text search, with a tested fallback
  when FTS is unavailable. Do not assume an approved embedding endpoint exists.
  A model-supplied profile name cannot grant access to private history.
- Accept when relevant verified experience is retrieved with IDs/provenance, private
  and held-out content is excluded, and every run records its initial snapshot.
  Add `test_memory_scope.py`, `test_memory_retrieval.py` and
  `test_heldout_memory_isolation.py` when this work starts. A factual outcome is
  recorded even on failure/cancel; optional model reflection must fit a reserved
  budget and cannot make new calls after cancellation.

Model-assisted context compression and automatic experience-to-skill promotion
remain later work requiring measured need, provenance and validation. They must
not be hidden inside the MVP adapter or counted as delivered memory features.

## Evidence Archive and Document Verification

Record weekly outcomes in `docs/acceptance/week-01.md`, `week-02.md`, and
`week-03.md` when the acceptance artifacts are implemented. Each card records owner,
source/contract version, exact command and environment, exit code, selected/passed/
failed/skipped counts, run IDs, artifact/test-operation IDs and unresolved issues.
Store raw runs in `.macp/runs/<run-id>/` or the agreed equivalent; exclude credentials
and private transcripts from commits. Human-facing reports use Markdown/TXT;
structured internal traces may use JSON/SQLite as allowed by the implementation plan.

The document/provenance check available in the current starter is:

```cmd
python scripts/check_project_artifacts.py
```

This check covers English artifacts, recorded source hashes and starter
configuration. Passing it does not complete any future runtime card. No Hermes
or Raft runtime, live-provider integration, sandbox execution or performance
improvement is claimed by this planning revision.

## Revision and Source Record

| Revision | Record |
| --- | --- |
| Previous cards | English translation of the additional acceptance-card section supplied with the team's duty plan; the original private backup and original hash remain recorded. |
| v1.2 - 2026-11-06 | Integrates seven Hermes patterns into explicit module ownership, shared handoffs, weekly deliverables and acceptance; assigns post-MVP skills/memory; clarifies sandbox marker selection, failure reporting and the v1.1 `export` command. |
| v1.3 - 2026-11-12 | Adapts the supplied `raft.md` into additive workspace, teammate, claim, handoff, human-review, and confirmed-note work for Weeks 2-3. Preserves Week 1 text/code/contracts/tests/evidence and M7 scope; adds explicit bridge recovery, minimal UI ownership, and RFT acceptance gates. Source hash and adopted/deferred requirements are in the linked amendment. |

The full [implementation plan](multi_agent_collaborative_platform_implementation_plan_v1.1.md)
and [Hermes research report](research/hermes_agent_reuse_en.md) retain the architecture
and detailed reuse analysis. This file refines team execution rather than replacing
the architecture plan. New copied implementation must identify its source, exact
commit/symbol and applicable license in the reuse ledger; no source port is made
by this document update.

[hermes-registry]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/registry.py#L735
[hermes-child]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool.py#L293
[hermes-toolsets]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool_toolsets.py#L77
[hermes-schema]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegation_output_schema.py#L19
[hermes-async]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/async_delegation.py#L175
[hermes-results]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool_child_run.py#L618
[hermes-skills]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/skills_tool.py#L290
[hermes-memory]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/memory_tool_store.py#L1
[hermes-search]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/session_search_tool.py#L434
