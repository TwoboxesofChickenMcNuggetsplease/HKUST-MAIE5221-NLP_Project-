# Week 2 — Member C: Tools, Execution, and Isolation

**Owner:** chenruichao (C)
**Date:** 2026-11-17
**Branch:** `C`, based on `develop` at `d5a4bfd` (after the follow-up merge)
**Status:** Week-2 code complete and covered by offline tests. Docker execution
is implemented but **not run** on this host; the daemon is unavailable.
**Update 2026-11-21:** the daemon was started, the image was built, and the
isolation suite ran — 10 passed; see §4.4. The original statement is kept for
the record of what was true at hand-over.

This record covers the week-2 C card: registry-backed file and Python tools
that must pass through the broker, pre-execution validation of operation id,
grant, resource scope, generation, and deadline, bounded errors and output, and
an isolated Docker job with a private workspace, read-only root, tmpfs, no
network, resource limits, timeout, cleanup, and safe artifact export.

---

## 1. Scope

Delivered:

* `file.read`, `file.write`, `file.list` backed by a private host workspace;
* `python.run`, which streams the workspace into a container and exports only
  declared artifacts;
* broker generation fence and UTC deadline, checked on entry and again
  immediately before the handler;
* a Docker executor with a fixed flag set, bounded logs, timeout kill, and
  unconditional container removal;
* a sandbox image definition;
* offline integration tests for the broker path and unit tests for the
  executor's fixed flags and refusal path;
* a `sandbox`-marked suite for real isolation, which skips when the daemon or
  image is unavailable.

Not delivered (later scope):

* durable artifact storage and hashes in the shared store;
* a digest-pinned image built in CI;
* enforced interruption of a handler that ignores the broker's deadline;
* live-provider acceptance.

## 2. Files

| Path | Purpose |
| --- | --- |
| `src/macp/sandbox/docker.py` | Probe, executor, request/result types |
| `src/macp/tools/workspace.py` | Private workspace with path and quota checks |
| `src/macp/tools/file_tools.py` | `file.read`, `file.write`, `file.list` |
| `src/macp/tools/python_tool.py` | `python.run` through the executor |
| `src/macp/tools/broker.py` | Generation fence, deadline, new error codes |
| `src/macp/sandbox/__init__.py`, `src/macp/tools/__init__.py` | Exports |
| `sandbox/Dockerfile` | Sandbox image definition |
| `tests/macp/integration/test_tool_broker.py` | Deterministic broker integration |
| `tests/macp/integration/test_workspace_isolation.py` | Real Docker isolation, `sandbox` marker |
| `tests/macp/unit/test_docker_executor.py` | Fixed flags, refusal path, transfer channel, bounded reads |

## 3. Design

### 3.1 Broker ordering

`ToolBroker.dispatch` now takes optional `generation`, `expected_generation`,
and `deadline_at`. The order is:

1. operation id (type, non-blank, 256-character cap);
2. generation fence and deadline;
3. exact tool lookup;
4. tool authority;
5. JSON Schema validation;
6. resource authority on the validated snapshot;
7. availability probe;
8. re-check generation, deadline, tool authority, and resource authority;
9. handler invocation.

Steps 2 and 8 matter: a generation can advance or a deadline can pass while a
slow prerequisite runs. Step 8 refuses before any effect.

### 3.2 File tools

* Paths go through `validate_workspace_path`; traversal, absolute paths, device
  names, and symlink escapes raise before a syscall.
* Writes use `O_NOFOLLOW`, mode `0600`, and a parent re-check.
* Reads are capped at `max_output_chars * 4` bytes; listings at 1,000 entries.
* Failures are typed results (`PATH_REJECTED`, `WORKSPACE_ERROR`), not
  exceptions.

### 3.3 Python tool

* Requires `python.run` authority and a usable executor.
* Stages only the authorized script as input (bounded by `workspace_mb`).
* Command is an argv vector; the container runs `python -I -B /workspace/<path>`.
* Executor output is snapshotted and scope-checked against declared artifact
  paths. The broker re-checks live authority at publication, then the workspace
  commits the validated artifact batch atomically.
* Artifact ids are deterministic: `artifact_` plus the first 32 hex digits of
  SHA-256 over path and content.

### 3.4 Executor lifecycle

```
probe -> create idle container -> start -> exec -i (stage input)
      -> foreground docker exec (bounded host stream readers)
      -> export declared artifacts -> rm -f
```

The order is not cosmetic; two earlier attempts failed in a real runtime
because of it.

* **create**: named `macp-<12 hex>`, label `macp.sandbox=1`.
  The container's idle `sleep infinity` process keeps its tmpfs mounts alive
  between input staging and the foreground execution.
* **flags**: `--read-only`, `--init`, `--cap-drop=ALL`,
  `--security-opt=no-new-privileges`, `--network=none`,
  `--user=65534:65534`, `--pids-limit=128`, `--cpus=1.0`,
  `--memory=512m`, `--memory-swap=512m`,
  `--tmpfs=/workspace:rw,size=64m,mode=0700,uid/gid=65534,nosuid,nodev,noexec`,
  `--tmpfs=/tmp:rw,size=16m,mode=1777,nosuid,nodev,noexec`,
  `--log-driver=local --log-opt=max-size=1m --log-opt=max-file=1 --log-opt=compress=false`.
* **why staging happens after start**: the writable `tmpfs` only exists while
  the container runs. The idle process keeps it mounted while the host stages
  the authorized script.
* **why `exec` and not `cp`**: `docker cp` resolves a container path on the
  daemon side against the container root filesystem, where a `tmpfs` mount does
  not appear, so it reads and writes the wrong filesystem — it reports "no such
  file" for a file the job just wrote, and stages into the read-only root.
  `docker exec` runs in the container's mount namespace and sees the same tmpfs
  the job sees. Staging is `sh -c 'umask 077; mkdir -p -- "$1" && cat > "$2"'`
  with the bytes on stdin and the path as an argv element, never as shell text.
* **streams and status**: the workload runs as a foreground `docker exec` with
  its stdout and stderr drained concurrently into bounded host buffers. Docker's
  exec exit status is authoritative; the job cannot forge it through a shared
  status file. Streams are retained up to the output cap while readers continue
  draining, so a full buffer cannot block the job.
* **why collect before teardown**: `/workspace` is tmpfs and disappears when
  the container stops, so declared artifacts are exported after normal
  completion but before teardown. Stream bytes have already been captured by
  the host readers.
* **timeout**: a timeout in *any* step — create, copy, start, or foreground run — is
  reported as `SANDBOX_TIMEOUT` with `timed_out=True`. Losing that flag made a
  hung daemon indistinguishable from a crashed command. When execution itself
  times out, the host force-removes the container before joining readers or
  performing other diagnostics; no artifacts are published.
* **cleanup**: `docker rm -f` is attempted whenever a create was attempted, not
  only when it succeeded, because a client timeout can leave a container the
  daemon already made. Teardown is reconciled by the name we assigned: if `rm`
  fails, `docker inspect` decides whether the container still exists, and an
  ambiguous answer is reported as `cleanup_ok=False` rather than as success.
* No `--privileged`, no `--volume`, no Docker socket, no host source mount.

### 3.5 Artifact export and input path rules

Only paths listed by the request are exported. Paths use the same lexical rule
as the file tools (`validate_relative_path`): relative, canonical, POSIX
separators, no control characters, no Windows device names. A stricter,
separate rule rejected ordinary names such as one containing a space, which
made every snapshot fail even when running an unrelated script.

Each export is one file read through `docker exec … cat`, at most 8 MiB, and at
most 32 artifacts are allowed. The read stops at the byte allowance and probes
one further byte to tell "exactly the limit" from "larger than the limit", so a
huge artifact is never materialised. A declared-but-absent artifact is reported
in `missing_artifacts`; a file that exists but cannot be transferred — including
a read that returned partial bytes — is `SANDBOX_TRANSFER_FAILED`, never
"empty output".

## 4. Verification

Environment: macOS (darwin/arm64), Python 3.11 (conda `macp311`),
`pydantic 2.14.3`, `pytest 9.2.0`.

```bash
python -m pytest tests/macp/unit/ tests/macp/integration/test_tool_broker.py -q
```

Result: **1004 passed, 29 skipped**, exit code 0.

| Suite | Passed | Skipped |
| --- | --- | --- |
| `tests/macp/unit/` (all) | 984 | 29 |
| `tests/macp/integration/test_tool_broker.py` | 20 | 0 |
| `tests/macp/unit/test_docker_executor.py` (subset of the unit row) | 31 | 0 |
| `tests/macp/unit/test_week2_boundaries.py` (subset of the unit row) | 21 | 0 |
| `tests/macp/unit/test_week2_scope_and_fence.py` (subset of the unit row) | 15 | 0 |

The 29 skips are 26 PowerShell-only bootstrap cases and 3 Windows-only
device-stat cases; none is a sandbox pass.

```bash
python -m pytest -q -m sandbox tests/macp/integration/test_workspace_isolation.py
```

Result: **10 skipped**, reason: `docker daemon unavailable`.

```bash
python -m ruff check src/macp tests/macp
python scripts/check_english.py
python scripts/check_project_artifacts.py
```

All passed.

### 4.1 Self-review hardening

Before hand-over, the week-2 code was checked against the same failure
classes that caused the post-merge rounds:

- input files are capped at the workspace quota before the tar stream is
  built, so a large snapshot cannot be duplicated in memory;
- exported artifacts are capped per file and in total before being written
  back, so a hostile container cannot fill the workspace;
- every model-facing string has a schema `maxLength` (file path 4096,
  script path 256, argument 4096, artifact path 256, file content 8 MiB),
  so an oversized value is `INVALID_PARAMS` before it reaches a handler or
  a `docker` argv;
- provenance checking bounds oversized values before hashing, so no full
  copy of an unbounded tool output is allocated.

`test_tool_broker.py` covers the three new caps.

### 4.2 Second self-review pass

The first pass still left eight defects, all fixed before hand-over and each
covered by `test_week2_boundaries.py`:

| Defect | Consequence before the fix | Fix |
| --- | --- | --- |
| `docker rm` ran even when `create` failed | Every refused or failed `create` reported `cleanup_ok=False`, making a clean refusal look like a container leak | Teardown runs only when a container was actually created |
| Streams were extracted with the artifact byte limit | Output between 8 MiB and 16 MiB failed the limit, was swallowed, and became empty `stdout` | Streams are read with an output-sized bound and truncated, never dropped |
| `snapshot()` read after `stat()` | A file that grew or was replaced was read unbounded; the quota applied to a stale size | One `O_NOFOLLOW` descriptor, `fstat`, and a read bounded by the remaining quota |
| `read_bytes()` used `is_file()` then `read_bytes()` | The check and the read targeted different objects | Same descriptor-based read path |
| `file.write` encoded with strict UTF-8 | A lone surrogate raised out of the handler instead of returning a typed failure | `INVALID_CONTENT`, and the file is not created |
| Artifacts were written one at a time | A rejected second path left the first artifact already written | All returned paths are validated before the first write |
| `cleanup_ok` was ignored | A leaked container was reported as a successful job | `SANDBOX_CLEANUP_FAILED` with the job output retained |
| Deadline was not re-checked after the final scope read | A slow scope adapter could start the handler after the deadline, which is exactly the window fixed for grant expiry | The full fence is re-evaluated after the last scope read |

Three smaller hardening changes accompany them:

- the image reference must look like a name, so a value starting with `-`
  cannot be parsed by `docker create` as a flag;
- a non-positive remaining budget raises `SANDBOX_TIMEOUT` instead of being
  widened to a one-second floor per step, while post-run collection gets its
  own budget so a timed-out job still yields its partial output;
- the input archive is spooled to disk beyond 8 MiB instead of being held as a
  second in-memory copy of the whole snapshot.

Docker probe at the time of writing:

| Item | Value |
| --- | --- |
| Client version | 29.8.0 |
| Server version | unavailable |
| Usable | false |
| `docker version` exit | 1 |
| Sandbox image | not built |

Therefore the isolation suite is **not run**, and no container isolation claim
is made for week 2.

### 4.3 Third pass: findings from a real Docker runtime

A reviewer ran the isolation suite against Docker 29.7.2 and the built image.
Seven of eight checks failed, and five of the failures were real defects that no
amount of unit testing against a fake daemon could expose.

| Finding | Cause | Fix |
| --- | --- | --- |
| A normal `python.run` could not stage its input (`SANDBOX_COPY_FAILED`) | `docker cp` ran before `start`, so it wrote to the read-only container filesystem; the tmpfs is not mounted yet | Stage after `start`; the entry process waits on a gate file |
| The log options prevented startup | The `local` driver compresses by default and refuses `max-file=1` | `--log-opt=compress=false` |
| Successful jobs silently lost output and artifacts | Streams and `/workspace` were read after the container exited, and both are tmpfs; the failures were swallowed as "empty" | Collect while the container is alive; distinguish a missing file from a failed transfer |
| A full `docker cp` tar was buffered before extraction | `capture_output=True` | Parse the tar as a stream and keep only the bounded prefix |
| Tools did not enforce resource scope | File and Python tools registered no `resource_parameter` | Every tool binds its path(s); `python.run` binds the script read and the artifact writes separately |
| The second generation check re-compared two captured integers | Both values came from the caller | `generation_source` is read again before the handler; an unreadable source denies |
| A failed export could still modify the workspace | Artifacts were written one at a time, before the outcome was known | Validate the whole batch, gate on the run verdict, publish atomically |
| Timeouts before `wait` were misclassified | Only the wait step mapped `TimeoutExpired` | Any step raises `SANDBOX_TIMEOUT` with `timed_out=True`; teardown is reconciled by name |
| Ordinary file names prevented any snapshot | The packing rule was stricter than the file-tool rule | Both use `validate_relative_path` |
| The symlink test failed during setup on unprivileged Windows | `symlink_to` raises `WinError 1314` | Skip when the host cannot create links; keep the assertion where it can |

The regression files encode the behaviour, not the incident: order of docker
subcommands, timeout flags for every step, reconciliation of an absent
container, a bounded streaming read, tool scope for every path, and a
generation advance during the probe.

### 4.4 Fourth pass: first execution on this host (2026-11-21)

The daemon was started and the image built, so the `sandbox` suite ran here for
the first time. Ten checks ran: seven failed, one passed only because it asserts
that no container is left behind, and two errored while creating their temporary
workspace (a host restriction of this machine, not a product defect). Two real
defects appeared, and both were invisible to every fake-daemon test.

Environment: macOS darwin/arm64, Docker client and server `29.8.0`, image
`macp-sandbox:week2`
(`sha256:d72efc3afe58399e4a1e36c055c0512547417e7cd56c89ef75201f7f76c47dcd`,
238 MB, `linux/arm64`, base `python:3.11-slim-bookworm` = Debian 12.10).

Building the image needed a registry mirror: `auth.docker.io` answered
`Bad Gateway` from this network, so the base image was pulled from
`docker.m.daocloud.io` and tagged locally as `python:3.11-slim-bookworm`. The
Dockerfile keeps its single upstream base reference; a CI runner with direct
Docker Hub access needs no mirror.

| Finding | Cause | Fix |
| --- | --- | --- |
| Every stream and artifact export failed with `The copied stream is not a valid archive` | `docker cp` resolves a container path on the daemon side against the container root filesystem, where a `tmpfs` mount does not appear. It served a different `/workspace` — the image's empty one — than the one the job and `docker exec` see | All transfers use `docker exec`: staging is `exec -i … sh -c 'cat > "$2"'`, collection is `exec … cat`, both in the container's mount namespace |
| Staging looked successful but wrote to the wrong filesystem | Same cause. `docker cp - …:/workspace` landed on the read-only root filesystem and failed with `lsetxattr … operation not supported`, which the previous code reported only as a generic copy failure | Staging is one `docker exec -i` per file; the parent directory is created inside the container, `umask 077` keeps the previous 0600/0700 modes |
| A failure could carry `bytes` in a text field | `(completed.stderr or …)[:500]` kept the raw client bytes, so `SandboxRunResult.stderr` was sometimes `bytes`, which breaks anything that serialises the result | `_diagnostic()` decodes and bounds once; `_SandboxFailure` coerces defensively as well |

The two filesystem views really do differ. Measured before the fix, with a
container running: `docker exec … ls /workspace` listed `a.txt` written by the
job, while `docker cp <container>:/workspace - | tar -t` listed only the
directory entry; a file copied in with `docker cp` was visible to `docker cp`
and invisible to `docker exec`. `docker cp` therefore cannot be used with
`tmpfs` at all, on any platform — this was not a macOS quirk.

After the change:

```bash
python -m pytest -q -m sandbox tests/macp/integration/test_workspace_isolation.py
```

Result: **10 passed** in 10.79 s, exit code 0. None skipped. (Run with
`--basetemp=/tmp/macp-pytest` here: the agent sandbox on this machine blocks
pytest's default temp root, which is an environment restriction and not part of
the project's contract.)

```bash
python -m pytest tests/macp/unit/ tests/macp/integration/test_tool_broker.py -q
```

Result: **1013 passed, 29 skipped**, exit code 0 (was 1004 passed before this
pass; the executor suite grew from 31 to 40 cases).

The ten executed checks: unprivileged uid, read-only root filesystem, network
disabled, an 80 MiB write refused by the tmpfs quota, timeout kill, container
removed after the run, declared artifact exported with exact content, stdout and
stderr kept separate, broker end-to-end staging with artifact write-back, and a
brokered timeout that reports `SANDBOX_TIMEOUT` and leaves no container.

Requirements previously recorded as "not run" are now observed:

| Requirement | Observed result |
| --- | --- |
| Non-root, read-only root, tmpfs, no network | `uid` inside the job is 65534; writing to `/etc` raises `OSError`; a TCP connect is refused |
| CPU/memory/PID/time/output limits | The 1 s timeout kills the container and reports `SANDBOX_TIMEOUT` with `timed_out=True` |
| Cleanup | No container with `label=macp.sandbox=1` remains after a success or a timeout |
| Safe export before tmpfs destruction | Exported bytes match the file the job wrote; streams stay separate |
| Refuse rather than fall back | `SANDBOX_UNAVAILABLE` path still refuses before any `docker` call |

Transfer tests were rewritten with the mechanism, so the old archive assertions
could not silently keep passing: the suite now pins `exec` rather than `cp`,
staging bytes arriving on stdin, the parent directory being created inside the
container, a name with `;` and `$(…)` arriving as an argv element rather than as
shell text, every path being validated before the first write, a file exactly at
the byte limit being accepted while one byte more is `ARTIFACT_REJECTED`, and
partial bytes from a failed copy never being returned as content.

### 4.5 Fifth pass: requirement audit before the merge (2026-11-21)

Two questions were asked of this record: does the code satisfy every week-2 C
requirement, and is every reported defect fixed? Both were answered with
evidence rather than by re-reading the code.

**Do the regressions actually bite?** Three deliberate mutations, each reverted
immediately after the run:

| Mutation | What failed |
| --- | --- |
| Ignore the live generation reader (`live = _ABSENT`) | 3 failures in `test_week2_scope_and_fence.py`, including the advance-during-probe case |
| Publish artifacts even when the job failed | `test_week2_boundaries.py::test_failed_job_publishes_nothing` |
| Drop the one-byte overflow probe | `test_docker_executor.py::test_reader_rejects_an_oversized_artifact` |

A regression that cannot fail is documentation, not a test.

**Attack sweep on the real daemon.** Eight adversarial jobs driven through the
broker and the executor — the path a model actually takes — not through mocks:

| Attack | Result |
| --- | --- |
| Declare `../../etc/passwd` as an artifact | `INVALID_PATH`, container never used |
| Run `../outside.py` as the script | `PATH_REJECTED` |
| Produce a 9 MiB artifact | `ARTIFACT_REJECTED`, nothing written to the workspace |
| Exit 7 after writing an artifact | Nothing published, `exit_code=7` |
| Write 20 MiB to stdout | Bounded to 4000 chars, prefix kept, job fails with its own status |
| Export a symlink to `/etc/hostname` | Only container-internal bytes, no host content |
| Look for `/var/run/docker.sock` or `/Users` | Both absent |
| Open a TCP connection | Refused |

**Superseded collector design.** An earlier gate-based implementation wrote
streams to `/tmp` and recorded status in a separate `/run` tmpfs. A 20 MiB
stdout flood filled `/tmp` and exposed why output and control state should not
share an untrusted filesystem budget. That gate/status design was subsequently
removed: the current foreground `docker exec` supplies the exit status directly
and streams stdout/stderr through bounded host-side readers. No `/run` tmpfs or
workload-writable status file is part of the current lifecycle.

The host readers retain at most `max_output_chars` worth of output per stream
while continuing to drain the pipes. A large-output regression checks that the
retained prefix is bounded without making a captured status file authoritative.

**Requirement trace for week 2, C** (the card in
`docs/team_execution_and_acceptance.md`):

| Requirement | Status | Evidence |
| --- | --- | --- |
| Registry-backed file/Python tools behind a mandatory broker | Met | `file_tools.py`, `python_tool.py`; only `dispatch` reaches a handler |
| Validate arguments, operation id, grant, scope, generation, deadline before the handler | Met | `broker.py` order; `test_week2_scope_and_fence.py`, `test_tool_broker.py` |
| Bound errors/output, typed failure categories | Met | `ToolResult` caps; typed codes; the sweep above |
| A handler failure cannot crash an unrelated task | Met | broker containment tests; `test_tool_registry.py` |
| Private snapshots | Met, with a limit | `PrivateWorkspace.snapshot` is bounded and skips symlinks; it is an in-memory copy, and durable artifact storage is listed as later scope in §1 |
| Isolated Docker job: non-root, read-only root, bounded tmpfs, no network, resource/time/output limits, cleanup | Met, run | 12 `-m sandbox` checks on Docker 29.8.0 |
| Safe export before the tmpfs is destroyed | Met, run | export happens while the container is alive; verified content |
| No writable host mount, no Docker socket | Met, run | flag set; the sweep could not see either |
| Authorized calls pass; unknown tool, bad params, forbidden path, stale generation cannot execute | Met | `test_tool_broker.py`, `test_week2_scope_and_fence.py` |
| Separate streams, exit code, duration, timeout, artifact ids | Met | executor and result tests |
| Refuse when controls are unavailable, no host fallback | Met | `SANDBOX_UNAVAILABLE` before any `docker` call |
| Image digest and configuration retained | Met | §4.3 flags, §4.4 digest |
| Deny evidence, handler-error results, timeout/cleanup logs, real sandbox counts | Met | §§4.2-4.5 |
| Report unavailable checks as not run, executed failures as fail | Met | §4.4 records the first real run, including its failures |
| Review workspace/API scope with A: membership, a file link, or a clarification exposes nothing | Met at the tool boundary | Authority comes only from a grant and its resource bindings; no workspace API is reachable from this module. The cross-review itself is a PR thread item, not something a test can prove |

Current counts after this pass:

```bash
python -m pytest tests/macp/unit/ tests/macp/integration/test_tool_broker.py -q
```

**1015 passed, 29 skipped**.

```bash
python -m pytest -q -m sandbox tests/macp/integration/test_workspace_isolation.py
```

**12 passed** — the ten from §4.4, the output-flood case, and a 9 MiB artifact
that must be rejected without leaving a file in the workspace.

**Independence from the working tree.** The branch was cloned to a clean
directory (`git clone --branch C <repo> /tmp/macp-verify`) and both suites were
run there with `PYTHONPATH` pointing at the clone, so an uncommitted file or an
editable install pointing at the developer's checkout could not contribute:

```bash
PYTHONPATH=/tmp/macp-verify/src python -m pytest tests/macp/unit/ \
    tests/macp/integration/test_tool_broker.py -q     # 1015 passed, 29 skipped
PYTHONPATH=/tmp/macp-verify/src python -m pytest -q -m sandbox \
    tests/macp/integration/test_workspace_isolation.py  # 11 passed at that time
```

The imported module was confirmed to be `/tmp/macp-verify/src/macp/__init__.py`.

## 5. Requirement trace (C, week 2)

The table below is the trace as written at hand-over. It is kept as history:
the rows saying "not run" were executed on 2026-11-21 (§4.4) and re-audited in
§4.5, which carries the current trace. `_read_member` no longer exists; it was
replaced by `_read_file` when the transfer channel moved to `exec`.

| Requirement | Status | Evidence |
| --- | --- | --- |
| Registry-backed file and Python tools | Met | `file_tools.py`, `python_tool.py` |
| All calls pass through the broker | Met | handlers are only reachable via `dispatch`; integration tests use it |
| Validate operation id, grant, resource scope | Met | every tool binds its argument to read/write authority; `test_week2_scope_and_fence.py` |
| Validate generation and deadline | Met | `generation_source` is read again before the handler, so an advance during the probe is refused |
| Bound errors and output; typed failures | Met | `ToolResult`, 4000/1000 caps, typed error codes |
| One handler failure cannot crash the host | Met | broker boundary and rendering tests |
| Private workspace snapshot | Met | `PrivateWorkspace.snapshot`, quota and symlink checks |
| Isolated Docker job | Implemented, not run here | `docker.py`; staged after start, collected before teardown |
| Non-root, read-only root, tmpfs, no network | Implemented, not run | fixed flags plus unit assertions |
| CPU/memory/PID/time/output limits | Implemented, not run | `SandboxLimits`, wait-kill path |
| Cleanup | Implemented, not run | `finally` removal, label |
| Safe export before tmpfs destruction | Implemented, not run here | `_export`, `_read_member` (streaming, bounded) |
| No host source mount or Docker socket | Met | flag set unit test |
| Authorised calls pass; unknown tool, bad params, forbidden path, stale generation do not run | Met | `test_tool_broker.py` |
| Separate stdout/stderr, exit code, duration, timeout, artifact ids | Met | executor and `ToolResult`; `test_week2_boundaries.py` |
| Refuse when controls are missing; no host fallback | Met | `TOOL_UNAVAILABLE`, `SANDBOX_UNAVAILABLE` |

### 5.1 PR #17 follow-up (2026-11-22)

The changes below address the follow-up findings on the previously merged
`C` -> `develop` PR. The historical counts and Docker observations in §§4.4-4.5
describe the earlier implementation and are not fresh evidence for these
changes.

| Finding | Change | Offline regression |
| --- | --- | --- |
| Workload could continue after its deadline; status came from a file writable by the job | Run the workload as foreground `docker exec`; use Docker's exec exit status. On timeout, force-remove the container before joining output readers or collecting artifacts. | `test_docker_executor.py`; delayed-reader case in `test_workspace_isolation.py` |
| Stream collection failure could replace a known timeout | Preserve timeout as the primary outcome; stream failures after normal completion return `SANDBOX_TRANSFER_FAILED`. | `test_docker_executor.py::test_stream_read_failure_keeps_the_run_outcome_classification` |
| Typed `Grant` resource IDs did not match path-based tool parameters | Resolve workspace paths through host-owned `ResourceBinding` resolvers before typed-grant checks. | `test_pr17_followup.py::test_typed_grant_resolves_workspace_path_to_host_resource_id` |
| Python executor received files beyond the granted input | Stage only the requested script and snapshot executor artifacts against declared output paths. | `test_pr17_followup.py` |
| Authority could change during execution before write-back | Defer publication to the broker; re-read grant and generation, check deadline/cancellation, and commit under the shared publication lock. | `test_pr17_followup.py`, `test_week2_scope_and_fence.py` |
| A later invalid artifact could leave earlier output overwritten | Preflight the full batch and rollback installed outputs on commit failure; reject ancestor/descendant destination conflicts. | `test_pr17_followup.py` |

Fresh verification on this Windows host:

```text
tests/macp/unit: 1138 passed, 11 skipped
PR17/Docker/scope focus: 73 passed
week-2 boundary focus: 19 passed, 2 skipped
ruff: passed
git diff --check: passed
```

The 14 real-Docker integration cases were **not run**: the Docker daemon's
Windows named pipe was unavailable. In particular, the delayed-reader container
removal regression is checked in but has not been observed against a live
daemon on this host.

## 6. Not run and known limits

* **Real container isolation — not re-run after the PR #17 follow-up.** On
  2026-11-22 the daemon's Windows named pipe was unavailable, so all 14 current
  `-m sandbox` cases were skipped, not passed. A prior lifecycle passed ten
  checks on 2026-11-21; that historical result does not verify the foreground
  exec changes in §5.1.
* **Digest pinning — not done.** The image tag is `macp-sandbox:week2`; the
  digest must be recorded when it is first built.
* **Durable artifact storage — not done.** Exported bytes are written back to
  the private workspace; storing them as immutable artifacts is the shared
  store's job.
* **Deadline is admission, not interruption for host handlers.** A handler
  already running is not killed by the broker. The Docker workload is a
  foreground exec and timeout force-removes its container before local reader
  cleanup; the regression is implemented but live-daemon verification is
  pending.
* **Windows junction behaviour** is not exercised by the sandbox suite; the
  path policy rejects escapes lexically on every platform.
* **Output is drained into bounded host buffers.** Each stream retains at most
  the configured character cap while the reader continues draining. A large
  output stream does not by itself change the workload's exit status.
* **A symlinked artifact is followed inside the container.** If a job declares
  `out.txt` and makes it a link to a path in its own container, the exported
  bytes are that target's. Nothing on the host is reachable this way — the link
  resolves inside the container's mount namespace — but the reference is not
  literally "the bytes of that name in `/workspace`". Tightening it would mean
  refusing a non-regular file at export; left as is rather than changed late.

## 7. Evidence retained

* broker integration: allowed and refused cases, generation fence, deadline,
  sandbox refusal, artifact write-back, output truncation;
* executor unit: fixed flags, no privileged/volume/socket, tar path rejection,
  cleanup name guard;
* sandbox suite source plus two broker-to-Docker acceptance cases (staged
  script, separate streams, artifact content, removal after success and after
  timeout), ready to run once a daemon and image exist;
* probe output above, recorded as the reason the isolation suite is not run.
