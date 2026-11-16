# ADR 0002: Additive Week 2 workspace worker adapters

Date: 2026-11-14 (America/New_York). Owner: Member B. Status: implemented for
offline adapter verification; runtime integration remains pending.

## Context

The November 12 [team cards](../team_execution_and_acceptance.md) and
[Raft amendment](../raft_collaboration_weeks_02_03.md) assign B stable teammate
mapping, authorized thread projection, a single-turn runner and evidence-linked
Coder handoffs. Week 1 code, contracts, tests, fixtures, policy and acceptance
history are frozen. This checkout has no integrated workspace store/bridge,
scheduler, tool broker or Docker executor. A's workspace records and C's production
tool schemas cannot be imported from this checkout.

The baseline is `ea923cdecb53d5a35d8eb4d0c0ad2cd9772709b0` on branch `B`;
the exact commit and entry hashes in the
[baseline manifest](../acceptance/week-02-member-b-baseline.json) are authoritative.
Three already modified guidance/source-ledger files and an untracked amendment
are retained byte for byte. The [Week 1 record](../acceptance/week-01.md) is retained.

## Decision

Implement only new modules. Do not change shared contracts, SQL, policy, the
existing help/version CLI or worker demo. Keep the future `macp.workspace`
service entry point for A; the implemented B replay is the separate
`python -m macp.workspace.coder_demo` command.

| Module | Public adapter interface | Responsibility |
| --- | --- | --- |
| `workspace/teammates.py` | `TeammateRegistry`, `WorkspaceAssignment`, `TeammateBinding` | Register Coder/Reviewer profile mappings; cross-check admitted v1 records; reject identity/grant reuse; construct private fake providers and Agent/Action pairs |
| `workspace/context_adapter.py` | `WorkspaceContextHost`, `ThreadMessageRef`, `project_workspace_context` | Resolve authorized inputs through host callbacks; retain source-to-v1 provenance; compose the frozen context projector |
| `agents/runner.py` | `SingleTurnRunner.run_turn`, `WorkerTurn`, `TurnAuthorizer` | Execute one admitted logical request; return a decision or bounded failure and observed request record; preserve cancellation and cap waiting |
| `agents/handoff.py` | `HandoffHost`, `PublicationEvidence`, `assemble_handoff` | Combine model narrative with host-resolved candidate hashes, actual changes, checks and ended-attempt facts |
| `workspace/coder_demo.py` | `make_demo_case`, `replay_demo`, module command | Replay fixed Coder decisions using explicitly scripted in-memory observations |

These are B's adapter values and protocols, not alternate authoritative workspace
models. A translates its durable records at the bridge boundary. Parsing a
TeammateBinding checks consistency; it does not authenticate a claimant or issue
a grant. The stable teammate key can be reconstructed from A's records after
restart, while every assignment requires fresh v1 Task/Agent/Session/Grant values.
This increment does not persist teammates or claims itself.

The frozen `ProjectedContext` has no thread field. Encode the objective,
acceptance criteria, input revision and selected authorized messages as JSON task
data inside `TaskContext.objective`, then call the unchanged `project_context`.
Only resolved v1 message/sender IDs enter that structure. Original workspace
message IDs and full-message hashes remain in `WorkspaceProjection.messages`
outside the Action input. The existing `durable-turn/1` prompt and
`turn-decision/1` schema remain unchanged; the wrapper records
`workspace-context/1` separately.

Resolve and authorize every selected message before retaining the latest eight
512-character previews. Selected artifact previews and operation summaries use
the frozen projector's limits. Store complete messages, tool observations,
provider records and response data on the host; a truncated prompt cannot replace
evidence. A denied or unavailable resolver produces a typed failure before a
model request. Receiving a mention, role label or artifact grants no permissions.

Each runner owns a private provider, Agent, Action and mutable short-term memory.
Only Coder executes in Week 2; Reviewer is registered for Week 3. The host
authorizes a durable turn before the request and checks current authority after
the response. Local checks also reject expired/revoked/terminal assignments,
wrong request identities, duplicate turns and concurrent use. Timeout is capped
by the run deadline, grant expiry and attempt lease. Cancellation remains an
`asyncio.CancelledError`; the consumed request and outcome remain observable.
No internal retries, output repair, tool loop or new root budget is introduced.

Handoff assembly reads the required check set, base/candidate snapshots, path
diff and ended attempt from HandoffHost, then resolves each artifact and captured
check. It rejects missing references and snapshot/attempt mismatches. A failing
captured check is preserved for D's evaluator. The model's claimed outcome never
supplies exit reason or acceptance. A rechecks current authority at publication;
assembly itself changes no runtime or workspace state.

## Host integration contract

1. A atomically claims work, reconciles v1 admission and constructs
   WorkspaceAssignment plus the admitted Run/Task/Attempt/AgentSession/Grant.
   Register profiles from persisted teammate records and bind those values.
2. Implement WorkspaceContextHost using current membership/history/ACL checks.
   Resolve each ThreadMessageRef to the authenticated immutable v1 Message for
   this run and thread; resolve only selected inputs and recorded operations.
   Complete records remain in storage, including data omitted from previews.
3. Create the projection, then the worker with a DecisionValidator built from
   C's registered immutable tool argument models, reference checks, current
   operation policy and authorization callback. The demo's three small schemas
   are test fixtures and do not define C's production API.
4. Before each `run_turn`, persist/reserve the turn and request under the existing
   root ledger. TurnAuthorizer must check the actual claim/input revisions,
   membership, generation, cancellation, deadlines and request reservation in
   current storage for both `request` and `result` phases. Returning exactly true
   is required; missing authority fails closed. No storage transaction may await
   the provider. This B runner does not allocate, settle or reset a budget.
5. Persist WorkerTurn and its request record, including failures, before any
   dispatch. Recheck the grant and current execution fence at dispatch. The
   runner returns a proposal and never invokes a tool handler.
6. For handoff, implement HandoffHost over immutable candidate metadata and
   durable broker checks. Its authorization callback verifies actual candidate
   hashes, changed paths, target, claim/input revision and current publication
   authority. Commit publication through A's existing authority path; pass the
   result to D's trusted scoring and persist the resulting state separately.

The authorizers/resolvers are trusted host dependencies, not callbacks supplied
by an HTTP client or model. Unavailable authorization stops execution. Local
registry uniqueness does not establish crash recovery, durable exactly-once IO,
claim arbitration or cross-process exclusion.

## Consequences and explicit gaps

The original worker and CLI remain reproducible with no dependency or upstream
edits. Tests can exercise the B boundary independently while A/C integration is
unavailable. A single teammate can execute two independent fixture assignments
without sharing mutable context, grants, providers or request identities.

The replay emits six legal v1 decisions: read, write, Python check, artifact
publication, handoff and result. It makes six fake model requests and simulates
three tools in memory. It executes zero real tools, does not evaluate acceptance
and cannot satisfy the complete RFT-05 gate. Scripted success remains labeled
`scripted_fake_tools`; failing checks remain failures in D's scoring tests.

Live DeepSeek/HKGAI support is deferred to its separate integration gate. The
frozen Action accepts only FakeProvider; enabling live execution would require a
separately agreed baseline change or approved additive worker implementation.
No provider credentials are read and no live requests are made here. Reviewer
execution, input-revision updates, notes, recovery, browser UI and human delivery
acceptance retain their Week 3 or other-owner assignments.

Verification and observed limitations are recorded in the
[Member B Week 2 acceptance record](../acceptance/week-02-member-b.md).

## November 16 integration follow-up

The context above describes the November 14 entry state. Develop now includes
Member C PR #11 at `9832a71aeaf9eddbe09aa12b6cabf96ef34f4479`, including its
registry, broker, result and path-policy modules. Their presence does not wire
this B adapter replay to the production broker: the demo still uses three
explicitly simulated tools and makes zero real tool calls. Durable A/B/C/D
integration and actual Docker acceptance remain pending. C's four deferred
boundary fixes remain tracked in issue #12.

The original baseline manifest remains unchanged. The separate
[develop synchronization record](../acceptance/week-02-member-b-develop-sync.json)
pins the exact README and provenance-manifest changes from the authorized sync.
The baseline checker accepts those changes only when that record is explicitly
selected; all frozen files and other original entry files remain protected.
