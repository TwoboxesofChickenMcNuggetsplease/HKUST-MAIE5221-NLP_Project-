# Hermes Agent: Reuse Opportunities for MACP

Research date: **2026-11-04 (Asia/Shanghai)**. This is a source-based design review, not an integration or benchmark result.

Documentation alignment: **2026-11-06 (Asia/Shanghai)**. Module paths and
delivery timing now match [the current technical plan](../multi_agent_collaborative_platform_implementation_plan_v1.1.md)
and [team execution and acceptance v1.2](../team_execution_and_acceptance.md).
The source snapshots below remain the versions inspected on November 4.

**Recommendation:** retain EvoAgentX as MACP's worker backend and the existing Python control-plane plan. Use Hermes as an additional implementation reference for bounded delegation, durable completion delivery, tool registration, context management, and reusable experience. Adopt these mechanisms through MACP-owned contracts rather than adding the Hermes runtime as another orchestrator.

## 1. Scope, versions, and evidence

| Item | Inspected version | What was done |
| --- | --- | --- |
| [MACP repository][P01] | `7af96d9c7b8d5d603c411a860cf9cb0ebc6707ef`, commit date 2026-11-03 | Read repository rules, README, v1.1 plan, ownership/status documents, CLI, and relevant EvoAgentX interfaces. |
| [Hermes Agent][H01] | `71736c9f32597bbca9d89cede5aa136e55946b2f`, `main`, commit date 2026-11-03 | Cloned a source reference, inspected implementation and selected regression tests. All Hermes links below use this commit. |
| Runtime evidence | Static inspection only | Hermes was not installed or executed; no model request, Docker job, or comparative experiment was performed. Referenced upstream tests were read, not run. |

The MACP checkout is `HKUST-MAIE5221-NLP_Project-` under the workspace. The Hermes reading copy is outside it at `.research/hermes-agent`; this copy is shallow and is not a runtime dependency or one of the original seven bootstrap references. Hermes is now recorded as an additional research pin in the source ledger. This report does not change the reference-bootstrap script or its accepted clone list.

The maintained English deliverable is `docs/research/hermes_agent_reuse_en.md`
in MACP. The earlier Chinese research note is at
`research_notes/hermes_agent_reuse_zh.md` outside the checkout. It retains the
original recommendation IDs and source pins; subsequent repository documentation
updates are English-only.

Evidence is separated throughout:

- **Observed:** behavior present in the inspected source, including its defaults and exceptions.
- **Proposed:** a MACP adaptation and its future acceptance criteria; proposed module paths and test names are not existing functionality.
- **Unverified:** live-provider compatibility, sandbox enforcement on this workstation, and performance improvements.

## 2. What MACP actually needs

MACP currently has an imported `evoagentx/` backend, a project-owned `src/macp/` package, help/version CLI output, and starter checks. It does not yet have the planned collaborative runtime. `Agent.async_execute`, the Action interfaces, tool-schema helpers, and `ContextManager` are adaptation points, not proof of durable task execution. [P01], [P03], [P04]

The v1.1 plan already specifies a single control plane, persisted single-turn decisions, host-owned grants, SQLite state, isolated execution, acceptance evidence, memory, and evaluation. Hermes mainly contributes implementation details and useful failure cases; it does not reveal that these requirements were missing from the plan. [P02]

For the **Nov 2-22, 2026 MVP**, preserve the declared slice: coordinator to one child, maximum child depth one, a repository-repair fixture, brokered tools, actual test results, durable handoff, restart/cancel checks, and a descriptive pilot. Grandchildren, peer negotiation, mixed groups, web/Git integration, long-term memory, and offline evolution remain later work. The later milestones may be researched now without becoming MVP commitments. [P02], sections 19-20.

Hermes is primarily a personal agent with a shared core across terminal and messaging surfaces, memory, skills, and delegation. MACP needs independently attributable tasks, sessions, grants, artifacts, budgets, and evaluation. Similar feature names do not make the persistence or authority models interchangeable. [H01], [P02]

## 3. Prioritized reuse map

P0 means useful detail for an existing MVP requirement. P1 means add only after the basic vertical slice works and a measured need appears. P2 means after the Week 3 gate, in the corresponding later milestone. These are sequencing recommendations, not implementation-effort estimates.

| ID | Mechanism | Priority | Proposed MACP destination | Adoption decision |
| --- | --- | --- | --- | --- |
| R01 | Registry, schemas, bounded structured tool failures | P0 | `src/macp/tools/registry.py`, `tools/broker.py` | Reuse the separation; add mandatory host authorization. |
| R02 | Fresh child context and narrowed capabilities | P0 | `agents/registry.py`, `messaging/context.py`, `policy/grants.py` | Use explicit child envelopes; strengthen authority and root-budget accounting. |
| R03 | Output contracts and bounded correction | P0 | `agents/turn_action.py`, `agents/runner.py` | Strict decision validation; no permissive repair of authority fields. |
| R04 | Persisted async completions, claims, and uncertain outcomes | P0 | `storage/sqlite_store.py`, `messaging/outbox.py`, `runtime/recovery.py` | Port the lifecycle concepts into one transactional state model. |
| R05 | Exit reasons, usage, and evidence-based success | P0 | `contracts/handoff.py`, `telemetry/trace.py`, `evaluation/scoring.py` | Record truthful outcomes; separate worker completion from task acceptance. |
| R06 | Execution environment boundary and cleanup | P0 | `sandbox/docker_runner.py`, `sandbox/paths.py` | Borrow interface/lifecycle discipline; implement the stricter MACP container policy. |
| R07 | Stable context snapshots and recoverable compression | P1 | `messaging/context.py`, `runtime/budget.py` | Start with bounded projection; defer model summarization until needed. |
| R08 | Small durable notes plus searchable history | P2 / M7 | `memory/experience.py`, `memory/retrieval.py`, shared `storage/` | SQLite and scoped text search first; no embedding dependency required. |
| R09 | Skills as progressively loaded procedural knowledge | P2 / M7 | `memory/skills.py`, project text skill catalog | Read-only, versioned Markdown recipes first. |
| R10 | Experience-to-skill promotion with measured evaluation | P2 / M7-M9 | `memory/reflection.py`, offline policy evaluation | Add verification, provenance, and held-out separation before promotion. |

All abbreviated module paths above are relative to `src/macp/`. They use the
current plan's layout, with no parallel persistence or telemetry packages.
The v1.2 cards assign R01-R05 to MVP work and R08/R09 to M7 after Week 3; R06
reinforces existing isolation, R07 defers model compression until needed, and
R10 remains later verified promotion/evaluation work. All are planned behavior.

## 4. Detailed findings and adaptations

### R01. Separate tool description, availability, authorization, and execution

**Observed.** Hermes `ToolEntry` holds schema/handler metadata, availability checks, async behavior, result-size settings, and an execution-timeout setting. `ToolRegistry.register` rejects malformed schema containers; `get_definitions` exposes selected available tools; `dispatch` invokes handlers and turns exceptions into bounded error results. This reduces duplicated orchestration logic. [H02]

**Proposed.** Keep EvoAgentX's schema interfaces where useful and introduce a small MACP registry behind a mandatory broker. The broker must validate typed arguments, the current grant, resource scope, generation, deadline, and operation identity before dispatch. Availability checks such as Docker reachability answer a different question from permission checks; a cached availability result must never authorize an operation. [P04], [P02], section 12.1.

Use the planned `ToolResult`: `operation_id`, `ok`, `error_code`, `stdout`, `stderr`, `exit_code`, `timed_out`, `duration_ms`, `artifact_ids`, and `safe_summary`. Preserve actual infrastructure failures in durable task state instead of reducing every failure to an ordinary model-visible string. Large output belongs in an authorized artifact with a bounded preview.

**Acceptance.** A missing tool, handler exception, malformed arguments, forbidden path, and stale generation each produce a distinguishable result. A forged tool request never reaches the handler. A tool failure does not terminate an unrelated runnable task.

### R02. Delegate a bounded task, not the parent's entire session

**Observed.** Hermes creates a child with a fresh agent instance, an explicit context/prompt, a separate child session handle, `parent_session_id`, and `skip_context_files=True` / `skip_memory=True`. The factory explicitly gives the child a fresh iteration budget. Toolsets are narrowed against the parent's resolved toolsets and blocked tools are removed. [H03], [H04]

There are important exceptions: the orchestrator role can regain `delegation`, and narrowed child requests may inherit the parent's MCP toolsets. These are Hermes policy choices, so its toolset helper is not a drop-in proof of MACP's stricter grant intersection. The default depth is one, concurrency is configurable, and child timeout means inactivity, not a total wall-clock deadline; there is no default child wall-clock cap. [H03], [H05]

**Proposed.** Create each child from a host-validated envelope: objective, acceptance criteria, authorized input artifact IDs, parent/run IDs, allowed operations/resources, budget allocation, and deadline. Enforce:

`child authority = parent delegable authority ∩ requested scope ∩ profile maximum ∩ current policy`

A role name, a skill, or received context cannot add authority. Reserve every child's calls/tokens from the same root ledger, including corrections and descendants. The MVP retains depth one. Later recursive delegation must remain bounded by root budgets, deadlines, and policy.

Keep model routing in MACP's approved DeepSeek/HKGAI adapter. Do not inherit Hermes's provider-routing ecosystem or fallback settings. For later HITL, persist a clarification/approval and suspend the task instead of letting a worker call a terminal `input()` prompt; Hermes's explicit child auto-deny callbacks illustrate why uncoordinated prompts can deadlock. [H05]

**Acceptance.** A child cannot obtain a missing capability, another agent's private transcript, a later deadline, or new root budget. Waiting parents release model slots. Spawn after cancellation is rejected or inherits the cancelled generation before work starts.

### R03. Use bounded correction, with strict control-plane validation

**Observed.** Hermes adds an explicit output contract, validates the final response, and allows one correction carrying validation errors. This is a useful alternative to indefinite prompt retries. Its helpers also accept JSON wrapped in prose/fences and, if `jsonschema` is unavailable, can accept parsed JSON without full validation. The conversation loop can repair unknown tool names. [H06], [H20]

**Proposed.** For MACP `TurnDecision`, use a strict discriminated union with forbidden extra fields, host-known operation names, and validated IDs. Fail closed when the validator is unavailable. Do not fuzzy-match a tool, repair a recipient, coerce a permission, or infer a successful state. Separate harmless presentation cleanup for final narrative text from security-sensitive decision parsing.

When a decision is invalid, persist the validation error, charge the failed request, and optionally permit one centrally budgeted correction. This correction is a new observable model request. A valid decision still passes the broker and trusted acceptance checks.

**Acceptance.** Unknown decision kinds, extra grant fields, invalid IDs, malformed JSON, and missing validation dependencies cannot dispatch tools. One failed correction ends through a defined failure state; it never loops indefinitely.

### R04. Persist completion delivery and represent uncertainty explicitly

**Observed.** At this snapshot Hermes already has durable async-delegation behavior: dispatch/completion records, pending delivery state, replay of undelivered completions, and SQL-conditional delivery claims with a lease. If the owner process exits before recording a terminal result, recovery reports `unknown` and can retain already-recorded child results. It also has a real-process restart regression test. It would be inaccurate to describe this implementation as merely an in-memory thread pool. [H08], [T01]

Child attachment also checks whether the parent was stopped while children were being constructed, so a late child receives the stop signal. This race is directly useful for MACP cancellation tests. [H09], [T02]

**Proposed.** Keep task transition, attempt generation, event, budget reservation, and outbox entry atomic in MACP SQLite. Dispatch only after commit; use claims/leases for work and delivery; deduplicate consumption using stable IDs. Treat in-memory queues as wakeups. A missing authoritative completion becomes a typed interrupted/uncertain outcome for reconciliation.

Do not infer exactly-once external effects from a claimed completion message. If a future Git push or network write might have happened before a crash, query its external identity/ref and reconcile before retrying. MACP's operation argument hashes, generation fencing, and scoped durable approvals remain necessary. This research does not establish that Hermes implements those MACP invariants as a complete set.

**Acceptance.** Crash after committing work but before dispatch; crash after recording completion but before delivery; two delivery consumers; late result after cancel; and child creation racing parent cancel all have deterministic outcomes. A recovered result cannot reopen a terminal cancelled task.

### R05. Separate returned text, worker termination, and accepted success

**Observed.** Hermes child results include `status`, `exit_reason`, `truncated`, duration, tool trace, usage, and cost status. Its result builder intentionally allows a usable final summary to retain `status="completed"` even when `exit_reason="max_iterations"`; schema-invalid output can also be returned with explicit validation flags. This is reasonable as a personal-agent deliverable policy, but it is unsuitable as MACP's task-completion metric. [H07], [T03]

The usage handler counts responses even when usage is missing and logs unavailable token fields rather than pretending to know them. This is a good pattern to retain, while MACP additionally traces failed/retried provider attempts at its own boundary. [H21]

**Proposed.** Store the worker exit reason separately from the task acceptance result. A proposed final answer moves to `validating`; only trusted fixture checks and required artifact/evidence references can set `succeeded`. A textual claim that tests passed is not a test observation.

Track task/run/attempt/agent/operation IDs, elapsed time, model-call attempts, failure category, usage source, child spend, acceptance result, and artifact hashes. Missing provider tokens/currency cost are null/unavailable; estimates have an explicit label and method. Failed work and retries remain in the denominator and cost ledger.

**Acceptance.** A child that writes a convincing summary but fails hidden tests is not successful. Budget exhaustion remains visible even if partial artifacts are useful. The Markdown handoff cites the captured test operation and trace. No supplied usage produces no fabricated zero-cost claim.

### R06. Borrow environment lifecycle discipline, enforce MACP isolation

**Observed.** Hermes has a common execution-environment abstraction and a Docker implementation with capability restrictions, no-new-privileges options, PID/tmpfs controls, resource probes, container identity, and cleanup. Its Docker constructor also defaults to `network=True`, `cpu=0`, and `memory=0`; writable root filesystems, persistence mounts, and host-directory mounts are supported. Disk-quota unavailability can produce a warning while execution continues. [H10]

Worktree isolation is optional and defaults off; its setup can fall back to the shared workspace. A Git worktree is versioning/concurrency separation, not process or filesystem isolation. [H05], [H09]

**Proposed.** Use one explicit MACP Docker path for the MVP. Require non-root execution, read-only root, a bounded private workspace tmpfs, disabled network, fixed resource/output/time limits, safe snapshot import/export, container labels, and process-tree cleanup. No host source tree or Docker socket is writable from generated code. If required isolation cannot be established, refuse execution rather than falling back to the host/shared workspace. Preserve the snapshot before destroying tmpfs. [P02], section 12.2.

Do not port six execution backends, the package manager, or shell-oriented configuration. A typed Python execution/test API is sufficient for the initial fixture. The workstation's Docker enforcement remains unverified by this source review.

**Acceptance.** Test path/link escape denial, timeout cleanup, workspace exhaustion, output limits, denied network access, and stale snapshot publication in the declared environment. Report Docker checks as not run until actually executed.

### R07. Keep context bounded, recoverable, and stable where possible

**Observed.** Hermes freezes curated memory in the system prompt at session start and emphasizes a stable cached prefix. Its compression code can replace old tool output with a small recovery stub pointing to searchable history; pruned skill content carries a reload marker. [H01], [H11], [H16]

**Proposed.** Separate the full durable trace from the bounded context sent to one worker. Initially use deterministic projection: current objective, approved profile, authorized latest observations, explicit handoff, artifact references, and a bounded recent tail. Preserve tool-call/result pairing when using native tool messages. Keep full evidence outside the prompt so a preview is not the only copy.

Version/hash the profile, prompt, tool schema, and context cursor for reproducibility. Stable snapshots can help provider caching when supported, but exact cache behavior requires approved-provider measurement. A revoked grant or corrected instruction must take effect immediately at the broker; cache reuse cannot preserve revoked authority.

Add model-assisted summarization only after measured context pressure justifies it. Charge summarizer calls to the same ledger, preserve provenance, and ensure compressed skill instructions are reloaded before use. A summary never replaces the database or the acceptance result.

**Acceptance.** A long tool result has an authorized recovery reference; the summary preserves pending constraints and error state; memory/prompt updates do not silently mix versions. Compression calls respect cancellation and budgets.

### R08. Use layered memory without requiring a vector database

**Observed.** Hermes distinguishes small curated `MEMORY.md` / `USER.md` notes from searchable session history. The notes are character-bounded; session state uses SQLite, and FTS initialization handles missing support explicitly. Search reads can open profile storage read-only and avoid scanning other stores on a bare-ID miss. Explicit named cross-profile reads are supported in this personal-agent model. [H11], [H12], [H13], [H14], [H15], [T04]

**Proposed.** Start M7 with three layers: full run history in SQLite; scoped structured experience records; and a small versioned selection projected into a new session. Use owner/project/profile/task/split filters and text search first. This avoids assuming an approved embedding endpoint exists.

An experience needs task signature, observed outcome, failure category, repair proposal, evidence/artifact IDs, verification state, source run, and data split. Filter authorization in the host's query, not by a model-supplied profile string. Profile-specific paths and read-only access do not by themselves implement MACP per-agent ACLs.

FTS availability, tokenizer behavior, and multilingual retrieval must be checked in the target environment; a structured-filter/text fallback should remain usable. Do not copy Hermes's native tokenizer-extension ecosystem for the first version.

**Acceptance.** Relevant verified experience can be retrieved with provenance; another profile's private history and held-out answers cannot leak into development retrieval. Record retrieved IDs and the memory snapshot for each measured run.

### R09. Treat skills as procedural text, loaded on demand

**Observed.** Hermes lists skill metadata first and loads a selected `SKILL.md` or supporting file through `skill_view`. The prompt builds a compact skills index; `skill_manage` supports creating and updating procedures. This is a concrete representation for reusable task methods. [H17], [H18], [H19]

`skill_view` also supports preprocessing/inline-shell rendering and declared dependency installation through Hermes's package manager. Those activation behaviors are beyond a plain text catalog and should not be imported into MACP. [H18]

**Proposed.** Begin after the MVP with a read-only catalog of three text procedures: repository-repair workflow, test-failure diagnosis, and reviewer handoff. Show only ID/name/description in the initial context; fetch the selected version when needed. Store content hash, owner/scope, applicability, evidence references, and verification status.

A skill adds guidance, never executable host code, credentials, packages, or tool grants. Reading it must not execute embedded shell or install dependencies. All actions still use the broker. Later skill edits create reviewable versions; they do not overwrite active evidence silently.

**Acceptance.** Unused full skills do not enter the prompt. A malicious procedure cannot grant access or execute on load. The run records exactly which skill version was used, and missing/pruned instructions trigger explicit reload or refusal.

### R10. Make experience promotion an evaluated process

**Observed.** Hermes prompts encourage saving useful procedures and correcting skills during use. This demonstrates a practical experience-to-procedure loop. It does not by itself establish improved model weights, safer policies, or a measured completion-rate gain on MACP tasks. [H17], [H19]

**Proposed.** Use the lifecycle `observed outcome -> draft reflection -> verified experience -> candidate skill/policy -> validation -> active version or rejected/deprecated version`. Only promote records with trusted evidence and an authorized sharing decision. Always write factual outcomes; model-authored reflection is optional bounded work and must not run after cancellation or budget exhaustion. [P02], section 13.

The first evaluation should isolate one variable at a time under the same approved provider/model, tools, root budget, fixtures, and acceptance checks. In the MVP, compare single-agent versus parent-child behavior descriptively. After M7, compare memory off/on with collaboration fixed; later compare selected skill/policy variants with memory snapshots frozen. This prevents attributing gains to memory when the team, toolset, or budget also changed.

Report every run and failure, success count/rate, elapsed time, calls/tokens where available, and search/training overhead. Use development/validation selection before held-out evaluation; prohibit held-out-answer promotion. No numerical improvement is claimed by this report.

**Acceptance.** Unverified advice is not activated automatically; cancelled tasks record why reflection did not run; held-out evaluation is isolated; and promotion can be traced to source evidence and a versioned validation result.

## 5. How the pieces fit

This diagram is a proposed adaptation boundary, not an implemented system:

```mermaid
flowchart TD
    CLI[Minimal MACP CLI] --> Host[MACP scheduler and task engine]
    Host <--> DB[(SQLite tasks, attempts, grants, events, outbox)]
    Host --> Context[Authorized bounded context]
    Context --> Worker[EvoAgentX single-turn adapter]
    Worker --> Provider[DeepSeek or HKGAI]
    Provider --> Decision[Strict TurnDecision validation]
    Decision --> Host
    Host --> Broker[Tool broker and current authority checks]
    Broker --> Box[Private Docker job]
    Box --> Evidence[Captured results and immutable artifacts]
    Evidence --> Accept[Trusted acceptance checks]
    Accept --> DB
    DB -. later M7 .-> Recall[Scoped experience and skill selection]
    Recall -. versioned context only .-> Context
```

Hermes informs the interfaces and failure handling inside these boxes. The host remains the authority for grants, task state, acceptance, and budgets.

## 6. Concrete implementation sequence

The schedule below attaches research to existing work; it does not extend the three-week delivery scope.

| Sequence / existing owner | Concrete reviewable change | Completion evidence |
| --- | --- | --- |
| 1 / A, with B-C-D contract review | Freeze task/attempt/session/grant/message/artifact/decision contracts and minimal SQLite transitions; record baseline and scope ADR. Use R02-R05 to cover outcome and lifecycle fields. | Fake-worker state transitions; argument-hash idempotency; atomic task/event/outbox behavior. |
| 2 / B | Implement the one-logical-request EvoAgentX turn adapter against a fake provider. Apply R03; keep DeepSeek/HKGAI routing explicit. | Invalid decisions refused; correction bounded and charged; no hidden provider retry. |
| 3 / C | Implement R01 and R06 for file/Python tools, isolated snapshots, timeouts, and typed failures. | Positive fixture, forbidden path/tool, timeout, cleanup, and actual Docker evidence. |
| 4 / A + B | Connect coordinator to one child with explicit context, narrowed grant, and root-budget reservation. | Fake end-to-end trace through child tool/test and accepted artifact. |
| 5 / A + D | Add R04 cancellation/restart cases and R05 acceptance-linked Markdown report. | Crash-before-delivery, duplicate-consumer, late-child cancel, stale-result tests; all outcomes reported. |
| 6 / D | Run the fixed-fixture descriptive single-agent/parent-child pilot. | Same configuration/budget, complete run table, actual test evidence and known limitations. |
| Later / existing M7-M9 owners | Add R07 only for measured context pressure; implement R08-R10 when later memory/evolution work is authorized. | Scoped retrieval, frozen versions, evidence-based promotion, and controlled ablations. |

Suggested regression cases are **future tests**, not claims about today's MACP suite: `test_child_cannot_expand_grants`, `test_invalid_decision_never_dispatches`, `test_completion_survives_restart`, `test_delivery_claim_has_one_winner`, `test_late_spawn_inherits_cancel`, `test_stale_result_cannot_accept`, and `test_summary_is_not_acceptance`. Keep existing plan test contracts when names overlap.

Use Hermes's upstream regressions as scenario references: actual-process completion replay [T01], stop propagation to a late child [T02], invalid output after bounded correction [T03], read-only history lookup [T04], and skill reload markers after a later compression [T05]. Reading a test is evidence of intended behavior, not a passing result in this environment.

## 7. Adoption limits

| Upstream behavior or feature | MACP decision and reason |
| --- | --- |
| Whole Hermes runtime and broad provider routing | Keep one MACP control plane and the EvoAgentX adapter; only configured DeepSeek/HKGAI requests are allowed. |
| Per-child fresh iteration budget; no default total child deadline | Use a shared root ledger plus explicit per-call/job/run deadlines. |
| Orchestrator toolset exception and inherited MCP toolsets | Compute grants centrally; no role or implicit inheritance can widen the requested authority. |
| `completed` with partial/budget-exhausted summary | Preserve partial output, but let trusted acceptance determine success. |
| Schema/name repair and optional validation fallback | Use strict validation for control decisions; missing validators stop dispatch. |
| Optional worktree isolation and fallback to shared state | Require private execution snapshots; worktrees are only a trusted integration/versioning aid. |
| Writable container root, optional host mounts/network/resource settings | Apply the declared MACP container policy and refuse missing enforcement. |
| Inline skill preprocessing, automatic dependency activation, executable plugins | Start with inert text recipes and an explicitly built test image. |
| Desktop/TUI, many chat connectors, cron, multimodal and Office/PDF tools | Outside the current backend-first Markdown/TXT MVP. |
| Autonomous procedure updates | Require verified evidence, scoped sharing, versioning, and evaluation before activation. |

Hermes's root license at this commit is **MIT, Copyright (c) 2025 Nous Research**. Reading/reimplementing a design does not mean source was copied. If code is later ported, record the exact commit/path/symbol and changes, preserve the applicable copyright/license notice, check any file-specific/third-party notices, and extend MACP's reuse ledger through a reviewed change. No Hermes implementation code was copied into MACP for this report. [H22]

## 8. Validation and remaining questions

The source references and proposed changes can be reviewed without credentials or an installed Hermes runtime. Relevant open questions for implementation are the supported DeepSeek/HKGAI decision/usage behavior, Docker policy enforcement on the chosen Windows/WSL2 environment, SQLite FTS availability, and whether measured tasks are long enough to justify compression or memory.

The documentation check available today is:

```cmd
python scripts/check_project_artifacts.py
```

Run it from the MACP checkout. It checks source provenance, English artifacts, and starter configuration. It does not validate Hermes, model compatibility, sandboxing, or a performance improvement. The repository chooses Python 3.11 as its development baseline; this documentation review uses no new runtime dependencies.

Historical checks on 2026-11-04: the artifact checker verified 538 baseline
records and 453 English text files; 31 source paths and line anchors resolved
against the pinned local Git objects; both reports had matching source definitions
and R01-R10 order, with balanced code fences. The November 6 alignment audit
verified 538 baseline records and 454 English text files after normalizing
`AGENTS.md`, checked all 32 unique MACP/Hermes source links and line anchors,
audited every tracked/new filename plus decoded JSON and Arrow fixture text, and
confirmed the navigation/local-link checks. These checks used the available
Anaconda Python 3.13.5, not the project's chosen Python 3.11 runtime. No
application, provider, Docker, or upstream test-suite pass is implied by either
documentation audit.

## 9. Pinned source index

All identifiers below refer to the inspected commits. Line links identify the relevant entry point; the linked file contains the other symbols discussed with it.

| ID | Source and inspected mechanism |
| --- | --- |
| P01 | [MACP README and current implementation status][P01] |
| P02 | [MACP v1.1 plan: contracts, milestones, MVP scope, and evaluation][P02] |
| P03 | [EvoAgentX Agent.async_execute adaptation point][P03] |
| P04 | [EvoAgentX Tool/Toolkit schema interfaces][P04] |
| H01 | [Hermes architecture and stable-context design][H01] |
| H02 | [ToolRegistry.register / get_definitions / dispatch][H02] |
| H03 | [Child toolset intersection, blocked tools, and role/MCP exceptions][H03] |
| H04 | [Child construction and explicit context/memory choices][H04] |
| H05 | [Delegation defaults, timeouts, approval callbacks, worktree options][H05] |
| H06 | [Output schema validation and correction helpers][H06] |
| H07 | [Child result construction and completion/exit semantics][H07] |
| H08 | [Async persistence, replay, owner-exit classification, delivery claims][H08] |
| H09 | [Parent stop propagation and optional worktree creation][H09] |
| H10 | [Docker environment defaults, resource flags, mounts, and lifecycle][H10] |
| H11 | [Frozen per-session curated memory][H11] |
| H12 | [Bounded persistent MemoryStore][H12] |
| H13 | [SQLite connection initialization][H13] |
| H14 | [FTS availability behavior][H14] |
| H15 | [Read-only profile search and explicit store selection][H15] |
| H16 | [Tool-output recovery stubs and skill reload markers][H16] |
| H17 | [Skills index and procedure-improvement guidance][H17] |
| H18 | [Metadata listing, skill_view, and activation behaviors][H18] |
| H19 | [Skill creation/update implementation][H19] |
| H20 | [Tool-call validation, bounded retries, and name repair][H20] |
| H21 | [Response usage accounting and unavailable-usage handling][H21] |
| H22 | [Hermes root MIT license][H22] |
| T01 | [Real-process async completion restart test][T01] |
| T02 | [Late-child stop propagation tests][T02] |
| T03 | [Delegate output-contract regression tests][T03] |
| T04 | [Read-only session-search regression tests][T04] |
| T05 | [Skill reload marker across compression test][T05] |

[P01]: https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/blob/7af96d9c7b8d5d603c411a860cf9cb0ebc6707ef/README.md
[P02]: https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/blob/7af96d9c7b8d5d603c411a860cf9cb0ebc6707ef/docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md
[P03]: https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/blob/7af96d9c7b8d5d603c411a860cf9cb0ebc6707ef/evoagentx/agents/agent.py#L200
[P04]: https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/blob/7af96d9c7b8d5d603c411a860cf9cb0ebc6707ef/evoagentx/tools/tool.py#L24
[H01]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/AGENTS.md#L9
[H02]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/registry.py#L735
[H03]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool_toolsets.py#L82
[H04]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool.py#L293
[H05]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool_config.py#L19
[H06]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegation_output_schema.py#L19
[H07]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool_child_run.py#L618
[H08]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/async_delegation.py#L175
[H09]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool_child_run.py#L125
[H10]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/environments/docker.py#L644
[H11]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/memory_tool.py#L1
[H12]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/memory_tool_store.py#L1
[H13]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/hermes_state.py#L799
[H14]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/hermes_state_fts.py#L339
[H15]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/session_search_tool.py#L434
[H16]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/agent/context_compressor_tail.py#L46
[H17]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/agent/prompt_builder.py#L1327
[H18]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/skills_tool.py#L290
[H19]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/skill_manager_tool.py#L468
[H20]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/agent/turn_tool_validation.py#L72
[H21]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/agent/turn_usage.py#L73
[H22]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/LICENSE
[T01]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tests/tools/test_async_delegation.py#L499
[T02]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tests/tools/test_delegate_late_child_inherits_stop.py#L21
[T03]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tests/tools/test_delegate_output_schema.py#L166
[T04]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tests/tools/test_session_search_readonly.py#L11
[T05]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tests/agent/test_context_compressor_tail.py#L46
