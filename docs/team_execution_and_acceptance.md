# Team Execution and Acceptance Cards - v1.2

**Updated:** 2026-11-06 (Asia/Shanghai). **Status:** implementation assignments;
runtime work is not claimed complete. This is the current version at the existing
document path, superseding the earlier acceptance-card text.

This revision integrates seven concrete Hermes design patterns into the team's
assignments. The architecture, four workstreams, and November 2-22 delivery window
remain governed by [implementation plan v1.1](multi_agent_collaborative_platform_implementation_plan_v1.1.md#19-three-week-mvp-execution-and-team-ownership).
The [Hermes research report](research/hermes_agent_reuse_en.md) provides the detailed
analysis. Its recommendation IDs are retained below; source references are pinned
to Hermes commit `71736c9f32597bbca9d89cede5aa136e55946b2f`.

## Delivery Scope and Version Changes

The MVP is a CLI coding-task flow: persist a task, delegate to one child at maximum
depth one, make validated single-turn decisions through EvoAgentX, execute brokered
file/Python tools in a private Docker workspace, and return a Markdown handoff
backed by actual tests. A deterministic fake provider drives repeatable checks;
live calls use only configured DeepSeek/HKGAI endpoints.

This revision adds concrete ownership and acceptance details for tool registration,
child context/authority, decision correction, durable completion delivery, and
structured handoffs. Skills and layered memory receive explicit later assignments,
after the Week 3 gate. Grandchildren, peer negotiation, mixed human-agent groups,
web/Git integration, broad approval workflows, and offline evolution remain outside
the three-week commitment. Hermes is a source reference, not another installed
orchestrator. Existing starter packaging and CI are reused and verified.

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

## Week 2: End-to-End Vertical Slice (2026-11-09 to 2026-11-15)

### Member A: Runtime and Integration

- Implement durable intake, dispatch and one-level delegation. Atomically create
  the child task/session, grant, budget reservation, event and launch-outbox work.
  Revalidate current authority and deadline before executing the persisted command.
- Persist the child's structured result and pending completion event before waking
  the parent. Add stable message consumption identity; in-memory queues are wakeup
  hints. Keep the full restart/claim-race acceptance in Week 3.
- A fake-worker run produces one root and one child. Duplicate intake/commands do
  not duplicate tasks/effects. Wider child grants, excess depth and over-allocation
  are denied. Waiting parents release model slots so the child can run even with
  concurrency one. The parent receives only authorized handoff references.
- Verify: `python -m pytest -q tests/macp/integration/test_parent_child_flow.py tests/macp/unit/test_idempotency.py tests/macp/unit/test_delegation_policy.py`.
- Retain root/child IDs, grants, reservation reconciliation, pending-delivery rows,
  denial events, concurrency-one trace and CI output.

### Member B: EvoAgentX and Model Adapter

- Implement the single-turn runner, per-session EvoAgentX instances, bounded context
  projection and child handoff assembly. Use A's operation identity and C's registry
  schemas; tool execution is returned to the host rather than performed privately.
- A fake provider drives the fixture through the CLI. Every decision is validated.
  Child contexts contain only authorized task data. Preserve full captured evidence
  outside the prompt; long output can use a bounded preview and artifact reference.
- Populate the handoff with artifact hashes, base snapshot, changed files, actual
  check operation IDs/results, exit reason and unresolved issues. Report provider
  attempts/timing and available usage to D; unavailable usage is not fabricated.
- Verify: `python -m pytest -q tests/macp/integration/test_fake_provider_run.py tests/macp/unit/test_context_projection.py tests/macp/unit/test_handoff_contract.py`.
- Retain CLI output, prompt/profile/schema versions, request counts, context-denial
  cases, structured handoffs and links to the corresponding tool evidence.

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

### Member D: Evaluation, Observability, and CI

- Implement end-to-end cases for success, model/tool failure, denied access, missing
  credentials and unsupported usage. Add cases where a child returns useful text
  after budget exhaustion or claims tests passed without valid check references.
- Trace run/task/attempt/agent/operation IDs through fixture, model decision,
  brokered test, immutable artifact, trusted acceptance and final Markdown handoff.
  Only the evaluator's evidence-based verdict can support the engine's success state.
- Summaries retain exit reason, validation outcome, time, requests, tool exit code,
  usage provenance and failures. An unavailable token/cost value is not a zero-cost
  result. A failed child does not disappear from the run record.
- Verify: `python -m pytest -q tests/macp/integration` for deterministic cases; review
  C's explicitly selected sandbox results as separate Week 2 gate evidence.
- Retain machine-readable internal summaries, human-facing Markdown handoffs, all
  failure traces and CI outputs, attributable to run IDs and fixture hashes.

## Week 3: Recovery and Release Evidence (2026-11-16 to 2026-11-22)

### Member A: Runtime and Integration

- Implement restart reconciliation, leased completion-delivery claims, consumption
  receipts, cancellation generation fencing and late-child stop propagation. Expose
  `status`/`resume` and the plan's `export` command for Markdown reporting; document
  recovery boundaries and unsupported cases.
- Exercise a crash after task/outbox commit but before dispatch, and a crash after
  completion persistence but before delivery. Competing consumers produce one
  accepted consumption; an expired claim can be reclaimed safely. Durable results
  can be redelivered without duplicating the parent's state transition.
- Classify unfinished attempts without terminal evidence as interrupted/uncertain
  and reconcile recorded jobs/results before retrying. This does not promise an
  arbitrary running process can be resumed or every external effect is exactly-once.
- A child attached during/after parent cancellation cannot start new authorized
  work. Old-generation results cannot publish artifacts or complete cancelled tasks.
  Repeated resume commands are idempotent; cancelled terminal tasks are not reopened.
- Verify: `python -m pytest -q tests/macp/integration/test_restart_recovery.py tests/macp/integration/test_cancel_fencing.py tests/macp/unit/test_completion_delivery.py`.
- Retain fault-injection points, before/after IDs/generations, claim/receipt records,
  late-result denials, CLI output and known limitations.

### Member B: EvoAgentX and Model Adapter

- Implement bounded error/retry mapping and an evidence-citing coordinator review
  turn. For invalid output, return a typed error to A; at most one correction is a
  new persisted, budgeted turn carrying validation feedback. Do not call the model
  twice inside one Action. Transport retries are separately bounded and counted.
- Invalid tools, recipients and authority fields are never fuzzy-matched or silently
  repaired. Repeated invalid output ends with a recorded reason. Every request,
  including a correction or failure, consumes the root budget and obeys cancellation.
- The coordinator cites C's actual test results and D's verdict. A summary does not
  convert budget exhaustion, schema failure or failed acceptance into success.
- Verify: `python -m pytest -q tests/macp/unit/test_retry_policy.py tests/macp/integration/test_handoff_review.py`.
  With valid credentials, separately run the implemented live smoke with explicit
  DeepSeek/HKGAI configuration and `-m live`; otherwise mark live verification not run.
- Retain correction counts, request/usage records, exhaustion traces, evidence
  citations and clearly separated fake/live request-tool-result round-trip evidence.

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

### Member D: Evaluation, Observability, and CI

- Deliver a descriptive single-agent versus parent-child fixed-fixture pilot,
  clean-environment reproduction steps and final acceptance report. Freeze model,
  tools, fixtures, evaluator, sandbox and total root budget across the two modes.
- Include descendants, failures and retries in request/usage accounting. Report
  every run ID, provider/model, configuration, budget, exit/acceptance outcome and
  intervention. Failures count in the denominator; classify interrupted/cancelled
  runs explicitly. Do not claim statistical significance from the small pilot.
- Review A's restart/cancel/duplicate-delivery evidence, B's bounded correction
  and fake/live labels, and C's actual sandbox results. A `completed` summary with
  failing tests or missing evidence must not improve the success metric.
- Verify the offline suite with `python -m pytest -q tests/macp`; run real Docker
  cases separately with `python -m pytest -q -m sandbox tests/macp/integration`.
  Follow the implemented clean-environment fake-provider demo in `docs/acceptance/`.
- Retain every run record, raw trace, pass/fail/not-run checklist, reproduction
  command and final Markdown report. Live verification remains a separate result.

## Weekly Integration Gates

| Gate | Required evidence | Integration responsibility |
| --- | --- | --- |
| Week 1 - November 8 | Versioned contracts and SQLite tests; fake one-turn adapter; registry/path policy and Docker feasibility decision; fixed fixture with independent scoring | A integrates the contracts; B/C/D supply executable checks and interface examples. A failed feasibility decision is documented and the gate adjusted explicitly. |
| Week 2 - November 15 | CLI -> persisted root/child -> broker -> actual isolated test -> evaluator -> evidence-linked Markdown handoff; child scope/budget denial and pending completion persistence | A owns the integrated run; B owns worker/context/handoff behavior; C supplies real isolation evidence; D links all observations to run IDs. A fake tool proves orchestration only. |
| Week 3 - November 22 | Restart/delivery/cancel races resolved; stale completion denied; corrections bounded; sandbox cleanup demonstrated; reproducible pilot reports all outcomes | D assembles the release checklist; A/B/C provide raw evidence. Unavailable required checks remain not run, not accepted. |

Integrate at least twice per week. A freezes shared contracts; review boundary
changes with C and metric/acceptance changes with D. If a gate slips, reduce optional
retry polish or pilot breadth before weakening permission, timeout or evidence
checks. Skills and memory do not become catch-up work for a missed MVP gate.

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
runtime, live-provider integration, sandbox execution or performance improvement
is claimed by this planning revision.

## Revision and Source Record

| Revision | Record |
| --- | --- |
| Previous cards | English translation of the additional acceptance-card section supplied with the team's duty plan; the original private backup and original hash remain recorded. |
| v1.2 - 2026-11-06 | Integrates seven Hermes patterns into explicit module ownership, shared handoffs, weekly deliverables and acceptance; assigns post-MVP skills/memory; clarifies sandbox marker selection, failure reporting and the v1.1 `export` command. |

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
