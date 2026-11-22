# Member C — Week 3 acceptance

**Scope owner:** Member C (tools and isolation)
**Branch:** `C`, based on `develop` at `4467509` (week-2 merged) plus the week-2
follow-up commit `7c7d383`
**Date:** 2026-11-22
**Status:** implemented and executed on this host, including 20 new real-Docker
integration cases. Items that were not run are named in §6.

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
| `tests/macp/integration/test_workspace_artifact_scope.py` | 11 cases, no container needed |
| `tests/macp/unit/test_week3_cancellation.py` | 18 cases |
| `tests/macp/unit/test_week3_snapshot.py` | 23 cases |
| `tests/macp/unit/test_week3_quota.py` | 10 cases |
| `tests/macp/unit/test_week3_scope.py` | 10 cases |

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
| At the publication lock, before commit | `CANCELLED`; the workspace is not modified |
| After a non-candidate handler returns | Downgraded to `ok=False, error_code=CANCELLED`, output kept |
| Deadline passed during the handler | Downgraded to `DEADLINE_EXCEEDED` with `timed_out=True` |

`exit_code` is never rewritten: it reports what the process did, while
`timed_out` reports the budget verdict. Conflating them would erase the
distinction the evaluator keys on.

### 2.3 Container-side enforcement

The job runs as a foreground `docker exec` with both pipes drained by reader
threads, so a chatty job cannot block on a full host pipe. The main loop polls
the token and the deadline every 100 ms instead of blocking for the whole job.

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

## 4. Immutable candidate transfer

`WorkspaceSnapshot` is a frozen capture: construction re-verifies every entry's
size and SHA-256, the total, and the manifest digest, and the content mapping is
a `MappingProxyType`. A snapshot cannot be edited by mutating a field or a bytes
object, and an inconsistent one cannot be constructed.

* `capture(workspace)` reads the tree once.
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

## 6. Verification

Environment: macOS darwin/arm64, Docker client and server `29.8.0`, image
`macp-sandbox:week2` (`sha256:d72efc3a…`, linux/arm64).

```bash
python -m pytest -q -m sandbox tests/macp/integration/test_tool_timeout.py \
    tests/macp/integration/test_tool_cancellation.py \
    tests/macp/integration/test_workspace_escape.py \
    tests/macp/integration/test_workspace_quota.py
```

**23 passed**, none skipped.

```bash
python -m pytest -q -m sandbox tests/macp/integration
```

**37 passed, 41 deselected** — the 23 above plus the 12 week-2
isolation cases and 2 broker cases. No container with
`label=macp.sandbox=1` remains afterwards (`0`).

```bash
python -m pytest -q
```

**1113 passed, 29 skipped, 37 deselected**. The skips are 26 PowerShell-only
bootstrap cases and 3 Windows-only device-name cases; none is a sandbox pass.

| Suite | Cases |
| --- | --- |
| `test_tool_timeout.py` | 4 |
| `test_tool_cancellation.py` | 4 |
| `test_workspace_escape.py` | 11 |
| `test_workspace_quota.py` | 4 |
| `test_workspace_artifact_scope.py` | 11 |
| `test_week3_cancellation.py` | 18 |
| `test_week3_snapshot.py` | 23 |
| `test_week3_quota.py` | 10 |
| `test_week3_scope.py` | 10 |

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

### 6.2 RFT contribution

The week-3 evidence IDs C is responsible for. The flows themselves belong to A,
B and D; this column is only what the tool and isolation layer contributes.

| RFT | C's contribution | Evidence |
| --- | --- | --- |
| RFT-06 | The Reviewer receives an immutable, verifiable candidate; a candidate cannot be edited or silently truncated in transfer; artifact and note reads are refused unless the grant names the resource | `test_week3_snapshot.py`, `test_workspace_artifact_scope.py` |
| RFT-08 | A teammate's note is readable only through a grant that names it, and only as inert text; an unlisted note is denied before the handler runs | `test_workspace_artifact_scope.py` (note cases), `test_week3_scope.py` |
| RFT-10 | Cancellation removes the container, so a late spawn or late result has nothing to run in and nothing to publish; a cancelled or timed-out run never publishes; an unresolved cleanup is reported rather than hidden | `test_tool_cancellation.py`, `test_tool_timeout.py`, `test_week3_cancellation.py` |

## 7. Not run and known limits

* **Host-handler interruption is cooperative.** The broker cannot pre-empt a
  Python handler that never polls. The container path is different: the job is
  executed as a container process, and stopping it removes the container.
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
