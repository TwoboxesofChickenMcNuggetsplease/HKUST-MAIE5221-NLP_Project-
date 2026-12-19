# Member C — Week 3 acceptance

**Scope owner:** Member C (tools and isolation)
**Branch:** `C`, based on `develop` at `4467509` (week-2 merged) plus the week-2
follow-up commit `7c7d383`
**Date:** 2026-11-22
**Status:** implemented and executed on this host, including the week-3 review
rounds. Items that were not run are named in §7, and the four environment-bound
failures on this machine are named in §6.

Week 3 for C, as assigned in the plan (§19.2):

> Harden malformed-input handling, workspace escape denial, output/workspace
> quotas, timeout and cancellation cleanup, and process-tree/container
> termination. Check that interrupted jobs cannot publish uncommitted or stale
> workspace snapshots.

---

## 1. Delivered

| File | Purpose |
| --- | --- |
| `src/macp/sandbox/cancel.py` | `CancelToken`, `NullToken`, `current_token`, `is_cancelled`, `cancellation_scope` |
| `src/macp/sandbox/docker.py` | cancellation-aware execution loop, `cancelled` on the result, `SANDBOX_CANCELLED`, run no longer outlives its envelope |
| `src/macp/tools/broker.py` | token installed for the handler, cancellation accepted as a token or a source, post-run cancellation/deadline verdicts |
| `src/macp/tools/python_tool.py` | forwards the token to the executor; one `CANCELLED` code reaches the caller |
| `src/macp/tools/snapshot.py` | `WorkspaceSnapshot`: immutable candidate, manifest, `verify_against`, `materialize` |
| `src/macp/tools/protected.py` | `artifact.read` / `note.read` over injected read-only stores |
| `src/macp/tools/workspace.py` | whole-tree quota, file-count limit, `usage_bytes`, `file_count`, `reserve` |
| `src/macp/tools/registry.py` | `resource_kind` on `ToolDefinition`, wired into the shorthand binding |
| `src/macp/tools/file_tools.py` | `QUOTA_EXCEEDED` distinct from `WORKSPACE_ERROR`; cancellation checked before a write |
| `src/macp/sandbox/policy.py` | `max_workspace_files` |
| `tests/macp/integration/conftest.py` | shared real-daemon fixture; skips name the missing prerequisite |
| `tests/macp/integration/test_tool_timeout.py` | 4 cases, `-m sandbox` |
| `tests/macp/integration/test_tool_cancellation.py` | 4 cases, `-m sandbox` |
| `tests/macp/integration/test_workspace_escape.py` | 11 cases, `-m sandbox` |
| `tests/macp/integration/test_workspace_quota.py` | 4 cases, `-m sandbox` |
| `tests/macp/integration/test_python_inputs.py` | 2 cases, `-m sandbox` |
| `tests/macp/integration/test_workspace_artifact_scope.py` | 11 cases, no container needed |
| `tests/macp/unit/test_week3_cancellation.py` | 28 cases |
| `tests/macp/unit/test_week3_snapshot.py` | 28 cases |
| `tests/macp/unit/test_week3_quota.py` | 12 cases |
| `tests/macp/unit/test_week3_scope.py` | 14 cases |
| `tests/macp/unit/test_week3_inputs.py` | 15 cases |
| `tests/macp/integration/test_fixture_port.py` | 43 cases, included above |

## 2. Cancellation and timeout

### 2.1 The token contract

* `CancelToken` wraps a `threading.Event`; `cancel()` is idempotent and safe from
  any thread, and there is no reset, so one token cannot serve two operations.
* `is_cancelled` **fails closed**: a missing accessor, a raising one, or a value
  whose truth cannot be computed counts as cancelled. A broken stop signal must
  stop work, not permit it.
* Handlers keep their signatures. The broker installs the token in a
  `ContextVar` for the duration of one handler call; `current_token()` is how a
  tool reads it, and the previous value is restored afterwards, so nested
  dispatch cannot leak one scope into another.
* A token is **not** inherited by a worker thread a handler starts. That is a
  property of `ContextVar`, documented in the module rather than papered over.

### 2.2 Where the broker checks

| Point | Behaviour |
| --- | --- |
| Entry, before any lookup | `CANCELLED`, no effect |
| Immediately before the handler | `CANCELLED`, no effect |
| At the publication lock, before commit | `CANCELLED`; no bytes change and no artifact ids are returned |
| After a successful commit | The call succeeded. It is **not** relabelled: a stop that lost the race must not rewrite history |

This replaced an earlier design that checked cancellation again after the write
and downgraded the result. That produced two contradictory outcomes for the same
call — bytes changed *and* `CANCELLED` returned — and the review caught both
orderings. The rule now is that the fence under the publication lock decides
once.

`exit_code` is never rewritten either: it reports what the process did, while
`timed_out` reports the budget verdict. Conflating them would erase the
distinction the evaluator keys on.

### 2.3 Container-side enforcement

The job runs as a foreground `docker exec` with both pipes drained by reader
threads, so a chatty job cannot block on a full host pipe. The main loop polls
the token and the deadline every 100 ms instead of blocking for the whole job.

Cancellation is observed at four more points, because a stop can arrive between
any two steps: before each staged file, immediately before the main process is
spawned, before the export step, and before each exported file. A stop during
staging therefore starts no process, and a stop during export discards the whole
batch rather than returning a partial result.

Stopping a job removes the **container** first and kills the client second.
Removal is what stops the process tree, including anything the job forked;
killing only the client would leave the work running. Partial output is still
returned, and `SandboxRunResult.cancelled` lets the tool layer report
`SANDBOX_CANCELLED` instead of a generic timeout; `python_tool` normalises that
to the broker's single `CANCELLED` code.

The run also cannot outlive its own envelope: `_execute` clamps the deadline to
`now + limits.timeout_seconds` before polling. Without that clamp, comparing
against a value that is itself clamped by the envelope never reaches zero.

### 2.4 Output is bounded on the host, not by an in-container file

The job runs as a foreground `docker exec`; both pipes are drained by reader
threads that keep reading after the retention cap so a chatty job cannot block
on a full host pipe, and only the prefix is kept. There is no status file inside
the container, so there is no control-plane mount to protect: the earlier design
(staging gate plus `/tmp/.macp.status`, with a 64 KiB `/run` tmpfs) was removed
with the rewrite in the week-2 follow-up, and the container now mounts exactly
two tmpfs — `/workspace` and `/tmp`.

Consequence worth stating: output is **bounded by the reader, not by the
container**. A job that prints 20 MiB still succeeds (its fourth line is
discarded, not stored) and the caller receives the 4000-character prefix.

## 3. Quotas

Two independent budgets, both enforced and both measured:

| Budget | Enforced by | Failure |
| --- | --- | --- |
| Workspace bytes (`workspace_mb`) | `PrivateWorkspace.reserve` over the whole tree | `QUOTA_EXCEEDED`, nothing written |
| Workspace file count (`max_workspace_files`, default 512) | same reservation path | `QUOTA_EXCEEDED`, file count unchanged |
| Container writable tmpfs | kernel, sized `workspace_mb` | the job sees `OSError` and exits itself |

`usage_bytes()` and `file_count()` read the tree rather than a counter, so a
rejected write cannot inflate them; the quota tests assert both after a failure.

The check and the write are one critical section per workspace. Without that,
two concurrent 600 KiB writes both measured an empty tree, both passed a 1 MiB
budget, and the tree ended at 1.2 MiB; the review found exactly this. The
workspace lock covers single writes and batch publication alike, and two
concurrent tests pin it.

## 4. Immutable candidate transfer

`WorkspaceSnapshot` is a frozen capture: construction re-verifies every entry's
size and SHA-256, the total, and the manifest digest, and the content mapping is
a `MappingProxyType`. A snapshot cannot be edited by mutating a field or a bytes
object, and an inconsistent one cannot be constructed.

* `capture(workspace)` reads the tree once, in **strict** mode: a regular file
  that cannot be read aborts the capture instead of being dropped. The lenient
  read is right for staging (a vanished entry is simply not part of the input)
  and wrong for a candidate, where the snapshot and a later verification would
  drop the same file and agree — an incomplete candidate would verify as exact.
  `verify_against` uses the same strict read and reports `unreadable:<workspace>`
  rather than "no drift".
* `verify_against(workspace)` reports `changed:`/`missing:`/`extra:` markers —
  the check a Reviewer needs when a candidate may have gone stale.
* `materialize(target)` refuses a non-empty target, checks the target's quota
  and file limit before the first write, and re-verifies the result, so a
  truncated transfer fails instead of looking plausible.
* `manifest()` is JSON-safe and contains no file content; `from_manifest`
  rebuilds and re-verifies.

## 5. Artifact and note scope

`artifact.read` and `note.read` declare `resource_parameter` with
`resource_kind="artifact"`/`"note"`, so the broker's ordinary resource check
applies: a grant that names the tool but not the identifier is refused with
`UNAUTHORIZED` and the handler never runs. Unknown identifiers return a uniform
`RESOURCE_NOT_FOUND`; absence and out-of-scope are indistinguishable to the
caller, because the scope denial happens before the handler.

Notes are returned as text. A note containing `rm -rf /` is data: nothing in the
path parses or executes it, and the integration case asserts the text comes back
unchanged with `exit_code=0`.

### 5.1 Declared inputs and artifact identity

`python.run` now takes an optional `input_paths` list beside the entry script.
D's four Docker cases exposed why: the workspace held the candidate and its
public tests, but only the entry script entered the container, so `pytest`
returned 4 — not one test ran. With declared inputs, both files are staged and
the same invocation reports `1 passed`.

* each input is a **read** resource with its own grant; one unauthorised name
  refuses the whole call before anything runs;
* the same lexical rules as `path` apply, and the staged total is bounded by
  `workspace_mb`;
* the parameter is optional, so single-script callers are unaffected — the
  failing mode is kept as a test (`test_python_inputs.py`).

Artifact ids are now minted through an injectable function
(`artifact_minter`, default `default_artifact_id`). The default produces the
`artifact_<uuid4>` shape A's `OperationObservation` requires; a host with an
artifact registry passes its own so the id it registered is the id the caller
receives. Previously the tool returned `artifact_` plus a truncated SHA-256,
which is content-derived but not host-acceptable.

### 5.2 Review round 2: one effect per decision

The second review found four ways a decision and an effect could disagree. Each
fix separates "may this happen" from "record that it happened", and each has a
regression that fails without it (verified by mutation).

**Capture reads a committed tree.** `write_bytes_atomic_batch` is rollback-safe
but not a multi-file atomic snapshot: after the first `os.replace` a reader sees
new bytes for one destination and old bytes for another, and if a later rename
fails the tree is rolled back *after* that state was captured. `snapshot` now
takes `consistent=True`, which holds the workspace write lock for the whole
read; `capture` and `verify_against` use it. The regression pauses a batch
between two renames, starts a capture, and asserts the capture is still blocked
— then that it reads the rolled-back bytes.

**Identity and registration follow the publication.** The minter used to run
before the broker's fence and before the batch committed, so a recording minter
could register an artifact for a call that returned `CANCELLED` with no file.
Identity is now minted inside `commit`, after the bytes are on disk, and an
optional `artifact_registrar` runs there too. The test observes the order
`write → mint → register`, and asserts nothing is minted or registered when the
publication fails or a stop wins. `ARTIFACT_REGISTRATION_FAILED` names the one
remaining asymmetry: the bytes were published but the host registry refused
them, so they must be discarded by path.

**The shipped fixture path forwards the stop.** `python.exec` in
`FixtureExecutorPort` called `sandbox.run(...)` without a token, so a cancelled
job kept running to completion and only its result was rejected later. It now
passes a live vault token, and `LocalFixtureDocker` — the actual application
path — polls it, signals its helper, and returns the helper's own receipt. The
helper installs a SIGTERM token so C's executor removes the container and
reports `cleanup_ok`; when the platform cannot deliver a catchable signal, the
outcome is `SANDBOX_CANCELLED` with `cleanup_ok=False` rather than a claim of
clean teardown.

**Smaller corrections from the same round**

* A timed-out job whose container was not confirmed removed now reports
  `SANDBOX_CLEANUP_FAILED` while keeping `timed_out=True`; previously the
  generic failure branch hid the cleanup outcome.
* `from_manifest` validates transported content before copying it.
  `bytes([1, 2, 3])` succeeds, so converting first let an integer list pose as
  the matching file content.
* The execution budget is measured on a monotonic clock. A wall-clock
  correction no longer lengthens a running job's remaining time.
* `artifact.read` / `note.read` accept a host resolver, so a typed `Grant` that
  names a `ResourceId` can authorise an `ArtifactId`. Without one the valid
  grant is denied, which is the correct answer rather than an accident.
* `labelled_containers()` raises when `docker ps` fails instead of reading as
  "no containers", and the symlink case calls `pytest.skip()` rather than
  adding a marker to a test that has already started.

## 6. Verification

Environment: macOS darwin/arm64, Docker client and server `29.8.0`, image
`macp-sandbox:week2` (`sha256:d72efc3a…`, linux/arm64).

```bash
python -m pytest -q -m sandbox tests/macp/integration/test_tool_timeout.py \
    tests/macp/integration/test_tool_cancellation.py \
    tests/macp/integration/test_workspace_escape.py \
    tests/macp/integration/test_workspace_quota.py
```

**25 passed**, none skipped.

```bash
python -m pytest -q -m sandbox tests/macp/integration
```

**46 passed, 440 deselected**. No container with `label=macp.sandbox=1`
remains afterwards (`0`). The larger deselected count is the rest of the
repository, which is not sandbox-marked.

```bash
python -m pytest -q
```

**2104 passed, 36 skipped, 46 deselected**. The skips are 29 PowerShell-only
bootstrap cases, 3 Windows-only device-name cases, and 4 integration cases that
name a missing host prerequisite; none is a sandbox pass. Four cases fail on
this host for environment reasons, not code: `test_fixture_demo_retention.py`
(3) and `test_python_export_bridge.py` (1) walk paths under macOS `/var`, which
is a symlink, and the workspace's own link refusal rejects them. The same four
fail on a clean `origin/develop` checkout on this machine and pass in a
`/private/tmp` worktree, so they are recorded here rather than counted as
sandbox evidence.

| Suite | Cases |
| --- | --- |
| `test_tool_timeout.py` | 4 |
| `test_tool_cancellation.py` | 4 |
| `test_workspace_escape.py` | 11 |
| `test_python_inputs.py` | 2 |
| `test_workspace_quota.py` | 4 |
| `test_workspace_artifact_scope.py` | 11 |
| `test_week3_cancellation.py` | 28 |
| `test_week3_snapshot.py` | 28 |
| `test_week3_quota.py` | 12 |
| `test_week3_scope.py` | 14 |
| `test_week3_inputs.py` | 15 |
| `test_fixture_port.py` | 43 |

```bash
python -m ruff check src/macp tests/macp scripts
python scripts/check_english.py
python scripts/check_project_artifacts.py
```

All passed.

For D, `docs/acceptance/week-03-member-c.json` carries the same numbers in
machine-readable form: host and image versions, per-file case counts, the
pass/fail/skip counts of both selections, the residual-container count, and the
explicit not-run list. It is generated from the run above, not typed by hand.

### 6.1 What the executed cases actually demonstrate

| Claim | How it was executed |
| --- | --- |
| A timeout stops the job | 60 s sleep with a 1 s budget returns in seconds with `timed_out=True` |
| A forked child does not survive | job forks a 120 s child; no labelled container remains |
| Partial output survives a kill | the job prints a marker, then sleeps; the marker is returned |
| A timed-out job publishes nothing | the container writes `out.txt` before sleeping; the workspace has no `out.txt` |
| Cancellation stops a running tool | token set from another thread at 0.8 s; `cancelled=True`, no container left |
| A pre-cancelled call creates nothing | container count unchanged; `CANCELLED` |
| A cancelled run publishes nothing | job writes the artifact early, then blocks; nothing lands |
| Escape is refused on the host | `../secret.txt`, absolute paths, and an out-of-tree symlink all return `PATH_REJECTED` without echoing content |
| Escape is refused in the container | `/workspace/..` holds no host file; no Docker socket, client config, or injected secret |
| Quotas are real | 1 MiB workspace refuses the second 700 kB write; 3-file limit refuses the fourth; a 4 MiB write into a 1 MiB tmpfs fails in the job |
| Malformed input is typed | a non-string `args` entry returns `INVALID_PARAMS`, no traceback, no host path |
| Candidate transfer is immutable | editing the workspace after `capture` does not change the snapshot; `verify_against` reports the difference |
| Artifact/note scope holds | the same call succeeds with the resource in the grant and is `UNAUTHORIZED` without it |
| The container policy is what the daemon reports | `docker inspect` on the live container: read-only root, `NetworkMode=none`, `User=65534:65534`, 512 MiB memory and swap, `PidsLimit=128`, `CapDrop=[ALL]`, `no-new-privileges`, exactly two tmpfs |
| Another agent's workspace is unreachable | a file that exists only in a sibling workspace comes back as "not here"; its content never appears |
| Evaluator-private fixtures are unreachable | an absolute fixture path is refused lexically, with no I/O and no content |
| Declared inputs reach the container | without `input_paths` the same pytest call returns 4; with them it reports `1 passed` |
| A stop has exactly one outcome | before commit: no bytes, no ids; after commit: success, not relabelled |
| A stop during the quota check writes nothing | the token is set inside `reserve`, after the first fence |
| A stop between two staged files copies no more | the second `copy-in` never runs, the job is never spawned, and the container is removed |
| A stop during export removes the container | the batch is discarded *and* no container is left behind; a batch-only fix would pass the first half |
| A cancelled run distinguishes cleanup | confirmed → `CANCELLED`; unconfirmed → `SANDBOX_CLEANUP_FAILED` |
| Concurrent writers share one budget | two 600 KiB races against 1 MiB: exactly one succeeds, tree is 600 KiB |
| An unreadable file cannot vanish from a candidate | strict capture raises; verification says `unreadable` |

### 6.2 RFT contribution

The week-3 evidence IDs C is responsible for. The flows themselves belong to A,
B and D; this column is only what the tool and isolation layer contributes.

| RFT | C's contribution | Evidence |
| --- | --- | --- |
| RFT-06 | The Reviewer receives an immutable, verifiable candidate; a candidate cannot be edited or silently truncated in transfer; artifact and note reads are refused unless the grant names the resource | `test_week3_snapshot.py`, `test_workspace_artifact_scope.py` |
| RFT-08 | A teammate's note is readable only through a grant that names it, and only as inert text; an unlisted note is denied before the handler runs | `test_workspace_artifact_scope.py` (note cases), `test_week3_scope.py` |
| RFT-10 | Cancellation removes the container, so a late spawn or late result has nothing to run in and nothing to publish; a cancelled or timed-out run never publishes; an unresolved cleanup is reported rather than hidden. A runtime that dispatches through `ToolBroker` must pass the host signal as `cancellation=`; a handler called outside the broker sees `NullToken` and cannot be stopped | `test_tool_cancellation.py`, `test_tool_timeout.py`, `test_week3_cancellation.py` |

## 7. Not run and known limits

* **Host-handler interruption is cooperative.** The broker cannot pre-empt a
  Python handler that never polls. The container path is different: the job is
  executed as a container process, and stopping it removes the container.
* **A stop that loses the race does not rewrite the result.** The fence under
  the publication lock decides once; a cancellation arriving after a successful
  commit leaves the call reported as a success.
* **A stop during the batch write itself is not observed.** The decisive check
  is immediately before the write; the write itself is one atomic transaction
  and is not interruptible halfway.
* **A worker thread a handler starts does not inherit the token**; it sees
  `NullToken`. Passing the token explicitly is the caller's responsibility.
* **A symlinked artifact is followed inside the container.** The exported bytes
  are the link target's; nothing on the host is reachable that way.
* **Output is bounded by the reader, not the container.** A job may print far
  more than `max_output_chars` and still succeed; the excess is discarded, not
  stored, and the caller receives the prefix.
* **Live provider smoke (`-m live`) is not C's scope** and was not run here;
  B records it separately.
* **Linux and Windows runners were not exercised.** The evidence above is one
  host; the CI matrix still owes its own run.
* **`materialize` leaves a partial tree if a write fails.** The caller must
  discard the target; the final verification is what turns that into a failure
  rather than a plausible-looking tree.
* **Cancellation of the fixture path depends on a catchable signal.** On POSIX
  the helper installs a SIGTERM token and can report confirmed teardown. On
  Windows `terminate()` is not catchable, so the helper is stopped and the
  outcome is `SANDBOX_CANCELLED` with `cleanup_ok=False`: the host learns that
  teardown is unconfirmed instead of being told it succeeded.
* **A registrar that fails after the bytes are written leaves them on disk.**
  The call reports `ARTIFACT_REGISTRATION_FAILED` and no artifact ids; the host
  must discard the paths. Rolling back a committed batch would need a second
  transaction that this layer does not own.

## 8. Requirement trace

| Week-3 C requirement | Status | Evidence |
| --- | --- | --- |
| Harden malformed input | Met | `INVALID_PARAMS` without host content; `test_workspace_escape.py` |
| Workspace escape denial | Met | lexical rejection plus container-side checks; 8 cases |
| Output and workspace quotas | Met | bytes, file count, tmpfs; `test_workspace_quota.py` |
| Timeout and cancellation cleanup | Met | container removed before client kill; `test_tool_timeout.py`, `test_tool_cancellation.py` |
| Process-tree/container termination | Met | forked child case; no labelled container remains |
| Interrupted jobs cannot publish stale/uncommitted snapshots | Met | tool returns nothing on failure; the broker re-fences cancellation and deadline while holding the publication lock; snapshot is frozen and verify-able |
| No execution process remains | Met | every stop path removes the container; measured after each case |
| No access to another workspace, control plane, or credentials | Met | `/workspace/..`, socket, client config, environment checked in a real job |
| Typed errors without leaking host contents | Met | `PATH_REJECTED`, `INVALID_PARAMS`, `RESOURCE_NOT_FOUND` cases |
| Record the container policy actually enforced | Met | flag set in the week-2 record; executed here (`--read-only`, `--network=none`, `--user=65534`, tmpfs sizes) |
| Retain cleanup/termination, exhaustion, denial, stale-snapshot evidence | Met | §6.1, plus counts per file |
| D receives executed counts and pass/fail/not-run status | Met | §6 table; §7 lists what was not run |
| Immutable candidate transfer to Reviewer | Met | `test_workspace_artifact_scope.py` (snapshot, manifest, materialize) |
| Inert note/Markdown reads | Met | `test_a_note_is_inert_text` |
| Scope checks for artifact/note downloads | Met | `artifact.read`/`note.read` grant cases |
| A UI correction or delivery acceptance cannot enable external writes | Met by construction | no tool in this layer writes outside the workspace; the only writers are `file.write` and artifact publication, both grant-scoped |

## 9. Evidence retained

Test files above, the per-file counts, the full-suite result, the container
policy, and the two follow-up defects the week-2 audit found (see
`week-02-member-c.md` §4.5). Docker acceptance remains separate from any
provider or UI acceptance.

## 10. PR #20 follow-up: local repair and verification

This follow-up is based on PR #20 head `b34a183` (reviewed against `a6ce2a6`).
The preceding Week 3 record is historical. In particular, the signal-only
fixture teardown and the registration behavior described in sections 5.2 and
7 are superseded by this follow-up.

- The fixture parent requests cancellation through a host-only stop file and
  waits for the helper's teardown receipt on Windows and POSIX. If that receipt
  is lost, it can reconcile only the reserved container on the pinned endpoint,
  after verifying the name, image, and sandbox label. A missing name does not
  confirm cleanup if a create request may still be in flight.
- A workspace batch rechecks cancellation after preflight and after staging,
  before changing any destination. Writers and consistent snapshots of the
  same resolved root share an in-process lock. Unreadable directory and entry
  inventories fail closed rather than understating the quota.
- `python.run` validates pure, unique `ArtifactId` values before writing.
  Registration runs after all bytes are installed, while original files are
  still recoverable. A registrar exception rolls back the filesystem batch
  and returns no artifact IDs. A confirmed registry compensation returns
  `ARTIFACT_REGISTRATION_FAILED`; an unconfirmed registry state returns
  `ARTIFACT_REGISTRATION_UNCERTAIN`. An incomplete filesystem rollback has
  its own `ARTIFACT_ROLLBACK_FAILED` result. The hooks do not provide a durable
  transaction across processes; a host registrar should record the batch
  atomically where possible.
- Cleanup tests now compare full container ID sets from successful bounded
  Docker queries, and the evidence recorder requires the real fixture
  cancellation case.

Verification environment: Windows, Python 3.11.15, Docker client/server
29.7.2, Linux/amd64 image `macp-sandbox:week2` pinned to
`sha256:7d8b793bb02f36dd7fdf01ddcb38d0594d2dcf07224d2a5ffdad2a9f1ce45488`.

| Check | Observed result |
| --- | --- |
| `python -m pytest -q` | 2158 passed, 17 skipped, 47 deselected, 4 warnings |
| `python -m pytest -q tests/team_integration` | 14 passed |
| `python scripts/check_sandbox.py --image macp-sandbox:week2` | 46 passed, 1 skipped, 0 failures or errors, no required cases missing, no new residual containers |
| `python -m ruff check src/macp tests/macp scripts` | Passed |
| `python scripts/check_english.py` | Passed |
| `python scripts/check_project_artifacts.py` and `python scripts/check_upstream_baseline.py` | Passed |

In the real fixture case, a unique ready marker and `docker top` verified that
pytest was running in the identified container before cancellation. The stop
was pending until cleanup; **0.640 s** after the request, the fixture port
confirmed termination. Container
`e7cc1afb5ab85d095ad575b2e007a173796d17e230fea0bff37ff71b616a384c`
was absent, the before and after ID sets matched, and no check or export was
published. The Docker evidence recorder intentionally did not pass the full
suite gate: `test_a_symlink_out_of_the_workspace_is_refused` was skipped
because this Windows host could not create the symlink (`WinError 1314`).

Raw evidence is retained in the local PR review output directory:
`fixed-team-pytest.xml`, and `result.json` and `junit.xml` under
`fixed-sandbox-evidence/sandbox-103a530097d649d68085dd1cb269ec31/`.
No live provider, HTTP cancellation during active dispatch, or post-fix
Linux CI run is claimed. The real fixture-port cancellation result is not
full RFT-10 acceptance.
