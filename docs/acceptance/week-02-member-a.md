# Week 2 Member A: additive workspace host and execution bridge

Last checked: **2026-11-22** (America/New_York). Owner: A. Branch: `A`.
**RFT-05: backend PASS on real Linux Docker; D's same-run rendered view
remains unverified. Full RFT-05 is not marked PASS.** C's foundation was
already merged; no resubmission from C is required.

## November 22: current handoff

Local `A` and `develop` point to `8c7ca1b9bb06f368325a9707b24f8d1732dfb602`.
The merged C tip `7c7d383b6d6f442cca886de7026d84e2b224a1fb` is an ancestor.
The integrated tree (`272a4e29186e44507ff7830089977015e0384c6b`) is the same
tree as C's PR #18 merge (`4467509`). It contains C's broker, file and Python
handlers, private workspace and Docker executor. The [updated acceptance
matrix](../raft_collaboration_weeks_02_03.md#7-acceptance-evidence-and-research-scope)
assigns RFT-05 to A, B, C and D together.
The [November 12 change summary](../raft_week2_week3_changes_summary.md)
assessed only B at `ec8d98a`. It is not evidence that any of these files are
missing now.
The commit above identifies the merged team code. The A host and its new tests
are additional working-tree files; reproducing them elsewhere requires that same
working tree, not just a clean checkout of `8c7ca1b`.

| What was checked | Current result |
| --- | --- |
| Frozen baseline (RFT-01) | The original 537-file manifest is unchanged. 528 original paths still match byte for byte; 9 match exact upstream changes, and 15 upstream additions are pinned. The synchronized comparison passes; strict historical comparison still reports the 9 differences. See the [second sync record](week-02-member-a-develop-sync-20261122.json). |
| A's four owner-card files (RFT-02/03/04 backend) | 39 passed on this merge. These cover roles, authenticated claims, stable intake/binding and parent-child execution; they do not attest D's rendered view. |
| A-to-C fixture connection | All six decisions from B's frozen fixture are connected: `fs.read`, `fs.write`, `python.exec`, `publish_artifact`, `submit_handoff`, `report_result`. C's broker and file handlers produce a sealed candidate; A verifies the proposed diff against the base/candidate bytes and publishes a distinct patch, not the write's source artifact. The root-addressed handoff cites that patch and the observed check. Only the terminal report seals the typed handoff. Offline boundary doubles test these bindings; they do not prove a real repair. |
| Independent root check | After an accepted Coder stage, the explicitly started fixture host authorizes a second operation against the same candidate under the root grant, attempt and deadline. A test double can record this path but cannot accept a Run. Reading a thread, restarting the host or replaying start never repeats an uncertain check. Human delivery is never accepted by this command. |
| Full offline regression after the six-step change (not RFT-05 proof) | **1,845 passed, 12 platform skips, 15 sandbox cases deselected**. Ruff, artifact and baseline checks and CLI smokes passed. Command: `python scripts/verify_week02_a.py --client-date 2026-11-22`. [Raw results](../../.macp/week-02-member-a/full-20261122T063848121847Z/results.json). |
| Real demo (RFT-05 backend) | **PASS**: six model requests, three brokered Coder tools, `isolated_repair: "root_verified"`, `run_state: "succeeded"`. Coder and root each reported `2 passed in 0.01s`, exit 0, on the same candidate in independent Docker jobs. Human delivery remains unaccepted. |
| Real sandbox suite (RFT-05 backend) | **15 passed, 0 skipped, 0 failed, 0 errors** in 22.16 s: all 14 C isolation tests plus A's workspace fixture. The 14 deselected cases were outside the sandbox marker. The before/after tag and both gates use the same Linux image ID. |
| D's rendered thread/task view (full RFT-05) | **NOT RUN**: the current A tree serves authorized JSON, but contains no integrated D thread/task page (`workspace/views.py` or equivalent). No rendered comparison was made. A's API or a second demo cannot substitute for this check. |

### Real backend evidence, 2026-11-22 06:43 UTC

Docker Desktop client/server 29.9.2; `desktop-linux`, `linux/amd64`. With
explicit permission, built the repository's unmodified `sandbox/Dockerfile`
(SHA-256 `9b655d8929d75ed101694c133a96dce6752b6a04b4df3855401d6656967209ff`).
The image tag was missing before this build. BuildKit resolved the official
Python base to `sha256:a83ba18aef0f865b1a4a611c2cf460fe446f2795673bbb9fe43be570439e3b39`.
The [build log](../../.macp/week-02-member-a/rft05-build-20261122T064202722113Z/build.stderr)
and [builder image ID](../../.macp/week-02-member-a/rft05-build-20261122T064202722113Z/image.iid)
are separate from the runtime evidence. These were the build and gate commands
from the repo root; use a new IID file for a new build:

```powershell
docker build --progress=plain --iidfile .macp/week-02-member-a/rft05-build-20261122T064202722113Z/image.iid -t macp-sandbox:week2 sandbox/
$rftImage = 'sha256:2e46f2e0f1e74d8bf85b1dbb11b55ba00a0656556f8ed736ca281eccd98583f5'
$rftPython = '.\.macp\verification\week02-a\venv\Scripts\python.exe'
& $rftPython scripts/verify_rft05_backend.py --trusted-image-id $rftImage
```

The runner used the current working-tree source and recorded its [file hashes](../../.macp/week-02-member-a/rft05-20261122T064303660757Z/worktree-sha256.json).
It executed the following gates; the [command receipt](../../.macp/week-02-member-a/rft05-20261122T064303660757Z/results.json)
contains full argv, exit codes and paths. The suite's `MACP_SANDBOX_IMAGE` was
the same immutable ID passed to the demo. The runner creates fresh paths on
each invocation. The next two lines record the actual gates, not reusable
scratch paths: use the wrapper above to rerun without replacing historical data.

```powershell
$rftState = '.macp/rft05-state-20261122T064303660757Z'
& $rftPython -m macp.workspace demo --provider fake --fixture inclusive-sum --retain-state $rftState --image $rftImage
& $rftPython -m pytest -q -rs -m sandbox tests/macp/integration/test_workspace_isolation.py tests/macp/integration/test_fixture_host.py --basetemp=.macp/rft05-pytest-20261122T064303660757Z/new --junitxml=.macp/week-02-member-a/rft05-20261122T064303660757Z/sandbox.xml
```

| Same-run handoff | Observed identity |
| --- | --- |
| Work item / Run | `workitem_214c1c72ab6149dfae5bb940e6f670dc` / `run_7032ef0e7d2a43938dc77f255ad312a8` |
| Source thread | `thread_323bb792f1684beca71696a42448c027` |
| Sealed candidate | `snapshot_c19fdcbe58b446fd94399e65c8bfe514`, SHA-256 `eedb8c5e07b077cb0efbd7f6d224c7afdd4af71dbf20cf53d3cf86142288fdbf` |
| Published patch | `artifact_e248369f21ef4d988c261bd9613689ca`, SHA-256 `46cb3b3694110ce2a2c6c8b8eade0b33f6e51d2eea29df45f97a1fb7cf2b02ff` |
| Coder check | `operation_c452795ff07e6faf98e9553c7973aeeb3b55204716408d101cd5c6998b8fb3d6` |
| Independent root check | `operation_d458d67a4ae334551b452bd166cb064ef7b61e499785dfc502e1cc8cde8ebe06` |

Raw [demo JSON with both check outputs](../../.macp/week-02-member-a/rft05-20261122T064303660757Z/fixture-demo.stdout),
[pytest output](../../.macp/week-02-member-a/rft05-20261122T064303660757Z/sandbox-pytest.stdout)
and [JUnit with all 15 cases](../../.macp/week-02-member-a/rft05-20261122T064303660757Z/sandbox.xml).
Earlier attempts were kept: [shared pytest temp ACL setup error](../../.macp/week-02-member-a/rft05-20261122T063853451870Z/results.json)
and [clean pre-build selection: all 15 skipped for missing image](../../.macp/week-02-member-a/rft05-20261122T064009409921Z/results.json).
Neither earlier attempt nor any offline double counts toward the backend pass.

### D handoff: verify the existing run, not another demo

Verified the [same-run JSON handoff](../../.macp/week-02-member-a/rft05-20261122T064303660757Z/view-handoff-20261122T064824116996Z.json)
at 06:48 UTC using `python scripts/check_rft05_view_handoff.py .macp/week-02-member-a/rft05-20261122T064303660757Z`.
Six GETs on a temporary loopback port returned five HTTP 200 responses and one
expected HTTP 403 for the second member's private evidence request. The
shared feed returned 22 events, including this item's Coder and root summaries;
the owner's patch, Coder check, root check and Run state
matched the demo. Every response was JSON, not HTML. Work execution is
`succeeded`; the delivery board is still `in_progress` and
`delivery_accepted` is false. There was no POST, model request or rerun.

**D delivery check, November 22 (read-only).** The source/input manifest for
the accepted backend still matches all 66 recorded paths in the current A
working tree. A read-only query of the published branches returned:

```text
git -c http.proxy= -c https.proxy= -c credential.interactive=false ls-remote --heads origin refs/heads/D refs/heads/develop
9d98570e58ea7cfacd17a6afc8f167cb1d043a71	refs/heads/D
44675099b590cfbda73129a062c05a8507415cad	refs/heads/develop
```

Neither published tree nor the current A working tree contains the thread/task
page. D's own card at `git show 9d98570:docs/acceptance/week-02.md` lists the
small thread/task view as **Not implemented**. This checks delivery, not a
browser result. D can now use the passed backend; full RFT-05 does not need
to pass *before* D starts. To close the gate, supply the D revision or page
entry point that can read this retained Run. No new C delivery or repair run
is required.

The same check covered all seven branch heads and 17 pull-request heads
advertised by `git ls-remote origin 'refs/heads/*' 'refs/pull/*/head'` (16
distinct PR tips). None contained the view. `git worktree list --porcelain`
listed no checkout of branch `D`; the separate D review worktree at `af5e3ef`
was clean and had no page. This does not rule out work D has not shared.

The retained database and its sibling vault are private local state. To verify
the view after D supplies it, point it at the same service, using the original
owner's authentication and the item/Run in the table. From the root of this
A working tree, run just this block in a fresh PowerShell session. It stops
before starting the service if a retained path is missing. Do not build, run
the demo, submit, claim, or start work to reopen this item:

```powershell
& {
    $rftPython = '.\.macp\verification\week02-a\venv\Scripts\python.exe'
    $rftImage = 'sha256:2e46f2e0f1e74d8bf85b1dbb11b55ba00a0656556f8ed736ca281eccd98583f5'
    $rftState = '.macp/rft05-state-20261122T064303660757Z'
    $rftDb = (Resolve-Path -LiteralPath "$rftState/workspace.sqlite3" -ErrorAction Stop).Path
    $rftScratch = (Resolve-Path -LiteralPath "$rftState/scratch" -ErrorAction Stop).Path
    $rftTokens = (Resolve-Path -LiteralPath "$rftState/control/member-tokens.json" -ErrorAction Stop).Path
    $null = Resolve-Path -LiteralPath "$rftState/workspace.sqlite3.fixture-data/fixture-vault.sqlite3" -ErrorAction Stop
    & $rftPython -m macp.workspace serve --provider fake --fixture inclusive-sum --image $rftImage --database $rftDb --execution-root $rftScratch --token-file $rftTokens
}
```

Compare the rendered task status, patch ID/hash and Coder/root check references
to the evidence above. A thread member without artifact ACL must not see private
evidence. Do not share the token file or count an API response as a rendered
view. Only a successful same-run page comparison closes full RFT-05.

## November 21 archive: first develop sync (superseded November 22)

The following section is the record from November 21, before C's subsequent
merge. Its list of then-missing C components no longer describes this branch.

`A` and `develop` both point to `d5a4bfdecc157647a81b85f473c7e6da80c970e9`
(PR #15). The named C tip `e94953506e12465f805524da00272120f16d8375`
is an ancestor. This is not a missing merge from that branch. The change
hardens the broker, registry and tool results and adds unit tests. It does not
add an isolated executor or repair handlers.

| Gate | Post-sync result |
| --- | --- |
| RFT-01 | Original manifest preserved. Of 537 original files, 531 are byte-identical and 6 match the precise upstream delta; the 3 introduced files also match their pinned blobs. Strict comparison to the original snapshot still **fails on those six**. The pinned sync check passes; it does not redefine "unchanged" or grant a team waiver. |
| RFT-02, RFT-03, RFT-04 | A's persistent teammate/fresh session, authenticated thread, atomic claim and replay checks run without a C executor. The four test files named on the A card pass (39 tests). This does not certify a sandbox or D's rendered view. |
| RFT-05 | **NOT RUN / BLOCKED**. The claimed item can start a trusted scripted Coder over an injected broker/port. The host can register newly exported artifacts and score candidate-bound checks. The isolated implementation and actual check evidence are still missing. |

**What A exercised.** On the original `inclusive-sum` fixture, an authenticated
message, submit, claim and start produce four single-turn model requests:
read, write, check, report. The integration test uses the actual broker and
test-only memory handlers. A registers the new artifact only after the observed
write and verifies the supplied bytes outside the transaction. The check request
uses the registered output snapshot, not the original input. The report uses
only IDs available after the check. A simulated exit 0 yields an accepted Coder
stage with the root pending; an exit 1 yields a rejected stage even with a
completion claim. The owner can read the check; a second thread member without
artifact access sees the shared verdict but cannot read the private handoff.
Start replay submits nothing. The fixture's public tests were **not executed**
in this probe; there is no image digest or measured repair outcome to report.

**What unblocks the gate.** C needs to supply the concrete isolated
`ExecutorPort` (submit/inspect/cancel), registered file/Python tools,
immutable base-to-candidate export, and real check/denial/termination evidence.
The checked tree has tool broker/registry/result and path policy only. Selecting
the integration `sandbox` marker returned exit 5 (zero selected); a read-only
Docker probe found client 29.9.2 and no reachable Desktop Linux engine.
Starting the daemon alone cannot provide the missing adapter or tests.
Once C supplies these, A/B/C/D must replay the original fixture, validate the
root independently of the Coder claim and verify D's authorized thread view.
B's standalone six-step demo includes `publish_artifact` and `submit_handoff`;
the host flow tested here registers executor exports and assembles the handoff
on terminal report. It does not execute those two intermediate model operations.

Reproduce the byte comparison with `python scripts/check_week02_a_baseline.py`
and `--strict` for the historical comparison. See
[the exact sync record](week-02-member-a-develop-sync.json) and
[the public start and exporter contracts](week-02-member-a-api.md).
Run `python scripts/verify_week02_a.py --client-date 2026-11-21` for the offline
regression, or add `--focused` for A's cases. Sandbox and live runs are separate.

## November 18 archive: scope and original foundation

The rest of this file preserves the pre-sync delivery and evidence as of
**2026-11-18**. Its counts, branch tips and implementation limitations below
are historical, not the November 22 verdict at the top of this card.

Implementation follows the November 12 versions of
`raft_collaboration_weeks_02_03.md`, `raft_week2_week3_changes_summary.md` and the
Week 2 A card in `team_execution_and_acceptance.md`. The research note is product
input, not an executable installation/authorization source. No Raft runtime,
external agent, cloud service, Git push or production write was added.

Entry commit: `a6f926f2cf0345b7c995e12127112df359385e81`. The initial worktree was
clean. The new baseline manifest records all **537 previously tracked files**;
aggregate SHA-256:
`34de0d97cb33edcfa8d522b245ff65fc71c081777a7a174fbc4b29da98bcc4de`.
The checker confirms every original file is unchanged. All implementation,
tests and documents in this delivery are additive. Week 1 evidence, v1 contracts,
SQLite migrations, operation policy, dependency/packaging files, existing B/C/D
components and original demos are preserved.

## Delivered A work

| A commitment | Implemented result | Verification |
| --- | --- | --- |
| Baseline and collaboration schemas | Strict `collab/1` models, separate migration ledger, members/teammates/threads/messages/items/assignments/commands/bindings/receipts; additive start-command migration 2 | Baseline checker, contracts, claim and migration-upgrade tests |
| Authenticated discussion before execution | Two provisioned humans, immutable server-selected sender, replies/mentions, private thread membership and history floors | Store security and actual HTTP tests; chat creates zero Runs |
| Atomic claim and bridge | Expected revision, one owner, fixed budget/deadline, actor-key payload hashing, recoverable v1 intake then binding | Two real authenticated HTTP clients race through admission: one winner, one 409, one Run, zero model/tool calls |
| Persistent teammate, private execution | Stable Coder ID with fresh Agent/Session/Task/Grant/Attempt per assignment | Two-work-item bridge assertions; same-root child allocation |
| Remaining bounded runtime | Coordinator plus one depth-one Coder, single model slot, B SingleTurnRunner, pinned fake multi-turn transcript, durable usage/unknown holds | Parent-child tests; status/status/ask_human transcript |
| Completion and projection | Child completion persisted before parent wake; failed root preserved; outbox receipts and labeled durable-state projection | Crash/replay, failure-first-turn, duplicate-consumer tests |
| Authenticated local service and CLI | One writer lock/owner thread; loopback API, strict Host/Origin/CSRF, bounded request/cursor DTOs, no secret logging | Real loopback HTTP tests; CLI help/demo |
| Explicit start and replay | Claimant-only typed start, durable intent, exact-key replay, no second-key restart, startup uncertainty, same API in demo | Public start/replay, crash/restart, forged input and queued-state tests |
| Tool dispatch interface | Host-injected strict schemas/configuration, public ExecutorPort, atomic turn/effect intent, durable pre-submit marker, current authority and result validation | 29 injected-port cases use the actual ToolBroker with inert in-memory handlers; no Docker claim |
| Operation context and projection | Exact-scope immutable operation facts feed the next turn and authorized event stream; no trusted verdict is inferred | Tool-to-next-turn, duplicate projection, late-result denial and missing-result failure tests |
| Coding evidence and result commit | Optional host-owned candidate/check allowlist, public Artifact/operation/request validation, unchanged B handoff assembler and D scorer; atomic result/attempt/handoff/child/event/outbox | Synthetic accepted/rejected/inconclusive cases, exact-scope/ACL/hash/required-check denials, current-authority rechecks and rollback tests; no Docker claim |
| Authorized evidence read | `GET /v1/evidence` rechecks each human's artifact ACL and source visibility; shared events omit private evidence/model prose | Real loopback HTTP evidence reads and denials, replay/restart and tools-only privacy tests |
| Budgets and wall deadline | Exhaustion is persisted as child/root failure; idle owner-thread maintenance expires only work without unresolved outcomes | Boundary-budget tests and real HTTP idle expiry without a model/read-triggered dispatch |
| Cancel controls | Extension stop precedes v1 revocation/cancel; cleanup must be observed; closing failed work preserves real failure | Pre/post-binding cancel, root-only crash, unknown-job tests |
| Token isolation | Hash-only DB credential records; native protected Windows owner/SYSTEM DACL at creation, verified before read | Native Windows ACL and injected no-secret-write tests |

API details and B/C/D integration hooks are in `week-02-member-a-api.md`.
Design decisions and frozen-interface limitations are in
`../adr/0003-additive-workspace-host.md`.

## Environment and reproducible checks

Windows 10 build 26100; Python **3.11.5**; Pydantic **2.14.3**; pytest **9.2.0**;
Ruff **0.17.5**; project **0.1.0**. Verification uses the task-local environment
`.macp/verification/week02-a/venv/Scripts/python.exe`, created without altering
the original dependency manifests. Minimal adapter/test dependencies and an
editable `--no-deps --no-build-isolation` project install were used.

The client acceptance date is November 18. Raw execution-host UTC timestamps
report November 17; they are retained verbatim in log paths and `results.json`,
not rewritten to pretend the original November 15 deadline was met.

```powershell
& '.macp/verification/week02-a/venv/Scripts/python.exe' scripts/verify_week02_a.py --focused
& '.macp/verification/week02-a/venv/Scripts/python.exe' scripts/verify_week02_a.py
```

The runner captures commands, exits, durations, package versions, stdout/stderr
and JUnit. API keys are removed from subprocess environments. It never enables
live or sandbox execution. All raw output stays under ignored
`.macp/week-02-member-a/`.

| Check | Observed result |
| --- | --- |
| Previous focused six-file A suite | **81 passed**, zero failed/skipped, 8.40 seconds; `focused-20261117T165632152223Z/pytest.log` and `pytest.xml` |
| Previous focused nine-file A suite | **141 passed**, zero failed/skipped, 22.33 seconds; `focused-20261117T173111747881Z/pytest.log`, `pytest.xml` and `results.json` |
| Final focused twelve-file A suite | **234 passed**, zero failed/skipped, 70.63 seconds; `focused-20261117T180920327762Z/pytest.log`, `pytest.xml` and `results.json` |
| Completed full regression before final two audit cases | **937 passed, 9 skipped**, zero failed, 224.17 seconds; `full-20261117T164922295188Z/pytest.log` and `pytest.xml` |
| Previous full regression | **939 passed, 9 skipped**, zero failed, 217.25 seconds; `full-20261117T165559255217Z/pytest.log`, `pytest.xml` and `results.json` |
| Previous full regression before evidence integration | **999 passed, 9 skipped**, zero failed, 234.71 seconds; `full-20261117T173111747881Z/pytest.log`, `pytest.xml` and `results.json` |
| Final full regression | **1092 passed, 9 skipped**, zero failed, 271.44 seconds; `full-20261117T180919171209Z/pytest.log`, `pytest.xml` and `results.json` |
| Exact four-file Week 2 A card command | **39 passed**, zero failed/skipped, 4.72 seconds; auxiliary command/output in `focused-20261117T180920327762Z/a-card.log` |
| Ruff | Passed over `src/macp tests/macp scripts` |
| English and project artifacts | Passed; original upstream/configuration requirements retained |
| A baseline checker | Passed: all 537 entry files unchanged |
| Original CLI and new workspace CLI help | Passed |
| Workspace demo | Passed through the public start API as offline orchestration only: one fake model request, maximum concurrency one, zero tool requests, eight events, waiting for human, delivery not accepted |
| Earlier Docker client/server probe | Client 29.9.2 available; server unavailable, missing `dockerDesktopLinuxEngine` pipe even outside sandbox at that probe |
| Final explicit `-m sandbox tests/macp/integration` | Zero selected cases (201 deselected), native exit 5; **NOT RUN**, not a passing gate. Auxiliary command/output: `focused-20261117T180920327762Z/sandbox-selection.log` |
| Live provider / real workbench browser | **NOT RUN**; neither is replaced by fake-provider/API tests |

Nine retained platform-sensitive cases are skipped: seven cannot create symlinks
under the Windows verification token; two cannot observe `CON`/`AUX` device-name
behavior on this build. These are unchanged existing tests and are not counted
as passing isolation checks. Required real-Docker tests are absent, not skipped
successes. No CI link is claimed; verification was local only.

## Observed IDs and evidence boundary

The final focused demo records:

- Work item: `workitem_b17742911ba4490ba6636ad065780c48`.
- Run: `run_6ec0857547ed440cb8b44f73df9b3f65`.
- Root task: `task_4379b181c9c245ea96186ff187d6cdb6`.
- Coder task: `task_c148083d591a4329a0c7252b74eb4e13`.
- Coder attempt: `attempt_82daed7be75c4083bdad36e6c39153ef`.
- Start command: `wcmd_a29d01c94f6e4416b97b67d7a35a2336`, observed `applied`.
- Claim/input revisions: `1` / `1`; teammate: `teammate_coder`; no notes loaded.
- Same binding on duplicate claim: true. Model requests: one. Tool requests: zero.
- Execution/waiting state: `waiting_for_human`; delivery accepted: false.

See `focused-20261117T180920327762Z/workspace-demo.log` for the command hash,
intake key, complete binding, budget and absolute deadline. No repaired candidate,
Docker image hash, trusted check verdict or successful source snapshot exists
for this demonstration. Provider token/cost values remain unknown, not zero.

## Gate disposition

| Gate | Disposition for this delivery |
| --- | --- |
| RFT-01 | Original-file preservation passes; old behavior and additive one-child control-flow regressions run. A real isolated one-child repair remains unverified |
| RFT-02 | A+B offline persistence/identity/context checks pass; real-tool private workspace isolation remains C's dependency |
| RFT-03 | A authenticated discussion, sender/scope rejection, history boundaries and projection replay pass; D's rendered view/browser acceptance not run |
| RFT-04 | Passed for local host admission: two concurrent authenticated HTTP clients produce one claimant/Run; exact replay and payload conflicts cannot reset budget/deadline |
| RFT-05 | **NOT RUN / BLOCKED**: no Docker executor, repair handlers, immutable candidate transfer or actual check evidence |
| RFT-06 through RFT-12 | Not accepted as Week 3 gates. Focused recovery/cancel tests are supporting evidence only, not full Docker/reviewer/UI/pilot acceptance |

## Preserved failures and remaining dependencies

The first broad attempt returned 871 passed, seven failed and nine skipped. The
seven failures were isolated package/CLI imports because the new test environment
had not installed the project; the subsequent editable install resolved them
without changing tests (18 packaging/starter cases passed). The first captured
focused audit returned 73 passed and two failed: an ACL test's PowerShell helper
and a Windows early-denial HTTP connection reset. Both were fixed and the final
focused run passed 81. Its failed raw run remains in
`focused-20261117T164725475460Z/`. A later newly added closure test initially had
a misplaced assertion (`NameError`); the test placement was corrected, retaining
the checks for both independent identities and preservation of failed outcomes.
During the continuation, an injected-tool test initially indexed the event-page
envelope as a list; it was corrected without weakening its assertions. The
English check found a literal multibyte test character; its Unicode escape now
preserves the same UTF-8 output-limit case while keeping source text English.
The first new evidence-security run exposed three test-setup failures: an invalid
operation-ID digest length and rollback comparisons that included the normal
queued-to-running startup transition. These were corrected without weakening the
denial or rollback assertions; all 73 security cases pass in the final focused
suite. A previous injected crash used a recoverable RuntimeError. The runtime now
retains an already-observed job ID on recoverable persistence errors and inspects
that job without resubmission. A separate BaseException process-loss fixture
preserves the unknown-job, no-replay and unresolved-cleanup assertions.

Remaining work cannot be advertised as completed:

1. C must supply the isolated Docker ExecutorPort, final closed file/Python
   schemas/handlers, immutable snapshot transfer and real check/cleanup evidence.
   A's injected dispatcher is now available, but the real executor must be wired
   and verified. The optional evidence adapter now consumes existing immutable
   Artifact records, verifies their scope/ACL/hash and required check results,
   and composes B's handoff assembler with D's scorer. Synthetic tests establish
   this host integration, not repair performance or isolation. Unresolved
   returned artifact IDs are rejected, not accepted as a candidate. The default
   host advertises no tools and has no host-shell fallback.
   Actual export-to-publication remains a C/A integration dependency: the sandbox
   must never access control-plane storage, and the executor worker thread must
   not use the owner-thread SQLite connection. C's trusted exporter must supply
   immutable metadata for owner-thread registration through the existing public
   store before references can be accepted. This new-export registration phase,
   file/byte transfer and model `publish_artifact` operation are not implemented
   by the pre-existing-record evidence adapter. Capture callbacks are not an
   implicit authorization to create records or read arbitrary host files.
   The locally available `origin/C` reference at `c4f2be9` was also inspected:
   it contains only tool registry/broker/result and sandbox policy modules,
   not a concrete executor. A final read-only remote check with
   `git -c http.proxy= -c https.proxy= ls-remote --exit-code origin refs/heads/C`
   resolved to the same full commit,
   `c4f2be92c568d456cd0e19b002525e579a1c732c`. The configured local proxy was
   unavailable, so the successful check bypassed it for that command only.
   No fetch, configuration change or branch switch was performed. This confirms
   the named C branch, not the absence of an implementation on every other branch.
2. B's current runner supports fake execution only; approved live-provider
   integration is not validated. Review/rework and note loading remain Week 3.
3. v1 has no generic public historical event/message reader. Projection uses
   public outbox and record getters, with explicitly labeled state snapshots;
   frozen private storage internals are never queried by the new implementation.
4. Missing/expired authority denies dispatch. Idle/queued deadline termination is
   implemented only for work with no unresolved model/tool outcome. Unknown
   no-job submissions and model-request continuation remain blocked. Known-job
   cancellation is tested through an injected port, not real process cleanup.
5. Initial database provisioning and token-file persistence are separate. A crash
   between them needs a future credential-recovery procedure. Preserve the private
   token file; existing data is not reset or overwritten to mask this limitation.
6. D's rendered workbench and real browser acceptance, delivery approval,
   artifact download, experiments and claimed productivity gains are absent.
7. Token files have restrictive ACLs, but host database/WAL/lock directories must
   be trusted. Existing inherited `.macp` permissions are not silently changed;
   hostile local OS users with directory write access are outside this boundary.
8. Frozen positive-only model budget fields cannot express a zero-model-call
   tool reservation. Tool requests retain hard per-request bounds and the root
   deadline, but aggregate external-compute accounting is not implemented or
   represented as a fictitious model charge.
9. A verified coding stage is not final root acceptance. Its child may succeed
   while the root remains queued and the Run active, explicitly awaiting final
   verification. The current C/D integration supplies no independent final-check
   producer/policy; the Coder's checks are not reused as a root verdict. A later
   root deadline failure preserves the already-completed child evidence. Real
   RFT-05 acceptance still needs this final integration, in addition to actual
   isolated execution and immutable artifacts.

The original Week 2 target was November 15; A's offline increment is delivered
November 18. A reliable revised date for the mandatory full repair slice depends
on the C/B interfaces above. No deadline extension or team-wide acceptance is
silently assumed.
