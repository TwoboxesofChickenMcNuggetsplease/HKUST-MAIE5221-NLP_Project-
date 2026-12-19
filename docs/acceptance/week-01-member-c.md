# Week 1 — Member C: Tools and Isolation

**Owner:** chenruichao (C)
**Date:** 2026-11-13
**Branch:** `C`, based on `develop` at `4ae2e15`
**Status:** Week-1 offline deliverables complete. Container isolation is
designed and documented but **not implemented and not run**.

This record supplements `docs/acceptance/week-01.md` (Member A's storage
record) rather than editing it, so each owner's evidence stays attributable.
It covers the four week-1 items on the C card: registry/broker contract,
Docker feasibility and isolation plan, workspace path policy, and negative
tests.

---

## 1. Scope

Delivered:

* a deny-by-default workspace path policy;
* a tool result contract with bounded output;
* a declarative registry with handlers separated from schemas;
* an authorising broker that fails closed and never raises on request errors;
* unit tests for all three;
* a threat model and a Docker feasibility record.

Not delivered, by design (week-2 work):

* any `docker run` wrapper, container lifecycle, or cleanup;
* timeout enforcement and process-tree termination;
* artifact export and snapshot validation;
* resource quotas enforced by a real container.

## 2. Deliverables

| Path | Purpose | Tests |
| --- | --- | --- |
| `src/macp/sandbox/policy.py` | `validate_workspace_path`, `SandboxSecurityError`, `SandboxLimits` | `test_path_policy.py` |
| `src/macp/sandbox/__init__.py` | Package exports; no import side effects | — |
| `src/macp/tools/result.py` | `ToolResult`, stream truncation | `test_tool_result.py` |
| `src/macp/tools/registry.py` | `ToolDefinition`, `RegisteredTool`, `ToolRegistry` | `test_tool_registry.py` |
| `src/macp/tools/broker.py` | `ToolBroker.dispatch`, `ToolErrorCode` | `test_tool_registry.py` |
| `src/macp/tools/__init__.py` | Package exports | — |
| `tests/macp/unit/test_review_regressions.py` | Regression coverage for the six review findings | itself |
| `docs/acceptance/sandbox_threat_model.md` | Feasibility, image plan, isolation policy, threat analysis | — |
| `docs/acceptance/tool_layer_interfaces.md` | Schema and result examples for B and D | — |

## 3. Verification

Environment: macOS 14 (darwin/arm64), Python 3.11 via conda env `macp311`,
`pydantic 2.14.3`, `pytest 9.2.0`, project installed with
`pip install -e . --no-deps`. `ruff` 0.x with the repository configuration.

### 3.1 Full unit suite

```bash
python -m pytest tests/macp/unit/ -q
```

Result: **754 passed, 29 skipped**, exit code 0.

Post-merge follow-up: **770 passed, 29 skipped** (the same
suite plus `test_pr11_followup.py`).

Second follow-up, provenance regressions: **834 passed, 29 skipped**,
adding `test_truncation_evidence.py` (56 cases) and
`test_final_authority.py` (8 cases).

Third follow-up, context isolation and copy semantics: **843 passed, 29 skipped**.

The skips are 26 `test_reference_bootstrap.py` cases that require PowerShell,
which is unavailable on this host, plus 3 Windows-only device-semantics cases.
None is a passing isolation check.

### 3.2 C-specific suites

```bash
python -m pytest -q \
  tests/macp/unit/test_path_policy.py \
  tests/macp/unit/test_tool_registry.py \
  tests/macp/unit/test_tool_result.py \
  tests/macp/unit/test_review_regressions.py
tests/macp/unit/test_authority_hardening.py
tests/macp/unit/test_pr11_followup.py
```

Result: **188 passed, 3 skipped**, exit code 0.

Post-merge follow-up: **204 passed, 3 skipped**, adding
`test_pr11_followup.py` (16 cases).

| Module | Collected | Passed | Failed | Skipped |
| --- | --- | --- | --- | --- |
| `test_path_policy.py` | 50 | 50 | 0 | 0 |
| `test_tool_registry.py` | 42 | 42 | 0 | 0 |
| `test_tool_result.py` | 12 | 12 | 0 | 0 |
| `test_review_regressions.py` | 41 | 38 | 0 | 3 |
| `test_authority_hardening.py` | 46 | 46 | 0 | 0 |

### 3.3 Lint

```bash
python -m ruff check src/macp/sandbox src/macp/tools tests/macp/unit/ docs
```

Result: `All checks passed!`, exit code 0.

### 3.4 Docker feasibility

```bash
python -c "import subprocess; raise SystemExit(subprocess.call(['docker', 'version']))"
```

Result: exit code **1**.

| Item | Observed |
| --- | --- |
| Client version | 29.8.0 |
| Client API version | 1.56 |
| OS/Arch | darwin/arm64 |
| Context | desktop-linux |
| Server version | unavailable |
| Error | cannot connect to `unix:///Users/roychen/.docker/run/docker.sock` |

Conclusion: the client is present and recent, the daemon is not running.
Container isolation is therefore **not verified**, and `pytest -m sandbox` is
recorded as **not run**. No host fallback exists: `ToolBroker` returns
`TOOL_UNAVAILABLE` when a prerequisite probe fails.

## 4. Requirement trace (C, week 1)

| Requirement | Status | Evidence |
| --- | --- | --- |
| Registry/broker contract with schemas and handlers separated | Met | `registry.py`, section 5 of `tool_layer_interfaces.md` |
| Availability probe | Met | `RegisteredTool.is_available`, probe failure treated as unavailable |
| Parameter validation | Met | JSON Schema in `ToolBroker._check_params`; `INVALID_PARAMS` |
| Allowed operations | Met | `_grant_permits`: exact name or capability, no wildcard |
| Allowed resource scope | Met | `_resources_permitted`: readable/writable, directional, batch-all |
| Size-bounded `ToolResult` | Met | 4000 chars per stream, 1000 for summary |
| Availability is not permission | Met | authority checked before availability |
| Docker feasibility record | Met | Section 1 of the threat model |
| Image build plan | Met | Section 2 of the threat model |
| Private workspace path policy | Met | `policy.py`, 50 tests |
| CPU/memory/PID/time/output/workspace limits | Met (plan) | `SandboxLimits`, `planned_docker_flags()` |
| Threat model | Met | `sandbox_threat_model.md` |
| Authorised paths pass; traversal/symlink escape refused | Met | 35 negative path cases in `test_path_policy.py` |
| Refuse when isolation is missing, never fall back to host | Met | `TOOL_UNAVAILABLE`; documented invariant |
| Record client/server availability and missing controls | Met | Threat model §1.3, §5.5 |
| Docker version recorded with the prescribed command | Met | §3.4 above |
| Schemas and results retained for B and D | Met | `tool_layer_interfaces.md` |
| Review findings hardened with regression coverage | Met | `test_review_regressions.py` and `test_authority_hardening.py` (84 passed at `023ed14`; 100 after the follow-up) |

## 5. Not run and known gaps

* **Container isolation — not run.** The daemon is unavailable. Every
  `-m sandbox` check is unexecuted, not passed.
* **Directory junctions — not tested.** Junction semantics are Windows-only;
  this host cannot construct one. POSIX symlink escape, including intermediate
  directories, parent pivots, loops, and prefix collisions, is covered.
* **TOCTOU — mitigated, not eliminated.** Path admission is a check, not a
  file descriptor. Duplicate re-validation and `O_NOFOLLOW`-style opens are
  scheduled with the week-2 file tools.
* **Timeout — not enforced.** `ToolResult.timed_out` is always `false` in
  week 1; interrupting a handler needs process isolation.
* **Artifact IDs — not verified.** The broker accepts handler-supplied ids;
  immutability and export validation are week-2 work.
* **Real container flags — validated as strings, not executed.** 
  `planned_docker_flags()` is a pure projection with unit coverage.

## 6. Security invariants established this week

1. A path is returned only if it is a **proper descendant** of the resolved
   workspace root; every refusal raises `SandboxSecurityError`.
2. A registered tool is **not** an authorised tool; authority is checked at
   dispatch time, after the grant was issued.
3. A tool grant is **not** a resource grant; resource authority is directional
   and checked per call.
4. Request-level failures never raise; they become typed `ToolResult` values.
5. Output is bounded before the result object exists, and re-bounded whenever
   a result is copied or rebuilt.
6. Missing isolation is a refusal, never a host fallback.
7. Windows device names (including extension and trailing-dot aliases) are
   never admitted as workspace files.
8. Authorisation and execution observe the same private argument snapshot.
9. Artifact references are an immutable tuple, and a tampered result becomes
   `HANDLER_ERROR`.
10. An unresolvable `$ref` fails closed as `SCHEMA_UNAVAILABLE` instead of
    interrupting the host.

## 7. Files added

```text
docs/acceptance/sandbox_threat_model.md
docs/acceptance/tool_layer_interfaces.md
docs/acceptance/week-01-member-c.md
src/macp/sandbox/__init__.py
src/macp/sandbox/policy.py
src/macp/tools/__init__.py
src/macp/tools/broker.py
src/macp/tools/registry.py
src/macp/tools/result.py
tests/macp/unit/test_path_policy.py
tests/macp/unit/test_tool_registry.py
tests/macp/unit/test_tool_result.py
tests/macp/unit/test_review_regressions.py
tests/macp/unit/test_authority_hardening.py
tests/macp/unit/test_pr11_followup.py
```

No file owned by A, B, or D was modified.

## 8. Week-2 entry criteria

1. Docker daemon running; `docker version` exits 0; client and server versions
   recorded here.
2. Image built and pinned by digest.
3. Launcher consumes `planned_docker_flags()` without accepting agent-supplied
   flags.
4. `-m sandbox` covers read-only root, tmpfs quota, PID limit, network denial,
   non-root identity, timeout kill, and cleanup.
5. Artifact export re-validates paths and rejects partial snapshots.
