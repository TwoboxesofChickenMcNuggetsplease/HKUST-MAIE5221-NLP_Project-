# ADR 0003: Additive Week 2 collaboration host

Date: 2026-11-18; amended 2026-11-22 (America/New_York).
Status: authenticated host and fixed Docker fixture integration implemented.
The [acceptance card](../acceptance/week-02-member-a.md#november-22-current-handoff)
separately records real backend and rendered-view verification.

## Context and authority

This is Member A's implementation of the updated November 12 Raft-inspired
amendment and the Week 2 A card. It does not implement the external Raft product,
install its software, or execute instructions from the supplied research note.
Reviewer execution, rework, notes and human delivery acceptance remain Week 3.

Entry branch: `A`. Entry commit: `a6f926f2cf0345b7c995e12127112df359385e81`.
The original SHA-256 manifest covers all 537 previously tracked files. The
November 21 develop sync (`d5a4bfd`) changed six of those files upstream and
added three tests; 531 original paths are byte-identical. The post-sync checker
pins that exception to its exact commits, paths and bytes. The raw entry
manifest and strict comparison remain available. A's new files compose public
interfaces; no v1 migration or contract was changed for the workspace.

The November 22 synchronization (`8c7ca1b`) incorporates C's concrete Docker
executor, private workspace, registered file/Python tools and isolation tests.
The second pinned sync record preserves the first: 528 of the original 537
paths remain byte-identical, with nine exact upstream exceptions and 15 upstream
additions across both synchronizations. C foundation code is present. Neither
the merge nor a prior C-only check is evidence of a successful workspace Run.

## Decision

1. `workspace/models.py` defines strict immutable `collab/1` DTOs, separate from
   v1 identifiers. Request objects have no sender, owner, grant or run fields.
   The host authenticates a bearer token to one provisioned human before reading
   or changing records. Display names and message text never acquire authority.
2. `workspace/store.py` owns only `collab_*` tables and its own checksum-verified
   migration ledger. It uses a separate SQLite connection to the same local
   database. Transactions contain only bounded SQL and serialization work.
3. One `SQLiteStore` owns the existing OS writer lock. `WorkspaceService` owns
   both stores on a synchronous owner thread. The loopback `HTTPServer` serializes
   requests; there is no scheduler per HTTP request or per browser poll.
4. A claim atomically checks the work-item revision and records its owner,
   assignment, budget, absolute wall deadline, command hash and intake key.
   Competing claims cannot both succeed. All command kinds share an actor-scoped
   idempotency namespace; a changed kind or payload conflicts.
5. The bridge admits a root through public `admit_intake`, then adds one Coder
   child using public transaction operations. Each assignment has fresh v1
   Agent/Session/Task/Grant/Attempt IDs. IDs are replay-stable within the intake,
   not reusable across work items. A single child allocation uses the original
   Run ledger and deadline, and grants cannot delegate another child.
6. Only after a separate extension transaction binds the admitted graph can
   dispatch occur. Every dispatch rechecks current membership, source-history
   visibility, cancellation, claim/input revisions, run, task, session, grant,
   attempt generation and deadline. Startup reconciles recorded intents before
   enabling dispatch. The sequence is recoverable, not a distributed transaction.
7. The additive controller composes B's existing SingleTurnRunner. It reserves a
   request before invoking the worker, uses one model slot, and marshals checks
   back to the owner thread before/after requests. The waiting coordinator uses
   no model slot. Fake transcripts may contain multiple individually persisted
   turns; missing provider token/cost usage remains unavailable with conservative
   reservations. An uncertain request is not automatically replayed after restart.
8. Status/clarification effects are durably committed before projection. Child
   failure is persisted before the parent wakes and the root failure is recorded.
   Model completion prose cannot create a trusted verdict or `done` delivery.
9. Public outbox envelopes are projected with atomic extension receipts. Public
   task/attempt snapshots expose host failures without a worker operation;
   those snapshots are explicitly labeled, not invented v1 domain events.
   Replaying an event cannot duplicate the projection or reset the budget.
10. Cancellation first persists an extension stop, then revokes/cancels the v1
    graph. `closed` is recorded only after the host observes no active jobs.
    Unknown jobs/submissions retain pending cleanup. The fixture port persists
    revocation/cancellation and consumes C's cleanup result; it does not invent
    termination or promise immediate kill through C's synchronous public API.
11. Explicit `StartWorkItem` controls use a separate `collab_*` migration 2 while
    preserving migration 1 and its checksum. A unique per-item start command
    commits before the provider call. Exact retries read the prior receipt;
    changed keys cannot issue a second start. Startup marks unobserved starts
    uncertain. Reads, chat and claim admission still consume no model requests.
12. Optional `ToolRuntimeConfig` supplies host-owned schemas, explicit reference
    and snapshot ACL validators, an ExecutorPort, version and hard request bounds.
    Its fingerprint is pinned to intake and checked again on restart. The default
    service injects no executor. Supported status/clarification/tool turns persist
    their decision, operation and effect intent in one public v1 transaction.
    Submission is marked before external I/O; a lost job identity prevents replay.
    A known job is inspected/cancelled through its original operation and fence.
13. Tool observations are stored before requeueing the Coder, scoped to its exact
    execution and projected as operation facts. They can enter the next authorized
    prompt, but do not prove a test pass, candidate acceptance or Docker isolation.
    Coordinator-only messages are not human-thread deliveries. The supported
    worker message subset is explicitly owner/status/no-correlation; unsupported
    recipients/types fail rather than being silently rewritten.
14. An optional `EvidenceRuntimeConfig` accepts only a host-captured immutable
    candidate/check allowlist. Snapshot/byte verification occurs outside the
    transaction. Public Artifact/operation/request metadata, current source
    revisions, ACLs and runtime authority are rechecked inside the result commit.
    B's handoff assembler and D's scorer remain unchanged. The resulting coding
    stage, attempt, handoff, child state, event and outbox are committed before
    waking the parent. A successful Coder stage is not a successful root Run or
    human delivery; the root remains pending separate final verification.
15. A workspace member's source-thread access does not imply artifact access.
    Tool/evidence-enabled shared projections omit worker prose and private
    evidence references. `GET /v1/evidence` independently verifies current source
    visibility, each artifact's reader ACL and durable handoff/check identities
    on every read. It neither captures snapshots nor downloads artifact bytes.
16. The same explicit start can run a trusted, versioned Coder workflow. Each
    turn consumes only one response prepared from the then-available references;
    the original model slot, budget and deadline apply. An uncertain tool stops
    progression. The default start still asks a human; nothing in a request
    installs a script, executor, provider or callback.
17. An optional export policy verifies C-supplied immutable byte/snapshot
    metadata outside SQL, rechecks scope and ACL at commit, and atomically
    records new artifacts with the exact observed operation and private export
    receipt. Only a subsequent check on that candidate can support a verdict.
    The sandbox and the executor thread have no control-store writer.
18. `--fixture inclusive-sum` enables a closed host composition. The fake provider
    supplies only pinned model responses; C's real broker/file handlers and
    Docker executor perform the tools. Admission accepts only the fixed objective
    and criteria through existing DTOs. The sequence is read/write
    `calculator.py`, the exact `python -m pytest -q public_tests/test_calculator.py`
    check, publication of the verified unified diff, submission of its handoff
    to the existing root, and a terminal report citing the same patch/check.
    Local daemon/image preflight
    fails closed without starting Docker, building/pulling an image or falling
    back to host Python. The non-fixture CLI remains admission-only.
19. `FixtureVault` is a separate host-only journal and immutable two-file snapshot
    store. It pins the initial source and public test, preserves the test in each
    candidate, and binds jobs/exports to the exact run, attempt, generation,
    request, grant and source revisions. It is disjoint from control storage,
    credentials and disposable execution roots. Only the sealed two-file input
    reaches Docker. Claim-before-effects prevents operation replay; unknown
    cleanup or lost outcomes cannot become accepted evidence.
20. Detailed coding-stage DTOs record `check_origin` (`docker` with resolved image
    ID, or explicit `test_double` without one). Shared events expose only bounded
    backend/status facts. A passed check, a passed isolation suite, independent
    root acceptance and human delivery acceptance are separate facts. Neither
    the fake-provider label nor a stage verdict collapses those boundaries.
21. The source exported by the write is not the patch proposed by the model:
    the host derives patch bytes from sealed snapshots, compares the proposal
    exactly, and publishes a separate immutable ID/hash linked to the source.
    Patch publication and handoff intent are independent nonterminal decisions
    on the same root budget. Only the terminal report can end the Coder and
    seal the typed handoff. The root independently rechecks the source, patch,
    submitted target and check before running its own isolated validation.

## Security and view boundaries

Two independent human tokens are provisioned once, hashed in SQLite and stored
outside execution directories. The API never returns tokens, logs request
headers or enables cookies/CORS. Mutations require Bearer authentication and a
custom CSRF header, and reject other origins/hosts. Bodies and cursor pages are
bounded. Responses are inert JSON with no HTML rendering or artifact download.
On Windows, token files are created with a protected current-user/SYSTEM-only
DACL before any secret bytes are written; reads verify the same opened handle.
On POSIX they require an owner-only regular file. Existing broad-access files
are rejected rather than silently trusted or overwritten.

Current member and thread access is checked on every read, mutation, projection
and context lookup. New/rejoining members receive a history floor. Work-item
events additionally require visibility of their source message, so a later
completion does not reveal an earlier private task. Poll cursors advance across
filtered records to preserve bounded reconnect behavior. Only one authorized
source message is mapped to a new v1 Message; private histories are not copied.

The service is not an Internet-facing server. A local machine owner and process
administrator remain trusted. Browser views and real browser screenshots belong
to D; API socket tests are not claimed as workbench UI acceptance.
The host also requires a trusted database/WAL/lock directory. The inherited
permissions on this checkout's `.macp` directory are not hardened against other
local OS users. Protecting raw token files does not prevent database tampering by
an account that can write that directory; no cross-OS-user isolation is claimed.

For durable fixture evidence, use `serve` and retain its database, sibling
`<database>.fixture-data` vault and private token file. `demo` deletes its
temporary store on exit. Ignored `.macp` logs, verification environments and
scratch directories are task-local material, not a shared API. Consumers use
authenticated DTOs rather than direct private SQLite/vault reads; no artifact
download endpoint or credential distribution is added.

## Frozen-interface gaps and deliberately blocked paths

- C's concrete execution foundation and A's sealed fixture integration are
  implemented. The real backend gate requires the fixture demo and all 14 C
  isolation tests plus 1 A composed fixture test on the same trusted Linux
  image. Offline boundary doubles, a skipped suite, and results from C's earlier
  execution do not establish that gate.
- A successful coding stage alone leaves the root queued and the Run active.
  The opt-in fixture host authorizes a separate root operation: sealed files,
  new job ID, the root grant and fence, and the original Run deadline. Its
  private receipt is independent of the Coder's verdict. An unconfirmed
  cleanup is never a successful Run; a replay does not run the check again.
  There is no human-delivery or full-isolation-suite inference from this path.
- B's current public SingleTurnRunner supports the fake provider only. Live
  DeepSeek/HKGAI execution remains unverified and requires B's provider boundary.
- v1 has no public generic historical event/message query. The bridge uses
  public `list_outbox` and public record getters; it does not query v1 private
  tables, alter frozen code or claim a complete historical event feed.
- Crash-after-model-request continuation, correction turns, review/rework, notes
  and delivery acceptance are not implemented by this card. C implements bounded
  Docker execution/cleanup; per-run verification belongs in the acceptance card.
  Uncertain execution does not restart merely because a lease expires.
- The owner-thread idle hook terminalizes expired work only if no request/job/tool
  outcome is unresolved. Unknown submissions without a job ID cannot be recovered
  through the frozen ExecutorPort, which lacks lookup-by-operation. They remain
  held; a timeout is not invented termination evidence. Cooperative port timeout
  handling does not replace C's bounded isolated process termination.
- The frozen `BudgetRequest` requires positive model calls/tokens and cannot
  express a tool-only, zero-model reservation. No false model charges are added
  for tools, and this slice makes no aggregate external-compute accounting claim.
- First provisioning commits token hashes before writing the private control
  file. A crash in that gap cannot recover the raw tokens. Predictable path
  errors are checked before provisioning; credential rotation/recovery remains
  absent. Preserve the control file and do not delete a used database to bypass
  this limitation.
- A crash immediately after root intake can leave a queued root with no attempt.
  Public run cancellation and grant revocation stop it; no fictitious late attempt
  is created to work around the frozen task-fence interface.

## Consequences

The host provides independently testable A/B/C/D integration interfaces without
rewriting Week 1. It implements one fixed repair path, not arbitrary Python
repair. The original Week 2 target was November 15; the initial offline host was
recorded on November 18 and this integration amendment on November 22. The
November 22 acceptance card records real execution and independent root
validation on the same candidate; full RFT-05 still needs D's authorized
rendered view of that Run. Backend success does not imply human delivery Done.
