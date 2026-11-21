# Week 2 — Member C: Tools, Execution, and Isolation

**Owner:** chenruichao (C)
**Date:** 2026-11-17
**Branch:** `C`, based on `develop` at `d5a4bfd` (after the follow-up merge)
**Status:** Week-2 code complete and covered by offline tests. Docker execution
is implemented but **not run** on this host; the daemon is unavailable.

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
| `tests/macp/unit/test_docker_executor.py` | Fixed flags, refusal path, tar checks |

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
* Snapshots the workspace (symlinks skipped, total bounded by `workspace_mb`).
* Command is an argv vector; the container runs `python -I -B /workspace/<path>`.
* Exported artifacts are re-validated and written back with the same
  `O_NOFOLLOW` path.
* Artifact ids are deterministic: `artifact_` plus the first 32 hex digits of
  SHA-256 over path and content.

### 3.4 Executor lifecycle

```
probe → create → cp - (tar) → start → wait(deadline) → collect → export → rm -f
```

* **create**: named `macp-<12 hex>`, label `macp.sandbox=1`.
* **flags**: `--read-only`, `--init`, `--cap-drop=ALL`,
  `--security-opt=no-new-privileges`, `--network=none`,
  `--user=65534:65534`, `--pids-limit=128`, `--cpus=1.0`,
  `--memory=512m`, `--memory-swap=512m`,
  `--tmpfs=/workspace:rw,size=64m,mode=0700,uid/gid=65534,nosuid,nodev,noexec`,
  `--tmpfs=/tmp:rw,size=16m,mode=1777,nosuid,nodev,noexec`,
  `--log-driver=local --log-opt max-size=1m`.
* No `--privileged`, no `--volume`, no Docker socket, no host source mount.
* **streams**: the fixed wrapper
  `sh -c 'exec "$@" >/tmp/.macp.out 2>/tmp/.macp.err'` separates stdout and
  stderr and bounds them by the 16 MiB `/tmp` tmpfs. The tool command is passed
  as argv, never interpolated.
* **timeout**: `docker wait` runs with the remaining budget; on expiry the
  container is killed and `timed_out=True`, `exit_code=None`.
* **cleanup**: `docker rm -f` in `finally`; a failure sets `cleanup_ok=False`.

### 3.5 Artifact export

Only paths listed by the request are exported, after `_validate_relative`
rejects absolute paths, `..`, backslashes, drive separators, and control
characters. Each stream must contain exactly one regular file, at most 8 MiB,
and at most 32 artifacts are allowed. A missing artifact is not a security
event, but it is reported in `missing_artifacts` so "the program produced
nothing" stays distinguishable from "the file was never created".

## 4. Verification

Environment: macOS (darwin/arm64), Python 3.11 (conda `macp311`),
`pydantic 2.14.3`, `pytest 9.2.0`.

```bash
python -m pytest tests/macp/unit/ tests/macp/integration/test_tool_broker.py -q
```

Result: **970 passed, 29 skipped**, exit code 0.

| Suite | Passed | Skipped |
| --- | --- | --- |
| `tests/macp/unit/` (all) | 951 | 29 |
| `tests/macp/integration/test_tool_broker.py` | 19 | 0 |
| `tests/macp/unit/test_docker_executor.py` (subset of the unit row) | 8 | 0 |
| `tests/macp/unit/test_week2_boundaries.py` (subset of the unit row) | 26 | 0 |

The 29 skips are 26 PowerShell-only bootstrap cases and 3 Windows-only
device-stat cases; none is a sandbox pass.

```bash
python -m pytest -q -m sandbox tests/macp/integration/test_workspace_isolation.py
```

Result: **8 skipped**, reason: `docker daemon unavailable`.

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

## 5. Requirement trace (C, week 2)

| Requirement | Status | Evidence |
| --- | --- | --- |
| Registry-backed file and Python tools | Met | `file_tools.py`, `python_tool.py` |
| All calls pass through the broker | Met | handlers are only reachable via `dispatch`; integration tests use it |
| Validate operation id, grant, resource scope | Met | broker unit and regression suites |
| Validate generation and deadline | Met | `STALE_GENERATION`, `DEADLINE_EXCEEDED`, re-checked before the handler |
| Bound errors and output; typed failures | Met | `ToolResult`, 4000/1000 caps, typed error codes |
| One handler failure cannot crash the host | Met | broker boundary and rendering tests |
| Private workspace snapshot | Met | `PrivateWorkspace.snapshot`, quota and symlink checks |
| Isolated Docker job | Implemented, not run | `docker.py`, `Dockerfile` |
| Non-root, read-only root, tmpfs, no network | Implemented, not run | fixed flags plus unit assertions |
| CPU/memory/PID/time/output limits | Implemented, not run | `SandboxLimits`, wait-kill path |
| Cleanup | Implemented, not run | `finally` removal, label |
| Safe export before tmpfs destruction | Implemented, not run | `_export`, `_extract_single` |
| No host source mount or Docker socket | Met | flag set unit test |
| Authorised calls pass; unknown tool, bad params, forbidden path, stale generation do not run | Met | `test_tool_broker.py` |
| Separate stdout/stderr, exit code, duration, timeout, artifact ids | Met | executor and `ToolResult` |
| Refuse when controls are missing; no host fallback | Met | `TOOL_UNAVAILABLE`, `SANDBOX_UNAVAILABLE` |

## 6. Not run and known limits

* **Real container isolation — not run.** Daemon unavailable; image not built.
  Every `-m sandbox` check is unexecuted, not passing.
* **Digest pinning — not done.** The image tag is `macp-sandbox:week2`; the
  digest must be recorded when it is first built.
* **Durable artifact storage — not done.** Exported bytes are written back to
  the private workspace; storing them as immutable artifacts is the shared
  store's job.
* **Deadline is admission, not interruption.** A handler already running is not
  killed by the broker; container timeout covers the Docker path. Stopping a
  host-side handler is later scope.
* **Windows junction behaviour** is not exercised by the sandbox suite; the
  path policy rejects escapes lexically on every platform.

## 7. Evidence retained

* broker integration: allowed and refused cases, generation fence, deadline,
  sandbox refusal, artifact write-back, output truncation;
* executor unit: fixed flags, no privileged/volume/socket, tar path rejection,
  cleanup name guard;
* sandbox suite source, ready to run once a daemon and image exist;
* probe output above, recorded as the reason the isolation suite is not run.
