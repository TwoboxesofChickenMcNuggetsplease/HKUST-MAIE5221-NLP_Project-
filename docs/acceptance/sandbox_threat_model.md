# Sandbox Threat Model and Isolation Plan (Week 1)

**Owner:** C — Tools and Isolation
**Status:** Week-1 design record. Path policy and tool-layer code are implemented and unit-tested; container execution is **not** implemented and is explicitly out of scope for this week.
**Date:** 2026-11-13
**Scope:** `src/macp/sandbox/`, `src/macp/tools/`, `tests/macp/unit/test_path_policy.py`, `tests/macp/unit/test_tool_registry.py`, `tests/macp/unit/test_tool_result.py`

This document is the week-1 deliverable required by the acceptance checklist: a Docker feasibility record, an image build plan, a private-workspace path policy, resource and output limits, and a short threat model. It deliberately contains **no `docker run` wrapper**. Week 2 owns process launch, container lifecycle, snapshot export, and cleanup.

---

## 1. Docker feasibility probe

### 1.1 What must be probed

A sandbox is only usable if both halves of Docker are present and mutually compatible:

* the **client** (`docker` CLI or SDK) resolves on `PATH` and reports its version;
* the **server** (the daemon, or Docker Desktop's Linux VM) is reachable on the configured endpoint and reports its API version.

A client without a daemon is the dangerous case: it looks installed, so a naive launcher proceeds, fails at `docker run`, and may be tempted to fall back to host execution. The probe exists to make that failure explicit and to force a **deny** decision.

### 1.2 Probe contract

The probe is a single function, run once at start-up, with a short timeout and no shell:

```python
import subprocess

def probe_docker(timeout_seconds: float = 5.0) -> dict[str, object]:
    """Return client/server availability. Never starts a container."""
    try:
        completed = subprocess.run(
            ["docker", "version", "--format", "{{json .}}"],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError:
        return {"client": None, "server": None, "usable": False,
                "reason": "docker client not found on PATH"}
    except subprocess.TimeoutExpired:
        return {"client": None, "server": None, "usable": False,
                "reason": "docker version timed out"}

    if completed.returncode != 0:
        # Client may still be present; the daemon is what failed.
        return {"client": "unknown", "server": None, "usable": False,
                "reason": completed.stderr.strip()[:500]}
    ...
```

Rules:

1. **No shell.** `shell=False` and an argument list; the probe must not be injectable.
2. **Bounded.** A hung daemon must not hang start-up; use `timeout=` and treat expiry as unavailable.
3. **Version gate.** Accept only a client and server whose API versions overlap. The minimum supported pair is recorded in this document once a daemon is available for testing.
4. **Deny, do not degrade.** If the probe fails, `sandbox`-marked capabilities are reported as **not run**, and tool dispatch must return a failed `ToolResult` (`error_code='TOOL_UNAVAILABLE'`). Host execution is never a fallback.

### 1.3 Recorded result (this machine, 2026-11-13)

Command, exactly as required by the acceptance checklist:

```bash
python -c "import subprocess; raise SystemExit(subprocess.call(['docker', 'version']))"
```

Observed:

| Item | Value |
| --- | --- |
| Exit code | `1` |
| Client version | `29.8.0` |
| Client API version | `1.56` |
| Go version | `go1.26.8` |
| OS/Arch | `darwin/arm64` |
| Docker context | `desktop-linux` |
| Server version | **unavailable** |
| Error | `failed to connect to the docker API at unix:///Users/roychen/.docker/run/docker.sock: no such file or directory` |

**Conclusion:** the Docker client is installed and modern enough, but the daemon is not running on this host. Therefore:

* `docker version` returns non-zero, so the probe classifies Docker as **unusable**;
* no container-based isolation claim can be made for week 1;
* `pytest -m sandbox` is **not run**, not "passed";
* the path policy, broker, and result contract are still fully verifiable offline, which is what the week-1 acceptance gate requires.

Starting Docker Desktop and re-running the probe is the first action of week 2. The recorded client version is a lower bound for the image and flag plan below; flags used here (`--pids-limit`, `--read-only`, `--tmpfs`, `--security-opt=no-new-privileges`, `--cap-drop`) are supported by every Docker Engine ≥ 20.10, so 29.8.0 is comfortably within range.

---

## 2. Image build plan

### 2.1 Base image

| Decision | Value | Rationale |
| --- | --- | --- |
| Base | `python:3.11-slim-bookworm` | Matches the project's Python 3.11 target; Debian slim keeps the userland small. |
| Pinning | By digest (`python:3.11-slim-bookworm@sha256:<pin-at-build-time>`) | Tags move; a digest makes the image reproducible and audit-able. The digest is recorded in `docs/acceptance/week-02.md` when the build is first run. |
| Architecture | `linux/arm64` on this host, `linux/amd64` in CI | Both must be built explicitly; no implicit `latest`. |
| Build | Multi-stage; builder discarded | Nothing from the build toolchain ships to the runtime layer. |

### 2.2 Runtime contents

Install only what the MVP file and Python tools need:

* `python3.11` and the standard library (from the base image);
* `pytest` and its runtime dependencies, installed **offline** from a pinned wheel directory during the build, so the running container never needs a package index;
* `ca-certificates` is **not** installed: there is no network namespace, so TLS roots are dead weight;
* no `git`, `curl`, `wget`, `gcc`, `make`, `sudo`, `ssh`, or package manager caches. Each of these is an exfiltration or escalation primitive.

Removed after build:

* `pip`, `setuptools`, `wheel` (the runtime does not install packages);
* `/root/.cache`, `/var/lib/apt/lists/*`, `/tmp/*`;
* the default `root` login shell is left in place but unusable because the container runs as uid 65534.

### 2.3 Identity and entrypoint

* A dedicated unprivileged account is used: `uid=65534`, `gid=65534` (`nobody:nogroup`). This is the same identity exposed as `SandboxLimits.run_as_uid/run_as_gid`.
* `WORKDIR /workspace`, owned by that uid, mode `0700`.
* Entrypoint is `python -I -B` (isolated mode, no bytecode writes) — **no shell wrapper**, so there is no `sh -c` interpolation layer for model output to exploit.
* `--init` is supplied at run time rather than baking `tini` into the image, keeping the image smaller and the PID-1 reaping behaviour a launch-time property.

### 2.4 What must never be in the image

* credentials, `.env` files, SSH keys, cloud tokens;
* the repository source tree;
* the Docker socket or any Docker CLI;
* a writable package index configuration.

---

## 3. Private workspace policy

### 3.1 Two layers, one workspace

The workspace is protected twice, and the layers are independent:

1. **Path admission (implemented, week 1).** `macp.sandbox.policy.validate_workspace_path(base_workspace, requested_path)` resolves every agent-supplied path and returns it only if it is a **proper descendant** of the resolved workspace root. It rejects:
   * any `..` segment, repeated or encoded in a longer path;
   * absolute paths (`/etc/passwd`), UNC/backslash paths, and drive or stream separators (`C:`, `file:`);
   * `.` and empty segments, so only canonical paths are accepted;
   * NUL bytes and all control characters;
   * paths longer than 4096 characters;
   * symbolic links whose resolved target leaves the workspace, including a symlinked intermediate directory, a symlink to the parent, and a prefix-collision sibling such as `workspace-evil`;
   * symlink loops;
   * a missing, non-directory, or relative workspace root.

   Escape attempts raise `SandboxSecurityError`. The exception carries the rejection reason and the requested (not resolved) path; it never carries the resolved host path, so a failure cannot leak host layout into a model prompt.

2. **Mount isolation (planned, week 2).** The container sees only a `tmpfs` at `/workspace`. The host source tree is never bind-mounted, and no writable host path is exposed. Path admission alone is not sufficient — a bug in the resolver must not become host read access — which is why the mount is the second line of defence.

### 3.2 tmpfs workspace

| Property | Planned value | Why |
| --- | --- | --- |
| Type | `tmpfs` | Memory-backed; disappears when the container stops, leaving no residue on the host disk. |
| Size | `64m` | Hard capacity cap. A generated program cannot fill the host disk. |
| Mount options | `rw,nosuid,nodev,noexec,mode=0700,uid=65534,gid=65534` | `nosuid`/`nodev` block setuid and device-node tricks; `noexec` prevents running dropped binaries; `0700` keeps other container users out. |
| Separate `/tmp` | `tmpfs,16m,mode=1777,nosuid,nodev,noexec` | Python needs a scratch directory; it gets its own small, disposable one. |
| Persistence | None by default | Durable artifacts are exported deliberately (below), not by leaving a writable mount around. |

### 3.3 Read-only root filesystem

`--read-only` is applied to `/`. Consequences and intent:

* generated code cannot modify the interpreter, `site-packages`, or `PATH` entries, so it cannot persist a payload across runs;
* writes to `/usr`, `/etc`, `/bin` fail with `EROFS`, which is preferable to silently succeeding in a writable layer;
* the only writable locations are the two `tmpfs` mounts above.

### 3.4 Non-root execution

The container runs as `65534:65534`, with `--cap-drop=ALL` and `--security-opt=no-new-privileges`. A file dropped with mode `4755` inside the workspace therefore cannot elevate: the process has no capabilities to gain and `no_new_privileges` blocks the setuid transition. Combined with `nosuid` on the mount, this closes both the file-permission and the mount-option route.

### 3.5 Artifact export (planned)

Because the workspace is `tmpfs`, accepted outputs must be copied out **before** the container is destroyed:

1. the job finishes or is killed;
2. the host enumerates candidate artifacts by re-running `validate_workspace_path` for each declared relative path;
3. each file is checked for size (per-file and total quota) and type (regular file, no device, no symlink);
4. only then is it copied into the immutable artifact store and recorded as an `artifact_id`;
5. the container is removed; the `tmpfs` evaporates.

An interrupted or timed-out job must not publish a partial snapshot. That rule is week 2/3 work but is stated here so the export path is designed with it in mind.

---

## 4. Resource and output limits

### 4.1 Docker launch parameters (planned)

These are the flags produced by `SandboxLimits.planned_docker_flags()`. The method is a pure projection: it starts no process and does not call `docker`.

| Resource | Flag | Value | Effect |
| --- | --- | --- | --- |
| CPU | `--cpus` | `1.0` | Caps aggregate CPU; a busy loop cannot starve the host. |
| Memory | `--memory` | `512m` | Hard limit; the kernel OOM-kills the container, not the host. |
| Swap | `--memory-swap` | `512m` | Equal to `--memory`, so swap cannot be used to exceed the ceiling. |
| PIDs | `--pids-limit` | `128` | Bounds processes **and threads**; the primary fork-bomb control. |
| Root FS | `--read-only` | on | No persistent writes outside `tmpfs`. |
| Network | `--network` | `none` | No interface except loopback; blocks exfiltration and downloads. |
| Capabilities | `--cap-drop` | `ALL` | No `CAP_SYS_ADMIN`, `CAP_MKNOD`, `CAP_NET_RAW`, etc. |
| Escalation | `--security-opt=no-new-privileges` | on | Blocks setuid/setgid gains. |
| User | `--user` | `65534:65534` | Non-root. |
| Workspace | `--tmpfs=/workspace` | `size=64m,mode=0700,uid=65534,gid=65534,nosuid,nodev,noexec` | Capacity-limited, disposable, owned by the sandbox uid. |
| Scratch | `--tmpfs=/tmp` | `size=16m,mode=1777,nosuid,nodev,noexec` | Small disposable scratch space for the interpreter. |
| Init | `--init` | on | Reaps orphaned children so a fork bomb cannot leave zombies holding PIDs after the parent dies. |
| Privileged | **never** | — | `--privileged` is not a supported option anywhere in the codebase. |
| Docker socket | **never** | — | `/var/run/docker.sock` is never mounted. |

### 4.2 Application-level timeout

* `SandboxLimits.timeout_seconds = 30.0` is the wall-clock budget for one tool operation.
* Enforcement is **host-side and total**: the launcher records the container id (via `--cidfile`), waits with a deadline, and on expiry issues `docker kill` for that id, then `docker rm -f`. Killing the CLI alone is insufficient because it can leave the container running.
* The result records `timed_out=True`, `exit_code=None`, and a truncated tail of the output captured so far.
* A timeout is **not** a success and must not be reported as one; the evaluator sees the flag directly.
* Week 1 does not implement this. `ToolBroker` accepts `SandboxLimits` for a single source of truth but deliberately does not impose a timeout, because interrupting a running Python function requires process isolation that does not exist yet.

### 4.3 Output limits

Two independent caps, applied in order:

| Layer | Cap | Mechanism |
| --- | --- | --- |
| Collector (week 2) | 64 KiB per stream | Read from the container with a bounded ring buffer; discard the middle, keep head and tail. Prevents unbounded memory growth in the host process. |
| `ToolResult` (week 1, implemented) | 4000 characters per stream | Pydantic `@field_validator("stdout", "stderr")` truncates on construction and appends `...[truncated: showing 4000 of N characters]`. |
| `ToolResult.safe_summary` | 1000 characters | Same mechanism; the summary is the only free text intended for direct prompt inclusion. |

The truncation marker is part of the contract: a reviewer can distinguish "the program printed nothing" from "the program printed 10 MB and we kept 4 KB". Truncation is by Unicode code point, so a multi-byte character is never split.

### 4.4 Failure containment

* `ToolBroker` catches every `Exception` raised by a handler and returns `ToolResult(ok=False, error_code='HANDLER_ERROR')`. A broken tool cannot take down an unrelated task.
* Authorisation failures, unknown tools, invalid parameters, and unavailable runtimes are all returned **in-band** as failed results; they are never raised to the caller.
* A missing JSON Schema validator fails closed with `SCHEMA_UNAVAILABLE` rather than executing unvalidated arguments.

---

## 5. Threat model summary

### 5.1 Assets

| Asset | Why it matters |
| --- | --- |
| Host credentials (`~/.ssh`, `~/.aws`, `.env`, keychain) | Direct account compromise. |
| Host source tree and other agents' workspaces | Cross-task data leakage; tampering with another run's evidence. |
| Control plane (SQLite store, outbox, evaluator fixtures) | Forged evidence, corrupted acceptance results. |
| Docker daemon socket | Root-equivalent control of the host. |
| Host availability (CPU, memory, disk, PIDs) | Denial of service against every concurrent run. |
| LLM context budget | Output flooding degrades or breaks the orchestrator. |

### 5.2 Adversary

Model-generated code is treated as **untrusted and potentially adversarial**. It may be wrong by accident or hostile by prompt injection. It has full control of its own source, its arguments, and everything it writes inside the workspace. It does **not** control the Docker command line, the grant, the workspace root, or the artifact export path.

### 5.3 Threat-by-threat analysis

#### T1 — Read host credentials

*Attack:* `open("/etc/passwd")`, `open(os.path.expanduser("~/.ssh/id_rsa"))`, walk `../..`, or follow a symlink planted in the workspace.

*Defences:*
1. No host path is bind-mounted; the container's `/` is the image, not the host.
2. `validate_workspace_path` rejects absolute paths and any `..` segment before a syscall is made.
3. Symlink resolution plus `relative_to` rejects links that leave the workspace, including intermediate-directory pivots and prefix-collision siblings.
4. `--read-only` makes `/etc` and `/root` unwritable and, combined with the image containing no secrets, uninteresting to read.
5. `--network=none` removes the exfiltration channel even if a secret were read.

*Residual:* a kernel or container-runtime escape (see T5); a host misconfiguration that mounts a sensitive path despite the plan. Mitigation: the launcher constructs the mount list from a fixed allow-list, never from agent input.

#### T2 — Fork bomb

*Attack:* `while True: os.fork()`, or a thread bomb, exhausting host PIDs and scheduling.

*Defences:*
1. `--pids-limit=128` bounds processes **and** threads; `fork()` returns `EAGAIN` once the cgroup limit is hit.
2. `--memory=512m` means each forked child consumes from a fixed pool, so memory is exhausted before PIDs can grow without bound.
3. `--cpus=1.0` caps the blast radius to one core.
4. `--init` reaps orphans; the cgroup tree dies with the container.
5. Host-side `docker kill` on timeout tears down the whole cgroup, not just the entry process.

*Residual:* the host still schedules up to 128 runnable tasks for up to 30 seconds. Acceptable for the MVP; a shorter timeout or a lower `pids_limit` for untrusted profiles is a week-2 tuning decision.

#### T3 — Mount escape / container breakout

*Attack:* ask for `--privileged`, mount the Docker socket, bind-mount `/`, or use `CAP_SYS_ADMIN` to remount.

*Defences:*
1. The agent never supplies Docker arguments. Tool parameters are JSON-Schema-validated and mapped to a fixed flag set; unknown properties are rejected (`additionalProperties: false`).
2. `--privileged` is not representable in `SandboxLimits` or in the planned flag list.
3. `--cap-drop=ALL` removes `CAP_SYS_ADMIN`, so mount/remount/pivot_root are unavailable.
4. `--security-opt=no-new-privileges` blocks regaining privilege through a setuid binary.
5. The Docker socket is never mounted; the image contains no Docker CLI.
6. `--read-only` plus `nosuid,nodev,noexec` on the workspace removes the usual persistence and device-node footholds.

*Residual:* a Docker Engine or Linux kernel vulnerability, or a misconfigured daemon that grants default capabilities. Mitigation: pin the image digest, keep the daemon patched, and treat the Docker host as a trust boundary in the acceptance record rather than claiming immunity.

#### T4 — Path traversal and symlink escape inside the workspace

*Attack:* `../../etc/shadow`, `sub/../../outside`, a symlink `link -> /`, or a symlink to the parent directory.

*Defences (implemented and tested in week 1):*
1. Lexical rejection of `..`, `.`, empty segments, absolute paths, backslashes, drive/stream separators, NUL, control characters, and Windows device stems (`NUL`, `CON`, `AUX`, `PRN`, `COM1`–`COM9`, `LPT1`–`LPT9`) including their extension, trailing-dot, and superscript aliases — before any filesystem call. A device name would open successfully without creating a workspace file, so containment alone would not prove the target is private.
2. `Path.resolve(strict=False)` resolves every existing prefix, so a symlinked intermediate directory yields an outside path.
3. `relative_to` (not `str.startswith`) prevents the `/srv/ws-evil` prefix-collision bypass.
4. A second pass walks each existing ancestor and re-checks containment, so the failure is explicit and auditable.
5. `SandboxSecurityError` is raised; there is no fallback branch.

*Residual:* **TOCTOU.** Between validation and `open()`, a concurrent process could replace a directory with a symlink. Week 1 is a path-admission decision, not a race-free file descriptor. Week 2/3 mitigations: run generated code only inside the container where the workspace is owned by the sandbox uid, re-validate immediately before use, and prefer `O_NOFOLLOW`/`dir_fd`-relative opens in the host-side file tools. Hard links are also outside the lexical model: a link created inside the workspace to a host inode is indistinguishable by path alone, which is why the container never sees host inodes at all.

#### T5 — Write outside the workspace / persist across runs

*Attack:* write to `/usr/local/lib/python3.11/site-packages`, drop a `sitecustomize.py`, or leave a payload in `/tmp`.

*Defences:* `--read-only` root; the only writable mounts are two size-capped `tmpfs` instances; the container is removed after the job and `tmpfs` is memory-backed, so nothing survives.

#### T6 — Output flood / context exhaustion

*Attack:* print gigabytes to stdout, or emit a single 50 MB line.

*Defences:* bounded collector buffer (64 KiB per stream, head+tail), `ToolResult` truncation at 4000 characters per stream, and `safe_summary` at 1000 characters. Memory in the host process stays bounded regardless of what the container prints.

#### T7 — Unauthorised tool use

*Attack:* a prompt-injected model calls a tool the grant does not cover, or invents a tool name.

*Defences (`ToolBroker`, implemented and tested):*
1. Exact-name lookup; no fuzzy matching, no wildcard expansion (`*` is a literal name).
2. Grant must be present, not revoked, not expired, and must name the tool or its capability tag. A naive timestamp is treated as expired because it cannot be compared safely.
3. Authorisation runs **before** the handler is fetched, so a denied call has no side effect.
4. Denials return `ToolResult(ok=False, error_code='UNAUTHORIZED')`; nothing is raised, so the host cannot be crashed by a denied request.
5. Unknown tools return `UNKNOWN_TOOL`; invalid arguments return `INVALID_PARAMS` before execution.
6. A tool that declares a resource parameter is checked a second time against
   `grant.readable_resources` or `grant.writable_resources`. Read and write
   authority are independent; a batch must have every id authorised; an empty
   list is denied. A broad tool grant therefore cannot be widened into
   arbitrary resource access.
7. The argument tree is deep-copied before validation. Authorisation and
   invocation use the same private snapshot, so a concurrent caller cannot
   append an unauthorised resource between the check and the handler.
8. A handler-supplied `ToolResult` is rebuilt through validation. Pydantic's
   `model_copy(update=...)` skips validators, so an oversized stream could
   otherwise bypass the 4000/1000 bounds; `ToolResult.model_copy` is overridden
   to validate, and the broker never trusts `isinstance` as proof of shape.
9. An unresolvable `$ref` or malformed schema returns `SCHEMA_UNAVAILABLE`
   instead of escaping `dispatch` as an exception.
10. Revocation and expiry are authority fields, not optional metadata. A field
    that is genuinely absent keeps its documented default, but a field whose
    accessor raises is treated as unreadable: `dispatch` returns `UNAUTHORIZED`
    and the handler never runs. A failing grant adapter cannot silently become
    an active grant, and the exception still does not escape.

#### T8 — Leak host paths through error messages

*Attack:* induce an exception whose message contains an absolute host path, then read it from the prompt.

*Defences:* `SandboxSecurityError` stores the *requested* path, not the resolved one; broker refusals use fixed summaries; handler exceptions put detail in `stderr` (bounded) and keep `safe_summary` generic. Week 3 revisits whether raw `stderr` should be shown to the model at all.

### 5.4 Control matrix

| Control | Layer | Week-1 status | Evidence |
| --- | --- | --- | --- |
| Traversal rejection | Path policy | Implemented | `test_path_policy.py` (22 parametrised negative cases) |
| Windows device-name rejection | Path policy | Implemented | `test_review_regressions.py` (16 names) |
| Symlink escape rejection | Path policy | Implemented | `test_path_policy.py` (5 symlink cases) |
| Prefix-collision rejection | Path policy | Implemented | `test_path_policy.py::test_prefix_collision_with_sibling_directory_is_rejected` |
| Grant enforcement | Broker | Implemented | `test_tool_registry.py` (UNAUTHORIZED, revoked, expired, wildcard) |
| Resource-scope enforcement | Broker | Implemented | `test_tool_registry.py` (read/write direction, batch, empty list, real `Grant`) |
| Authority read-failure denial | Broker | Implemented | `test_review_regressions.py` (mapping/object × revocation/expiry) |
| Authority evaluation containment | Broker | Implemented | `test_authority_hardening.py` (descriptor, vocabulary, iteration, offset) |
| Mixed resource batch refused | Broker | Implemented | `test_authority_hardening.py` (object/number/null/array members) |
| Rendering failure containment | Broker | Implemented | `test_authority_hardening.py` (`repr`, exception `str`) |
| Truncation evidence preserved | Result | Implemented | `test_authority_hardening.py` (copy and broker routes) |
| Expiry recheck before effects | Broker | Implemented | `test_authority_hardening.py` (grant lapses during probe) |
| Async callables rejected | Registry / broker | Implemented | `test_authority_hardening.py` (registration and runtime) |
| Operation-id length precheck | Broker | Implemented | `test_authority_hardening.py` (257 before effects) |
| Non-finite number rejection | Broker | Implemented | `test_authority_hardening.py` (NaN/±Inf, nested) |
| Resource recheck after probe | Broker | Implemented | `test_pr11_followup.py` (read/write withdrawal) |
| Truncation provenance | Result | Implemented | `test_pr11_followup.py` (forged marker, copy, replacement) |
| Awaitable cleanup boundary | Registry / broker | Implemented | `test_pr11_followup.py` (failing close getter) |
| Argument snapshot | Broker | Implemented | `test_review_regressions.py::test_nested_arguments_cannot_change_after_authorization` |
| Immutable schema tree | Registry | Implemented | `test_review_regressions.py` (export, constructor, stored tree) |
| Result revalidation | Broker / result | Implemented | `test_review_regressions.py` (validated copy, tampered result) |
| Unresolved `$ref` containment | Broker | Implemented | `test_review_regressions.py::test_unresolved_reference_returns_schema_unavailable` |
| Fail-closed unknown tool | Broker | Implemented | `test_tool_registry.py::test_unknown_tool_is_reported_without_running_anything` |
| Handler exception containment | Broker | Implemented | `test_tool_registry.py::test_handler_exception_becomes_a_failed_result_and_host_survives` |
| Output truncation | Result contract | Implemented | `test_tool_result.py` (12 cases) |
| Non-root user | Container | Implemented, not run | `docker.py::_resource_flags`, `test_docker_executor.py` |
| Read-only root FS | Container | Implemented, not run | `docker.py::_resource_flags`, `test_docker_executor.py` |
| tmpfs workspace quota | Container | Implemented, not run | `--tmpfs=/workspace`, size from `SandboxLimits` |
| CPU / memory / PID caps | Container | Implemented, not run | `--cpus`, `--memory`, `--pids-limit` in `_resource_flags` |
| Network disabled | Container | Implemented, not run | `--network=none` |
| Capability drop | Container | Implemented, not run | `--cap-drop=ALL`, `--security-opt=no-new-privileges` |
| Timeout + container stop | Launcher | Implemented, not run | Foreground exec timeout force-removes container before stream-reader cleanup; `test_docker_executor.py` |
| Artifact export validation | Launcher | Implemented | `_export`, `_read_file`; Section 3.5 |
| Staging after start (tmpfs mounted) | Launcher | Implemented, not run | Idle container; `test_docker_executor.py` order case |
| Artifact collection before teardown | Launcher | Implemented, not run | Normal completion exports before removal; `test_docker_executor.py` order case |
| Transfer failure is not empty output | Launcher | Implemented | `test_docker_executor.py` |
| Timeout flag for every step | Launcher | Implemented | `test_docker_executor.py` (create/copy/start/run) |
| Teardown reconciled by container name | Launcher | Implemented | `test_docker_executor.py` (absent, ambiguous) |
| Bounded read of an exported file | Launcher | Implemented | `_read_file` (100 KB artifact capped, `ARTIFACT_REJECTED` one byte over) |
| Transfer runs inside the container mount namespace | Launcher | Implemented | `test_docker_executor.py` (`exec`, not `cp`: `cp` reads the rootfs and misses the tmpfs) |
| Export batch is all-or-nothing | Tools | Implemented | `test_week2_boundaries.py` (partial write, failed job) |
| Every tool binds its path(s) to scope | Broker | Implemented | `test_week2_scope_and_fence.py` (15 cases) |
| Generation re-read before the handler | Broker | Implemented | `test_week2_scope_and_fence.py` (advance during probe) |
| Log driver starts with bounded files | Launcher | Implemented, not run | `--log-opt=compress=false` |
| Fixed flag set, no escape hatch | Launcher | Implemented | `test_docker_executor.py` (no `--privileged`, volume, or socket) |
| Image reference cannot be a flag | Launcher | Implemented | `test_week2_boundaries.py` (`-`-prefixed reference refused) |
| Teardown only after a real create | Launcher | Implemented | `test_week2_boundaries.py` (no `rm` after a failed create) |
| Oversized stream truncated, not dropped | Launcher | Implemented | `test_week2_boundaries.py` (9 MiB stream) |
| Deadline re-checked after the last scope read | Broker | Implemented | `test_week2_boundaries.py` (slow adapter, past deadline) |
| Generation must be a non-negative integer | Broker | Implemented | `test_week2_boundaries.py` (boolean, negative) |
| Descriptor-based workspace read | Workspace | Implemented | `test_week2_boundaries.py` (bounded, truncating, FIFO, symlink) |
| Artifact write is all-or-nothing | Python tool | Implemented | `test_week2_boundaries.py` (no partial write) |
| Cleanup failure is not success | Python tool | Implemented | `test_week2_boundaries.py` (`SANDBOX_CLEANUP_FAILED`) |
| Lone surrogate in file content | File tool | Implemented | `test_week2_boundaries.py` (`INVALID_CONTENT`) |
| Input staged per file, no archive buffer | Launcher | Implemented | `_staging_plan` + `exec -i` (`umask 077`); every name validated before the first write |
| Cancellation refused before effects | Broker | Implemented | `test_week3_cancellation.py` (entry, pre-handler, publication) |
| Cancellation during work downgrades the verdict | Broker | Implemented, run | output kept, `CANCELLED`; `test_tool_cancellation.py` |
| Unreadable token fails closed | Cancellation | Implemented | `test_week3_cancellation.py` (raising, missing, unboolable) |
| Kill on cancel or deadline removes the container | Launcher | Implemented, run | `_execute` poll loop; `test_tool_timeout.py`, `test_tool_cancellation.py` |
| No forked child survives teardown | Launcher | Implemented, run | `test_tool_timeout.py::test_a_forked_child_does_not_survive_the_timeout` |
| Interrupted job publishes nothing | Python tool / broker | Implemented, run | `test_tool_timeout.py`, `test_tool_cancellation.py`; publication re-fences while locked |
| Whole-tree byte and file-count quota | Workspace | Implemented, run | `test_workspace_quota.py` (4), `test_week3_quota.py` (10) |
| Reviewer snapshot is immutable and tamper-evident | Snapshot | Implemented | `test_week3_snapshot.py` (23), `test_workspace_artifact_scope.py` (10) |
| Artifact / note download scope denial | Broker | Implemented | `test_workspace_artifact_scope.py`, `test_week3_scope.py` (10) |
| Stop and publication have one outcome | Broker | Implemented | `test_week3_cancellation.py` (before and after commit) |
| Quota accounting is serialised with the write | Workspace | Implemented | `test_week3_quota.py` (two concurrent races) |
| Reviewer capture is strict about unreadable files | Snapshot | Implemented | `test_week3_snapshot.py` (capture and verify) |
| Declared inputs need their own read grant | Python tool | Implemented, run | `test_python_inputs.py`, `test_week3_inputs.py` |
| Reviewer capture sees only committed bytes | Workspace | Implemented | `test_week3_snapshot.py::test_capture_never_observes_a_batch_that_is_rolled_back` |
| Artifact registration cannot precede publication | Python tool | Implemented | `test_week3_inputs.py` (order, failure, cancel, direct commit) |
| The fixture python.exec path forwards the stop to the executor | Runtime port | Implemented | `test_fixture_port.py::test_in_flight_python_exec_cancellation_reaches_the_executor` |
| A failed `docker ps` is not read as zero containers | Test harness | Implemented | `tests/macp/integration/conftest.py` raises |
| Exit status is independent of workload identity | Launcher | Implemented, not run | Foreground `docker exec` status; no workload-writable status file; `test_docker_executor.py` |
| Timeout stops workload before diagnostics | Launcher | Implemented, not run | Immediate forced container removal; `test_docker_executor.py` |
| Typed grant paths resolve to host ResourceIds | Broker | Implemented | `test_pr17_followup.py` |
| Live grant, generation, cancellation, and deadline gate publication | Broker | Implemented | `test_pr17_followup.py`, `test_week2_scope_and_fence.py` |
| Only declared script input is staged and only declared outputs publish | Python tool | Implemented | `test_pr17_followup.py` |

The launcher and container rows marked *not run* describe the state before a
daemon was available on the acceptance host. On 2026-11-21 the image was built
and the `sandbox` suite ran against Docker 29.8.0: all ten checks passed —
non-root identity, read-only root, disabled network, the tmpfs quota, the
timeout kill, cleanup, artifact export, and stream separation (week-2 record,
§4.4). This result predates the 2026-11-22 foreground-exec timeout changes;
those changes are covered by offline regressions but still need a live daemon
run. One host is not a matrix; the Linux and Windows runners still owe their
own confirmation.

### 5.5 Explicit non-goals for week 1

* No `docker run` wrapper, container lifecycle, or cleanup code.
* No seccomp profile beyond Docker's default; a custom profile is a week-2/3 hardening item.
* No guarantee against kernel-level container escape. The platform treats Docker as a strong boundary, not an absolute one.
* No protection against a compromised Docker daemon.
* Git worktrees are **not** an isolation mechanism and are not used as one.
* Host execution is never a fallback. If isolation is unavailable, the operation is refused and reported as failed or not run.

---

## 6. Verification evidence

Environment: macOS (darwin/arm64), Python 3.11 (conda `macp311`), `pydantic 2.14.3`, `pytest 9.2.0`, project installed with `pip install -e . --no-deps`.

```bash
python -m pytest tests/macp/unit/ -q
```

Result:

```text
754 passed, 29 skipped in 18.02s    week-1 baseline
770 passed, 29 skipped in 19.14s    post-merge follow-up
802 passed, 29 skipped in 20.82s    provenance regressions
834 passed, 29 skipped in 21.17s    second-pass findings
843 passed, 29 skipped in 22.46s    context isolation and copy semantics
951 passed, 29 skipped in 30.26s    week-2 tools and self-review (unit only)
984 passed, 29 skipped in 29.53s     week-2 runtime-review fixes (unit only)
1113 passed, 29 skipped              week-3 cancellation, quota, snapshot, scope
```

A combined run of the same unit tree plus
`tests/macp/integration/test_tool_broker.py` reports **1090 passed, 29 skipped in
36.41s**; the integration file adds 20 cases and no skips.

The week-3 sandbox suites add 23 cases
(`-m sandbox tests/macp/integration`, 37 passed, 41 deselected).

The skips are 26 PowerShell-only `test_reference_bootstrap.py` cases plus 3
Windows-only device-semantics cases; none is a passing isolation check.

Targeted suites:

```text
tests/macp/unit/test_path_policy.py         50 passed
tests/macp/unit/test_tool_registry.py       42 passed
tests/macp/unit/test_tool_result.py         12 passed
tests/macp/unit/test_review_regressions.py  38 passed, 3 skipped (Windows only)
tests/macp/unit/test_authority_hardening.py 46 passed
tests/macp/unit/test_pr11_followup.py       16 passed
```

Docker feasibility:

```bash
python -c "import subprocess; raise SystemExit(subprocess.call(['docker', 'version']))"
# exit code 1 — client 29.8.0 present, daemon unreachable
```

Because the daemon is unavailable, no `-m sandbox` test has been executed. Under the acceptance rules, those checks are **not run**, not passed, and no container-based isolation claim is made for week 1.

---

## 7. Week-2 entry criteria

1. Docker Desktop (or a remote engine) is started and `docker version` exits `0` with both client and server versions recorded here.
2. The image is built and pinned by digest; the digest is added to this document and to `docs/acceptance/week-02.md`.
3. `SandboxLimits.planned_docker_flags()` is consumed by the launcher without adding any agent-controlled flag.
4. `-m sandbox` tests cover: read-only root, tmpfs quota exhaustion, `--pids-limit` enforcement, network denial, non-root identity, timeout kill, and post-run cleanup.
5. Artifact export re-validates every path and refuses partial snapshots from interrupted jobs.
