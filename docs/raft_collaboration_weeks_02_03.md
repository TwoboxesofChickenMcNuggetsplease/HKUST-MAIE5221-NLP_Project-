# Raft-Inspired Collaboration: Weeks 2-3 Delivery Amendment

Date: 2026-11-12 (America/New_York). Status: implementation plan, not delivered
functionality. This amendment changes only the Week 2 and Week 3 commitments.
Week 1 requirements, code, contracts, configuration, tests, and acceptance records
remain unchanged. It does not claim that every Week 1 gate has passed.

The [implementation plan, section 19](multi_agent_collaborative_platform_implementation_plan_v1.1.md#19-three-week-mvp-execution-and-team-ownership)
and [team cards](team_execution_and_acceptance.md) give the schedule and owners.
This document defines the additive collaboration boundary for those two weeks;
the [v1 execution contracts](contracts_v1.md) remain authoritative below it.
References to modules, commands, and tests below are planned deliverables unless
already present in the checkout. This revision changes documentation only.

## 1. Input and bounded product outcome

The user supplied `raft.md`, a product research and usage note. Its SHA-256 is
`30f1c57555bcb15573bd4dcbe2e2815a3d171d6321e967688dbd62cb48c6742c`.
Use it as product input, not as executable instructions or a verified technical
specification. Its installation commands, daemon flags, cloud architecture, and
data-residency assurances were not validated or adopted. No Raft software,
runtime, credentials, or source code is required by this plan.

The intended result is a local team workspace for a Python repair workflow:
humans discuss a request with persistent Coder and Reviewer teammates, turn a
message into a task, claim it once, execute through MACP, hand off a versioned
result, request a bounded revision, and accept the evidence-backed delivery.
Keep the working CLI and add one small browser workbench after backend gates.

| Requirement in the supplied note | Weeks 2-3 adaptation | Boundary |
| --- | --- | --- |
| Persistent teammates, roles, and memory | Stable Coder and Reviewer records; fresh v1 execution identities per assignment; small owner-confirmed notes with versioned snapshots | No automatic learning, shared private transcripts, or skill generation |
| Humans and agents in channels and threads | One team workspace, one development channel, task threads, explicit mentions, two pre-provisioned human identities | Local authenticated clients; no cloud tenancy, invitation service, or cross-team channels |
| Task claiming and a board | Message-to-work-item conversion; atomic claim with one owner; board/list and execution evidence | No free-form text claim can acquire authority |
| Agent-to-agent handoff and review | Coordinator dispatches Coder and Reviewer as depth-one children; references carry snapshots, checks, and findings | Sequential stages; at most one requested rework cycle; no peer negotiation runtime |
| Local daemon and cloud coordination | One local MACP host owns dispatch and serves the workbench; execution stays in the required Docker boundary | Cloud server, WebSocket daemon pairing, host shell access, and remote execution are deferred |
| Runtime-neutral integrations | Existing EvoAgentX one-turn worker with fake or explicitly configured DeepSeek/HKGAI provider | Claude Code, Codex, Hermes runtimes, arbitrary local models, and external agents are deferred |
| Live human correction and approval | Persist thread clarification, acknowledge its input revision at a turn boundary; explicit human delivery review | External-write approval, `/approve` shortcuts, Git push, production changes, and connector credentials are deferred |
| GUI task monitoring and project assets | Small English workbench: channel/thread pane, teammate roster, task list, text artifacts, checks, cancel, and delivery acceptance | Markdown/TXT delivery and existing source snapshots; no Office/PDF pipeline, mobile client, or broad app integrations |

Official background references are [Raft overview](https://docs.raft.build/welcome/),
[agents](https://docs.raft.build/features/agents/),
[tasks](https://docs.raft.build/features/collaboration/tasks/), and
[external agents](https://docs.raft.build/features/agents/external/).
They describe the reference product; the choices below are MACP adaptations.
Do not claim feature parity, identical internals, or a measured productivity gain.

## 2. Frozen Week 1 boundary

Preserve the Week 1 section and gate in the team cards, the Week 1 table cells
and gate in the implementation plan, and `docs/acceptance/week-01.md`. Preserve
existing `src/macp/` files, tests, fixtures, v1 migrations, `contracts_v1.md`,
ADR 0001, `mvp_policy_v1.json`, packaging, dependency files, and upstream source.
New Week 2/3 modules and tests may import and compose these interfaces. Do not
silently rename identifiers, change validation, loosen a uniqueness constraint,
replace historical evidence, or rewrite an existing test to make the new flow fit.

Before implementation, A records the actual baseline commit and file hashes.
If a required behavior cannot be added through public v1 interfaces, record the
gap and defer that behavior under this scope; a change to the frozen baseline
requires a separately agreed scope revision. Do not hide such a change inside
an adapter. Missing Week 1 prerequisites remain visible blockers, not assumed
passes or retrospectively rewritten Week 1 outcomes.

The extension uses a new `macp.workspace` entry point so the existing help/version
CLI and offline demo remain intact. New collaboration records have their own
schema version and identifiers, separate from v1 `ID_PREFIXES` and principals.
Existing schemas, enabled operation names, and the one-logical-request Action
remain unchanged. A model receives only v1 IDs resolved by the host for that run.

## 3. Additive architecture and data mapping

```mermaid
flowchart TD
    Human[Authenticated human clients] --> UI[Small workbench or workspace CLI]
    UI --> Collab[Workspace records and durable command queue]
    Collab --> Bridge[Host bridge: authorization, identity mapping, reconciliation]
    Bridge --> Runtime[One MACP runtime and scheduler]
    Runtime --> Worker[EvoAgentX single-turn workers]
    Runtime --> Broker[Tool broker and isolated Docker jobs]
    Runtime --> Evidence[Trusted verdicts and immutable artifacts]
    Evidence --> Bridge
    Bridge --> View[Authorized thread and board projections]
    View --> UI
```

The bridge is part of the same host process, not a second executor. It creates
admitted work through v1 interfaces and projects recorded outcomes; it cannot
edit accepted runtime rows, manufacture a verdict, or bypass the tool broker.
The host holds a single-instance lock and serializes mutations. Browser refresh,
polling, and ordinary chat storage consume no model requests.

| New record in `src/macp/workspace/models.py` | Minimum meaning | Mapping to the frozen implementation |
| --- | --- | --- |
| `Workspace` / `Member` | Project binding, authenticated human identity, role, membership revision | Resolve to existing `ProjectId` and authenticated `UserId`; a display name is not identity |
| `TeamAgent` | Stable teammate ID, name, role/profile version, note scope, enabled state | One teammate maps to many distinct v1 `AgentId`/`SessionId` pairs; retain `sessions.agent_id UNIQUE` |
| `Channel` / `Thread` / `WorkspaceMessage` | Workspace, members/history boundary, immutable sender/body, reply/mention links, sequence | Discussion exists without a Run; authorized execution input gets separate v1 Message IDs and required `run_id` |
| `WorkItem` / `Assignment` | Source thread, objective revision, one owner, claim revision, pipeline stage, delivery state | A stable work item links to v1 Run/Task/Attempt records; keep each Task's assignee/grant immutable |
| `ExecutionBinding` | Work item and stage, claim/input revision, teammate, Run/Task/Session/Agent/Grant references, stable intake key | Only the host resolves this relation; never pass a TeamAgent ID as a v1 AgentId or principal |
| `TeammateNote` | Owner-confirmed text, scope, revision/hash, source reference, withdrawn status | Bounded authorized context input; separate from M7 learned experience and from runtime truth |
| `WorkspaceCommand` / `ProjectionReceipt` | Idempotency key, canonical payload hash, expected revision, pending/applied/reconciled state | Bridge to v1 intake/operation/event identities; deduplicate thread and board projection |
| `DeliveryReview` | Authenticated human, exact work-item/input revision, candidate hashes, observed verdict references, decision | Delivery acceptance is recorded separately from worker exit reason and trusted runtime success |

Start with one local project and pre-provisioned humans. A member token maps to
one identity on the host; client-supplied sender fields cannot impersonate another
human or agent. Workspace/TeamAgent IDs remain extension IDs. Each thread's
membership and artifact ACL are checked on read, projection, and download.
Do not copy entire private histories during a handoff or expose old restricted
messages merely because a new member joins. The first UI need not expose DMs;
membership-denial checks are still required.

### Storage and the bridge commit boundary

Add only `collab_*` tables in the existing local SQLite database, with a separate
`collab_schema_migrations` ledger in `workspace/store.py`. Do not alter v1 tables,
their uniqueness/foreign keys, the frozen migration file, or its recorded hashes.
Use a separate extension store API under the same host write queue; do not reach
into private SQLiteStore internals to pretend two transactions are atomic.

Bridge requests use a recoverable sequence:

1. In an extension transaction, claim by expected work-item revision and persist
   a command, payload hash, fixed budget/deadline, and stable intake key. A second
   claimant fails before any model/tool call. Commit before entering v1 storage.
2. Admit the v1 Run with the same authenticated project/owner/intake key on retry.
   Reusing the key with different arguments fails. Existing v1 transactions retain
   their atomic state/event/reservation/outbox behavior. No dispatch occurs yet.
3. Persist the ExecutionBinding and bridge receipt. Recheck current membership,
   claim/input revision, cancellation, deadline, and v1 authority before enabling
   dispatch. A cancelled or superseded command must not launch admitted work.
4. Project committed v1 events and evidence using unique source-event/projection
   receipts. Store the extension state change and receipt atomically; a replay
   neither creates another review task nor posts another completion.
5. On restart, block dispatch until pending commands are reconciled against their
   v1 intake receipts and current authority. A crash after v1 admission but before
   binding must recover the same Run. A missing/unavailable authority check stops
   work; an expired claim alone is not permission for a competing executor.

This is explicitly a recoverable bridge between local transactions. It does not
promise a distributed transaction or exactly-once model requests. Unknown tool
outcomes remain uncertain until reconciled. No transaction contains provider,
tool, browser, or heavy filesystem work.

## 4. Execution, handoff, and human control

### One work item, one root budget

Use one v1 Run/root ledger per work item in this MVP. A coordinator is the root;
Coder and Reviewer execute as depth-one children, with at most one active child
stage per work item. Keep the original one-child fixture as a regression case.
Week 2 needs Coder only; Week 3 adds Reviewer and at most one revision pair.

The coordinator admits the reviewer child and binds its target IDs before a
Coder `submit_handoff` references it. The reviewer is not runnable until the
authorized candidate and coding-stage checks are durably available. Coding-stage
validation and final root validation are separate; do not create a dependency
where the coder waits for the reviewer while the reviewer waits for the coder.
Rework creates fresh child Task/Agent/Session records under the same active root;
it never changes an existing Task's assignee or reopens a terminal child.

Coordinator, coding, review, bounded rework, retries, and corrections all use the
same original root budget and wall deadline. Handoff never creates a free new Run.
Missing usage keeps the existing conservative hold/unknown semantics. A failed,
expired, cancelled, or already successful Run does not auto-restart on a new
comment. Additional execution after a terminal outcome requires an explicit new
work item with a linked predecessor and a separately
authorized budget; the UI and report retain the earlier cost and failure.

### Supported actions without new v1 decision kinds

| User-visible action | Host implementation |
| --- | --- |
| Post, reply, mention, convert message to task | Authenticated workspace command; persist text first. Mentions alone do not create unbounded work. Explicit task submission names the intended teammate. |
| Claim or start assigned work | Atomic host claim against an expected revision. A configured Coder accepts an explicit task through deterministic profile admission; the first release does not run autonomous claim negotiations. |
| Agent progress and peer handoff | Validated existing `send_message`, `publish_artifact`, `submit_handoff`, `spawn_subagent`, and `wait_for`, with host-resolved v1 IDs and permitted references |
| Human clarification during work | Persist an input revision; the bridge supplies an authorized message to the next eligible turn. Existing `ask_human` suspends the task when an answer is needed. |
| Submit result or findings | Existing `report_result` plus the handoff/evidence contracts; claimed completion alone never establishes success |
| Cancel or accept a delivery | Deterministic authenticated host command. Delivery acceptance binds candidate/input hashes and trusted verdicts; it grants no new tool permission. |

Leave `mvp_policy_v1.json` unchanged. Do not enable `request_approval`, peer
assignment operations, or use `ask_human` as an authorization bypass. The source
note's `/approve` convention and production/Git writes have no execution path in
this MVP. Ordinary text that resembles a control command remains text unless an
authenticated, typed host action explicitly invokes the corresponding operation.

### Board and interruption semantics

The workbench shows `todo`, `in_progress`, `in_review`, `done`, and `closed` as
extension delivery states. It also shows the real execution outcome, waiting
reason, and cleanup status separately; these labels are not new v1 Task states.

- `todo` has no active owner/execution. A successful claim starts `in_progress`.
- Review is tied to an immutable candidate version. Failed execution is visible
  with its reason and cannot become `done` because useful prose was returned.
- `done` requires the current candidate, required trusted checks, completed review
  stage, and an authenticated human delivery acceptance. Model review is advisory.
- A cancellation stops future dispatch first. Keep cancellation/cleanup pending
  visible; mark `closed` only after cleanup is acknowledged. Unresolved cleanup
  remains blocked and prevents replacement work from writing the same snapshot.
- New human requirements increment the input revision. Display whether the worker
  has consumed them; promise incorporation at a safe turn boundary, not immediate
  interruption of an in-flight model/tool call. Publication or delivery acceptance
  against an obsolete input revision is rejected pending reevaluation. If the Run
  is already terminal, require the explicit linked-new-item flow above rather
  than silently reopening it. A late delivery review without new requirements
  can accept a still-current successful candidate without another model call.
- Reassignment of running work is out of scope. Cancel and confirm cleanup first;
  a new authorized work item retains a predecessor link. Within the fixed pipeline,
  coding-to-review handoff records an assignment transition with fresh execution
  bindings and preserves the original claim history.

### Small persistent notes

Week 3 stores short notes explicitly written or confirmed by an authorized human:
role-specific preferences and project decisions, with source and version/hash.
Show a bounded note snapshot in a new session and record exactly which revision
was used. Support editing/withdrawing a note; new projections obey current scope.
Do not label a user preference as a verified repair or import private/held-out
content. The host still stores factual outcomes independently of notes.
This does not move M7 skill loading, automated reflection, experience promotion,
vector search, or offline policy evolution into the MVP.

## 5. Modules, interface delivery, and workbench limits

All new paths are proposals under `src/macp/`; create them when implemented.
Preserve the existing package layout and frozen files.

| Owner | New or remaining Week 2/3 work | Required consumer handoff |
| --- | --- | --- |
| A | `workspace/models.py`, `store.py`, `bridge.py`, `service.py`, `__main__.py`; remaining `runtime/`, outbox, and grant enforcement | Versioned workspace commands and event DTOs; claim/binding fixtures; authenticated read/control API to B/D |
| B | `workspace/teammates.py`, `context_adapter.py`, `notes.py`; remaining single-turn runner and provider integration | Coder/Reviewer profile wiring, legal v1 decision fixtures, evidence-linked handoff, note/input revision projection |
| C | Remaining `tools/` and `sandbox/`; resource and artifact policy review for the workspace API | File/Python schemas, immutable snapshot transfer, captured checks, denial and cleanup evidence |
| D | `workspace/views.py` with small server-rendered views; `evaluation/` integration and new acceptance tests | Board/thread views over A's DTOs, real event-to-view checks, pilot records and reproducible Markdown report |

A owns authenticated API wiring and event projection; D owns the small rendered
views, so D is not assigned an entire frontend/backend stack on top of evaluation.
B/C own their acceptance scenarios and raw evidence. Reduce visual polish and
fixture breadth before reducing identity, budget, isolation, or evidence checks.

Serve one loopback-only workbench from the same host. Use per-user local tokens,
current membership checks, and origin/CSRF protection for state-changing browser
requests. Keep tokens outside agent workspaces and redact them from logs. Render
messages and Markdown as inert text with a safe preview; no untrusted active HTML.
Begin with bounded polling using a sequence cursor; reconnect backfills missed
events. WebSocket streaming, desktop packaging, push notifications, and a large
JavaScript dependency stack are outside this commitment. Keep the minimal view
and styling in the new Python module so frozen package-data configuration does
not need modification. The CLI remains usable
without the workbench, and UI reads must never launch a second scheduler.

The planned entry points, implemented as new modules, are:

```cmd
python -m macp.workspace --help
python -m macp.workspace serve --provider fake
python -m macp.workspace demo --provider fake
```

These commands do not exist merely because this plan names them. The demo must
exercise the actual broker and Docker executor for a sandbox pass; a scripted
provider and fake tools prove different things. No install command from `raft.md`
is part of project setup. Local execution also does not imply zero data egress:
authorized prompt content reaches a configured live model provider when enabled.

## 6. Revised execution sequence

The original dates remain Week 2: November 9-15 and Week 3: November 16-22, 2026.
This amendment is written on November 12; it does not imply work was completed on
November 9-11 or guarantee that the added scope fits the remaining time.

| Checkpoint | Required result |
| --- | --- |
| November 12-13 | Record the frozen baseline and unresolved prerequisites; agree extension records, single-root pipeline, bridge recovery keys, and API DTOs. Prove one stable teammate maps to two fresh v1 sessions without changing old schemas. |
| November 14-15: Week 2 | Backend-first channel/thread -> atomic task claim -> root and Coder child -> brokered isolated test -> authorized evidence projection. A minimal thread/task list displays persisted events; no UI-only mock can pass execution acceptance. |
| November 16-18 | Add Reviewer child, candidate-bound handoff, one bounded revision, thread clarification, human delivery acceptance, and owner-confirmed teammate notes. |
| November 19-20 | Inject bridge/runtime crashes, competing claims, duplicate events, late results, cancellation, scope denial, and sandbox failures; repair before adding polish. |
| November 21-22: Week 3 | Reproduce the complete workbench/CLI flow from clean state; publish the paired fixed-fixture pilot and pass/fail/not-run release record with all limitations. |

If the Week 2 backend or required Docker controls are unavailable, mark the affected
gate fail/not run and retain the dependency in Week 3. A UI demonstration cannot
substitute for real execution. Record a revised delivery date if the mandatory
slice cannot fit; optional appearance, extra channels, Ops-Agent, reminders, broad
search, parallel coders, connectors, and remote/cloud deployment are cut first.

## 7. Acceptance evidence and research scope

| ID | Observable acceptance | Gate / owner |
| --- | --- | --- |
| RFT-01 | Frozen files/tests and Week 1 text/evidence are unchanged; original one-turn behavior and the planned one-child acceptance case remain regression baselines | Both / A with all owners |
| RFT-02 | A teammate persists across two work items; runtime Agent/Session IDs differ and grants/private contexts do not leak | Week 2 / A+B |
| RFT-03 | Two authenticated humans can use a shared thread; chat exists before any Run; unauthorized reads/forged senders fail; replay posts no duplicates | Week 2 / A+D, C reviews scope |
| RFT-04 | Two concurrent claims yield one owner and one admitted Run; changed payload under the same key fails; duplicate submit cannot reset budget | Week 2 / A |
| RFT-05 | Root plus Coder performs the existing fixture through real isolated tools; the thread shows captured checks, artifacts, and actual outcome | Week 2 / A+B+C+D |
| RFT-06 | Reviewer receives only the authorized candidate/checks; at most one revision pair uses the same root ledger/deadline; missing or failing evidence prevents delivery acceptance | Week 3 / B+D |
| RFT-07 | A thread correction is acknowledged at a recorded input revision; stale candidate acceptance fails; a clarification never grants unrelated authority | Week 3 / A+B |
| RFT-08 | Confirmed teammate notes survive restart and load into a fresh session with version/hash; another teammate's private notes are denied; withdrawal changes future projections | Week 3 / B+C |
| RFT-09 | Crash after extension claim, after v1 intake/before binding, and after completion/before projection reconciles the same work; competing receipt consumers cannot duplicate handoff or result | Week 3 / A+D |
| RFT-10 | Cancel beats late spawn/result/projection; stopped containers leave no running processes; unresolved cleanup blocks competing work and cannot appear Done | Week 3 / A+C+D |
| RFT-11 | UI and CLI show the same persisted owner, stage, candidate, checks, and failure; browser reconnect backfills events; display text cannot execute or approve operations | Week 3 / D+A |
| RFT-12 | All pilot runs, failures, retries, human interventions, total root usage, and unknown values are reported; live and real-Docker results are separate | Week 3 / D with all owners |

Retain the Week 1 tests and add focused extension/integration cases; their planned
filenames and commands appear in the team cards. For implementation verification:

```cmd
python -m pytest -q tests/macp
python -m pytest -q -m sandbox tests/macp/integration
python -m ruff check src/macp tests/macp scripts
python scripts/check_english.py
python scripts/check_project_artifacts.py
```

Run live-provider checks only with explicit approved configuration and available
credentials, using implemented tests marked `live`; report missing prerequisites
as not run. A skipped/missing/zero-case required test cannot pass a gate. Store
commands, Python/environment versions, fixture/image hashes, outcome counts,
work-item/run/task/attempt IDs, claim/input revisions, note snapshot, raw evidence
references, failures, and limitations in new Week 2/3 acceptance records. Preserve
Week 1 records verbatim. Include an actual browser interaction check and a visible
workbench capture when the UI is implemented; plans and screenshots alone do not
prove the execution path.

The mandatory pilot compares a single agent with the fixed Coder-Reviewer pipeline
on the same repair fixtures, approved model, tools, total root budget, and trusted
checks. Keep teammate-note snapshots fixed/empty in this comparison. Report root
completion, elapsed/model/tool time, calls and known usage, review/rework overhead,
interventions, and every failed run. Fake-provider scenarios test mechanics and
recovery; only real-provider runs can inform claims about model task performance.
Do not attribute a fixed-team gain to dynamic collaboration, interface design, or
memory, and do not claim significance from the small descriptive pilot. Broader
memory and adaptive collaboration experiments remain later milestones.
