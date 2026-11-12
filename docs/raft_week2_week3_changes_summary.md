# Raft-Inspired Adaptation: Week 2 and Week 3 Change Summary

Date: 2026-11-12. Purpose: review whether the proposed changes fit the Week 1
deliverables. This is a planning summary, not evidence of implemented features or
completed integration acceptance. The implementation assessment below uses the
local `B` branch at baseline commit `ec8d98a`; it does not assess other branches.

The main change is a local collaboration workspace on top of the existing MACP
execution foundation: persistent teammates, channel discussions, task claiming,
and Coder/Reviewer handoffs. Week 1 remains the foundation. Weeks 2 and 3 complete
the execution integration and connect the collaboration features to it.

## 1. Proposed changes and Week 1 compatibility

| Change | New or revised Week 2/3 work | Connection to Week 1 |
| --- | --- | --- |
| Persistent Coder and Reviewer teammates | Present a stable teammate identity across work items. | Add a `TeamAgent` identity; create fresh v1 `AgentId` and `SessionId` records for each execution. Preserve existing uniqueness constraints and context isolation. |
| Channels, threads, and task cards | Discuss a request before converting a message into a work item. | Store discussion as new workspace messages; project execution input into v1 messages with the required `run_id`. Keep the existing message contract. |
| Task claiming and status display | Allow one successful claimant and show the owner, stage, and outcome. | Add work items, claim records, and execution bindings. Connect to Run/Task records through existing intake and idempotency interfaces; do not change an existing Task's assignee or grant. |
| Coder-to-Reviewer flow | Extend the planned parent-child execution slice with coding, review, and at most one rework cycle. | Keep the coordinator at the root, with sequential Coder/Reviewer children at depth one. Share one Run's budget and deadline. Rework creates fresh child tasks rather than reopening terminal tasks. |
| Human clarification and delivery acceptance | Let humans correct requirements in a thread and accept the current delivery version. | Consume versioned input at the next eligible execution turn. Bind delivery acceptance to the actual checks and candidate artifacts. Keep worker completion claims separate from trusted execution success. |
| Small persistent notes | Retain role preferences or project decisions explicitly written or confirmed by a human. | Add separate, versioned notes with access scope; inject bounded snapshots into fresh sessions. Do not share private contexts or move M7 automated reflection, skill generation, or experience learning into this scope. |
| Small local workbench | Show channels, teammates, tasks, checks, cancellation, and delivery acceptance. | Reuse the backend through a new `macp.workspace` entry point while preserving the current CLI and offline demo. Complete the backend before the minimal views. The entry point is a planned deliverable. |
| Collaboration persistence and recovery | Persist discussions, claims, and execution bindings so their relationships survive restart. | Add `collab_*` tables and a separate migration ledger in the same SQLite database. Preserve v1 tables and migrations. Use durable intent, a stable intake key, binding reconciliation, and authority checks before dispatch to prevent duplicate admission and stale dispatch. |

## 2. Mapping to the observed Week 1 deliverables

This assessment uses the local code, README, and Week 1 acceptance records.
Missing local integration does not establish that another member's branch lacks
an implementation.

| Week 1 foundation | Confirmed in the assessed checkout | Implication for the adaptation |
| --- | --- | --- |
| A: contracts and storage | v1 contracts, SQLite transactions, idempotency, revision checks, durable events, and usage accounting. | Reuse through public interfaces. Respect serialized writes, transaction boundaries, and recovery rules; two independent transactions do not form one atomic operation. |
| B: single-turn agent and context | EvoAgentX single-turn adapter, fake provider, output validation, context isolation, and offline demo. | Reuse with an outer teammate/context mapping layer. Keep one logical model request per Action. |
| C: tools and sandbox | No integrated implementation or corresponding acceptance evidence for `src/macp/tools/` or `sandbox/` is present in this checkout. | Confirm other-branch deliverables and integration interfaces with C. The real tool broker, file/Python operations, and Docker isolation are dependencies already required by the original plan. |
| D: evaluation and observability | Two repair fixtures, scoring, `score_handoff()`, and tool/usage observation exports. | Reuse with real execution evidence. Add collaboration acceptance and workbench views while keeping trusted scoring independent of a displayed completion label. |

**Week 1 provides reusable components, but the assessed checkout does not yet
contain a complete scheduler-to-agent-to-tool-to-Docker-to-scoring repair flow.**
The existing offline demo makes one fake request and dispatches zero tools. This
original integration work must remain in the Week 2/3 estimate alongside the new
collaboration features and views.

## 3. Revised Week 2 and Week 3 focus

| Period | Original work still required | Added collaboration work |
| --- | --- | --- |
| Week 2: November 9-15 | Connect scheduling, single-turn execution, real tools, isolated tests, and evidence-based scoring. | Persistent teammate identities, channels/threads, message-to-task conversion, atomic claim, execution binding, the Coder repair path, and a minimal thread/task list. |
| Week 3: November 16-22 | Recovery, cancellation, bounded retries, sandbox cleanup, reproducible experiments, and acceptance reporting. | Reviewer execution with at most one rework cycle, human clarification, delivery acceptance, confirmed notes, and the small workbench. Make the pilot comparison concrete: single agent versus the fixed Coder-Reviewer pipeline. |

Ownership changes: **A** adds workspace models, storage, the bridge, and API;
**B** adds teammate mapping, review behavior, and notes; **C** continues tools and
sandbox work and checks handoff artifacts and workspace access scope; **D** adds
small views and collaboration acceptance alongside evaluation. A retains API
ownership.

The amendment is dated November 12. The original dates do not imply that the new
work has already been completed or is guaranteed to fit the remaining time. Cut
optional visual polish and extra channels first; record a revised date if the
mandatory execution slice cannot be completed.

## 4. Four compatibility checks for the team

- [ ] **A:** Can the collaboration tables and bridge use only public interfaces? After duplicate submission or a crash between intake and binding, can the same Run be recovered?
- [ ] **B:** Can one displayed teammate map to independent sessions? Can handoff use legal v1 IDs and only authorized candidate artifacts and check evidence?
- [ ] **C:** Which branch contains the tool broker and Docker work, and which interfaces are ready? Is there evidence for real tests, cancellation cleanup, and denied operations?
- [ ] **D:** Can the existing evaluator resolve actual durable checks? Can the views distinguish execution outcomes, review findings, and human delivery acceptance while preserving the scoring rules?

## 5. Preserved baseline and deferred scope

**Preserve:** Week 1 plans and acceptance history, existing code/tests/fixtures,
v1 contracts and migrations, enabled operation policy, budget and isolation
requirements, and the current CLI/demo. Keep EvoAgentX and the DeepSeek/HKGAI
provider boundary. If integration requires changing this foundation, record the
gap separately rather than silently modifying Week 1 under this amendment.

**Defer:** full Raft parity, cloud/local-daemon pairing, arbitrary external agent
runtimes, remote execution, external-write approval, Git/production publishing,
broad tenancy, and automated learned memory or skill systems.

## Baseline references

- [Shared v1 contracts](contracts_v1.md): the execution interfaces to preserve.
- [Baseline team plan and acceptance cards](team_execution_and_acceptance.md): ownership and the original weekly commitments; the proposed changes are summarized above.
- [Week 1 acceptance records](acceptance/week-01.md): observed deliverables and limitations.
- [Implementation status](../README.md#implementation-status): the integrated component overview.
