# MACP Contracts v1 Integration Guide

These contracts define validated values and integration interfaces. They do not
implement the scheduler, SQLite store, provider calls, Docker execution, or trusted
acceptance evaluator. The implementation plan and team acceptance cards remain the
sources for those runtime requirements.

## Validation and ownership

`ContractModel` uses strict types, immutable records, forbidden extra fields, and
validated copies. Python callers supply tuples for tuple fields; JSON arrays are
accepted through JSON validation. Datetimes must explicitly identify UTC. Parsing
a host record establishes its shape, not the authority or truth of its contents.

Validated `call_tool` decisions and their argument envelopes retain the host
validation context as private, nonserialized metadata. Their `model_copy()` calls,
including deep copies and updates, revalidate against the same current tool
registry and reference checks, then repeat policy and authorization checks. A
copy never inherits an earlier permission decision. Copies made from a
structural-only storage context without authorization fail closed; reconstruct
and admit that proposal with a current `DecisionContext` before using it. Typed
tool arguments must match the exact registered class and pass strict validation;
supplying an already constructed model does not bypass these checks.

| Module | Host-owned values | Model-visible proposals |
| --- | --- | --- |
| `domain.py` | Run, accepted Task, Attempt, AgentSession, effective Grant, Artifact, BudgetReservation, and Usage identities and authoritative state | TaskSpec, ScopeRequest, and BudgetRequest request work or limits; host admission binds identities and effective authority |
| `decisions.py` | Operation policy, registry contents, authorization callbacks, run policy version, and later operation identity | One discriminated `kind` with only its typed `args`; tool arguments use a registered closed schema |
| `messages.py` | Immutable envelope identity, authenticated sender, authorized recipients, channel sequence, timestamps, routing, and system events | Requested message body, message type, existing references, and destinations must pass broker checks |
| `handoff.py` | Task/attempt/generation binding, artifact hashes, observed checks, worker exit reason, and verified references | Narrative, unresolved issues, requested next action, and candidate references are proposals, not acceptance evidence |
| `ports.py` | Transaction, execution, provider, outbox, claim, receipt, event, and request records | No direct model access to ports; admitted proposals enter only through host-built commands |

Never accept an authoritative host record directly as model output. Model text
cannot authenticate a sender, issue a grant, choose an execution generation,
establish a measured result, or set a trusted successful outcome. The host must
validate current scope and references even after structural validation succeeds.

## Identifier contract

Except for OperationId, identifiers use `<prefix>_<uuid4hex>`. The UUID portion is
exactly 32 lowercase hexadecimal characters without hyphens, with version 4 and
the RFC variant. Its pattern is
`[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}`. No trimming, case conversion, prefix
substitution, or fuzzy matching is performed.

| Type | Prefix |
| --- | --- |
| ProjectId | `project` |
| UserId | `user` |
| HostId | `host` |
| RunId | `run` |
| TaskId | `task` |
| AttemptId | `attempt` |
| SessionId | `session` |
| AgentId | `agent` |
| GrantId | `grant` |
| ArtifactId | `artifact` |
| ResourceId | `resource` |
| ChannelId | `channel` |
| MessageId | `message` |
| CorrelationId | `correlation` |
| OperationId | `operation` |
| ProposalId | `proposal` |
| SnapshotId | `snapshot` |
| HandoffId | `handoff` |
| RequestId | `request` |
| ReservationId | `reservation` |
| UsageId | `usage` |
| LedgerId | `ledger` |
| EventId | `event` |
| DispatchId | `dispatch` |
| JobId | `job` |
| VerdictId | `verdict` |

`ID_PREFIXES` records this mapping. `PrincipalId` accepts only UserId, AgentId,
SessionId, or HostId; `OwnerId` uses the same union.

`derive_operation_id(attempt_id, turn_index, command_index)` returns `operation_`
followed by the lowercase SHA-256 digest of canonical ASCII JSON
`[attempt_id,turn_index,command_index]`, using compact separators and no trailing
newline. Indices are nonnegative integers; booleans and numeric strings fail.
Arguments are deliberately excluded from this identity: storage separately
compares the canonical argument hash and rejects changed arguments under an
existing operation ID.

ProfileId and VersionId are registered names, not generated UUID identities. They
use `[A-Za-z0-9][A-Za-z0-9_.-]{0,127}`. A valid name such as `coder_v1` must still
resolve in the host profile registry. Valid syntax does not imply registration or
permission. Resource paths likewise remain subject to actual workspace checks;
RelativePath validation alone is not a sandbox.

## Task acceptance and execution state

`TaskSpec` is an unaccepted proposal. It contains a requested profile, objective,
acceptance criteria, authorized-input candidates, requested capabilities/resources,
budget, deadline, and dependencies. It contains no new task, session, grant, or
execution identity. The host resolves the profile and references, computes the
grant intersection and root-budget allocation, and creates an accepted `Task`.

Every accepted Task requires `assignee: SessionId` and `grant_id: GrantId`. These
bindings cannot be null or changed through validated copies. Task ownership,
dependency edges, and agent ancestry are separate relationships. Full graph and
cross-record validation belongs to host admission and storage.

The exact Task states are:

```text
queued
running
waiting_for_children
waiting_for_message
waiting_for_tool
waiting_for_human
validating
paused
cancelling
succeeded
failed
cancelled
```

Attempt states are exactly `pending`, `running`, and `ended`. The independent
`exit_reason` records `completed`, `retryable_error`, `host_restarted`, `cancelled`,
or `failed`. An ended attempt requires an exit reason. A worker's `completed`
reason does not set Task `succeeded`; trusted acceptance must establish success.

Session and reservation implementation states remain private details in
`internal.py`. Do not freeze, publish, or export public `SessionState` or
`ReservationState` aliases as part of this contract version.

## Decision errors and the frozen run policy

| Error code | Meaning |
| --- | --- |
| `invalid_decision` | Malformed JSON/schema, unknown fields or kind, invalid or unknown references, invalid tool arguments, unavailable validation prerequisites, or mismatched policy version |
| `unsupported_operation` | A structurally valid registered operation is disabled by the run's pinned policy |
| `unauthorized` | A valid enabled operation lacks current authority, or host authorization cannot be established |

No error repairs a permission, recipient, identity, enum, or tool name. Rejection
has no execution side effect. A later bounded correction is a separate persisted
and budgeted turn, not an internal second model call.

DecisionContext requires an explicit tool argument schema and reference-validation
callback for every tool. That callback resolves tool-specific references against
the supplied registry and must return exactly true before the policy and authority
checks. Missing callbacks, lookup failures, and unknown references are invalid
decisions. A tool with no references still registers an explicit validator.
Arguments must use recursively closed, strict, frozen models and immutable tuples;
mutable lists/mappings and unordered collections are rejected. Resource authority
is checked separately and again immediately before dispatch.

`configs/macp/mvp_policy_v1.json` enables `spawn_subagent`, `send_message`,
`wait_for`, `call_tool`, `publish_artifact`, `submit_handoff`, `report_result`, and
`ask_human`. The complete decision union can represent other planned operations,
but the MVP policy does not enable them. `Run.policy_version` is mandatory and
must match the loaded OperationPolicy version. Freeze the policy for the run;
editing a policy file must not silently change an existing run's permissions.
The runtime must also enforce the MVP depth limit and effective grants.

## Unknown usage and reservations

Actual `input_tokens`, `output_tokens`, `total_tokens`, and `actual_cost` remain
null independently when the provider does not report them. Request timing is also
nullable until observed. Never fill an unavailable value with zero or derive a
missing actual token field from other fields. Known totals must be consistent
with known components. Fake usage is labeled separately from live observations.

Estimated token/cost fields are separate. A populated estimate requires source,
method, and version; it cannot replace an actual value. A monetary amount requires
a currency. An aggregate with missing contributors must not present a partial sum
as complete measured usage.

BudgetReservation actual calls, tokens, and cost follow the same null rule. An
unknown charge retains its hold in a reserved or uncertain state. Settlement or
release requires reconciliation and known call/token charges; an existing cost
hold additionally requires its actual monetary charge. A zero charge is valid
only when the host knows no charge occurred. Parent and child allocations debit
one root ledger; nested request holds must not double-count their child allocation.

`StorageTransaction.record_usage()` accepts a complete observation snapshot, not
a sparse patch. While its reservation is reserved or uncertain, a persisted
request attempt may receive previously unknown token, cost, timing, currency, or
error observations. Existing known values cannot change or become null; request
attribution, model, start time, and estimate fields and provenance remain fixed.
The usage source may advance from unavailable to the matching provider or fake
source, never the reverse. Replays and supplemental observations retain the first
`usage_id` and one row per physical request attempt, even if a replayed or
supplemental observation supplies another usage ID. Supplements remain
accounting-only after an execution generation changes; they grant no permission
to start or publish work. Once a reservation is settled or released, only an
exact replay is accepted.

Request settlement and parent-allocation settlement reconcile actual monetary
amounts against their underlying observations or children. Complete amounts
must sum exactly in one currency; missing amounts cannot be reported as a
complete scalar total. Fully observed mixed-currency totals cannot be settled;
no implicit currency conversion is performed. A reservation may settle known
calls/tokens with unknown cost only when neither it nor any ancestor has a
monetary hold. Otherwise, descendants with unknown costs must remain open for
reconciliation. When no currency was known at reservation time, settlement may
bind it to newly observed cost evidence; a known currency cannot later be
changed. Zero is an actual amount and therefore requires evidence, not a
default for missing contributors. An empty child allocation has zero calls and
tokens, cannot claim a nonzero cost, and must record zero cost to release any
monetary hold.

## Idempotency, generation fences, and deferred responsibilities

Idempotency answers whether the same accepted command or delivery was seen before.
Intake uses authenticated project/owner scope and `client_request_id`, retaining a
request hash and the same resulting run/task mapping. Turns use
`(attempt_id, turn_index)`; effects add `command_index` and the derived operation
ID. Operation fingerprints reject changed arguments. Message consumption uses
`(consumer_id, message_id)`. Stable event/dispatch identities, delivery claims,
and consumption receipts prevent duplicate accepted delivery effects. Provider
accounting identifies each physical attempt by request ID and attempt index.

Generation fencing answers whether a producer still owns current execution.
Attempt generation, Task current generation, and ExecutionFence must agree with
authoritative storage. Task revisions use compare-and-swap to reject concurrent
stale updates. These checks are separate from idempotency: a well-formed new
operation from an obsolete generation is still rejected. Artifact publication,
handoff acceptance, and effect dispatch must repeat current grant, deadline,
cancellation, and generation checks.

StorageTransaction specifies atomic task/event/budget/mailbox/outbox commits,
foreign-key and transition checks, immutable bindings, and replay behavior. Slow
model/tool/network effects run only after commit. Outbox claims need conditional
updates and lease checks; consumer receipts commit together with their state
effect. Lease expiration requires reconciliation and confirmed cleanup, not an
immediate competing writer. The SQLite implementation enforces the local
persistence boundary; runtime scheduling and external-effect reconciliation are
separate responsibilities. The schemas alone do not provide these guarantees.

ExecutorPort requires isolated execution and cleanup. ProviderPort represents one
request attempt with no hidden retries, correction, tool execution, or provider
fallback. Live configuration may target only DeepSeek or HKGAI; `fake` denotes an
offline test implementation. Human-facing artifacts remain Markdown/plain text.

## Local integration environment

Use Python 3.11 and Pydantic 2 for the supported development setup. Pydantic is
already declared in the project dependencies; these contracts add no dependency.
Offline validation needs no provider credentials, endpoint request, Docker job,
or `.env` read. Test execution results belong in the associated acceptance record;
this guide makes no claim that a runtime gate or live integration has passed.
