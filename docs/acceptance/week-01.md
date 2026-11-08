# Week 1: Team Acceptance Evidence

The member sections below retain historical evidence from their own snapshots.
The local B/develop integration follow-up records the combined verification;
earlier pending-contract and component-only conclusions describe those snapshots.

## Member A: storage acceptance

## ADR and scope

- Decision date: November 8, 2026.
- Confirmed checkout: `D:\HKUST AIE\NLP\Project`, branch `A`.
- Baseline: `148776de01673b09fe68c3269f9bd4440627440c`.
- Authority: the English v1.2 team card and v1.1 implementation plan, with the
  confirmed correction to exactly 12 Task states.
- MVP target: a coding-task CLI vertical slice with one coordinator and one child,
  maximum delegation depth 1, deterministic fake-provider checks, and Markdown
  or plain-text human-facing artifacts. This persistence increment does not
  claim the scheduler, isolated executor, provider adapter, or entire team gate.
- November 4 contract-freeze checkpoint: **not met**. Available contract commits
  are dated November 8; there is no evidence of completion by November 4. The
  recovery gate is this versioned contract baseline and offline storage evidence,
  not a retroactive on-time claim.
- Deliverables: three storage modules, two unit-test modules, and this record.
  No upstream `evoagentx/` file or dependency was changed. No branch, commit,
  push, provider request, or credential discovery was performed in this increment.

## Versions and persistence boundary

Public record `schema_version` is `1`; SQLite `PRAGMA user_version` and migration
version are `1`; the pinned operation policy is `mvp_policy_v1`. Migration SQL is
checksummed; unknown versions and inconsistent history fail closed. This is not
a general audit of manual live-schema corruption.

`SQLiteStore` uses a local file, foreign keys, WAL, `synchronous=FULL`, and a busy
timeout bounded to 1-30000 ms. An OS file lock excludes another cooperating host;
one owner thread serializes writes. The store rejects calls from an active async
loop, nested transactions, and expired transaction handles. The database must
stay outside agent workspaces: the lock is coordination, not a security sandbox
against arbitrary processes opening SQLite directly.

`commit_command` persists task CAS, operation, event, optional message, outbox,
and commit receipt together. A failed write or commit rolls back the whole unit,
even if a caller catches a write exception inside its context. The lower-level
transaction port also supports atomic budget and mailbox consumption updates.
Callers must not put model, tool, network, or heavy IO work inside a transaction;
the store itself invokes no external-effect callback.

Idempotency keys include authenticated intake scope plus `client_request_id`,
external `(source, external_event_id)`, `(attempt_id, turn_index)`, derived command
identity, dispatch identity, and `(consumer_id, message_id)`. An external event
cannot be rebound to a new client request. Canonical hashes ignore object-key
order but reject different arguments for one operation. Committed replay returns
the original receipt without another state change or effect.

Execution fencing compares durable Task/Attempt generation, plus exact revision
CAS for Task updates. Replacement requires an ended old attempt and no active
jobs; lease expiry alone does not prove termination. Delivery claims have their
own owner, expiry, and revision. Committed completion notifications remain
deliverable after their producer finishes; they grant no execution or acceptance
authority. New tool execution still requires current authority, generation,
lease, and deadline.
The enqueue exception is restricted to a real terminal transition in the same
transaction and a newly appended event for that exact task revision. It cannot
be used to publish fresh messages from already paused, cancelled, or revoked work.

Unknown usage stays JSON `null`, including tokens, actual cost, duration, and
reservation actuals. Estimates never fill actual fields. Unknown request usage
retains its hold; root-ledger checks reject duplicate allocation and cyclic
ancestry. Late observed usage can be recorded for accounting without authorizing
old-generation effects. Tool outbox recovery requires the exact registered typed
argument schema; no pickle, dynamic imports, or unchecked model construction.

The crash test exits a real subprocess after commit and before dispatch, then
checks one recovered intent and atomic consumer receipt/state updates. This is
durable intent and local deduplication, not exactly-once external effects. Worker
completion and trusted task acceptance remain separate.

## Interface examples

One untrusted `TurnDecision` contains a child TaskSpec, not authoritative IDs:

```json
{
  "kind": "spawn_subagent",
  "args": {
    "profile_id": "worker",
    "objective": "Identify parser edge cases in the authorized snapshot.",
    "acceptance_criteria": ["Publish reproducible cases as Markdown."],
    "budget": {"max_model_calls": 2, "max_tokens": 1000},
    "deadline_seconds": 180
  }
}
```

After checking profile, scope, root budget, and depth, the host binds the child
assignment. These deterministic example IDs illustrate the interface; production
IDs come from the host, never from model output:

```python
child = Task(
    task_id="task_00000000000040008000000000000002",
    run_id="run_00000000000040008000000000000001",
    parent_task_id="task_00000000000040008000000000000001",
    objective="Identify parser edge cases in the authorized snapshot.",
    acceptance_criteria=("Publish reproducible cases as Markdown.",),
    assignee="session_00000000000040008000000000000002",
    grant_id="grant_00000000000040008000000000000002",
)
```

The host persists matching Run/Grant/Session/Task records in one transaction.
This example does not claim an implemented delegation engine or completed run.

## Local evidence

The candidate snapshot contains baseline tracked files plus only these six new
deliverables. The untracked local-language reference is intentionally absent.
No local `.env` is read or copied; the tracked `.env.example` is checked as an
empty-credential template. Local references may remain non-English; the commit
candidate must not contain them.

Environment: Python 3.11.15 on Windows, SQLite 3.51.2, Pydantic 2.14.3,
pytest 9.2.0, pytest-asyncio 1.4.1.post1, Ruff 0.17.4, and setuptools 79.0.1.
No packages were downloaded or dependency files modified. The existing isolated
environment installed this candidate with
`python -m pip install --no-index --no-deps --no-build-isolation -e .` (exit 0).

Verification source:
`C:\Users\25965\AppData\Local\Temp\macp-storage-acceptance-d65ff9287f0f4baaa8785fb3f4dc24d7\source`.
It was created by `git archive --format=tar --output ... HEAD` and `tar -xf ...`
(both exit 0), followed by an explicit six-file copy, not a recursive copy of the
local worktree. SHA-256 comparison confirmed that each deliverable matched the
original checkout. Read-only branch/HEAD/status checks confirmed branch `A` and
the baseline above. No files were staged.

The `python` command below resolves to:
`C:\Users\25965\AppData\Local\Temp\macp-ci-a-1d825bdeaa0c4627871d401582894bef\venv\Scripts\python.exe`.
Commands ran from the candidate source with empty `PYTHONPATH` and
`PYTHONDONTWRITEBYTECODE=1`. Required acceptance commands are reproduced exactly.

| Command | Exit | Selected | Passed | Failed | Skipped | Observed result |
| --- | --- | --- | --- | --- | --- | --- |
| `python -m pytest -q tests/macp/unit/test_contracts.py tests/macp/unit/test_store.py tests/macp/unit/test_idempotency.py` | 0 | 308 | 308 | 0 | 0 | 7.41 seconds |
| `python -m macp --help` | 0 | N/A | N/A | N/A | N/A | CLI foundation help; no task execution implied |
| `python scripts/check_project_artifacts.py` | 0 | N/A | N/A | N/A | N/A | 538 baseline records and 470 English text files verified |
| `python -m pytest -q` | 0 | 358 | 358 | 0 | 0 | 124.39 seconds; includes offline distribution and packaging checks |
| `python -m ruff check --no-cache src/macp tests/macp scripts` | 0 | N/A | N/A | N/A | N/A | All checks passed |
| `python -m ruff format --no-cache --check src/macp/storage tests/macp/unit/test_store.py tests/macp/unit/test_idempotency.py` | 0 | N/A | N/A | N/A | N/A | Five Python files already formatted |
| `git diff --exit-code -- evoagentx pyproject.toml .github` | 0 | N/A | N/A | N/A | N/A | Protected paths unchanged in the original checkout |
| `git diff --cached --exit-code` and `git diff --check` | 0 each | N/A | N/A | N/A | N/A | Index unchanged; no tracked whitespace errors |
| PowerShell allowlist SHA-256, ASCII, and whitespace checks | 0 | N/A | N/A | N/A | N/A | Six authored files are ASCII, clean, and match the candidate |
| PowerShell credential-pattern scan over the candidate allowlist | 0 | N/A | N/A | N/A | N/A | 470 text files; no private-key blocks or known credential-token patterns |

The artifact checker found no Han characters, including escaped JSON text, in
the candidate and verified empty example API keys. The additional credential
scan checked private-key blocks and known long-form token patterns without
printing contents. No credentials or credential leaks were detected within
this inspected candidate scope. Neither check proves the absence of every
possible secret in arbitrary binary data or remote Git history. No local `.env`
was read, copied, or included.

Development runs were not all green: the first focused run selected 265 cases
(264 passed, 1 failed); the external-event rebinding expectation was corrected
and split into exact replay and conflict cases. An expanded 301-case run had
300 passed and 1 failed because a changed terminal observation returned the
wrong error class; it now raises a conflict and is covered by regression tests.
Intermediate green focused runs had 268, 301, and 306 cases; an earlier complete
snapshot run had 351 passing cases. All reported counts have zero skips. They
are superseded by the final 308/358 results above.

An initial Ruff attempt exited 1 because of cache-directory permissions; the
no-cache check then exposed nine style issues, which were corrected. A later
format-only check exited 1 before final formatting. Final lint and formatting
checks both exited 0. Initial acceptance-directory creation was permission
blocked; explicitly approved directory creation succeeded. Read-only inspection
included a file-name lookup miss, then used the actual discovered paths. These
setup/inspection errors are not presented as passing tests.

Local commands replace a new CI link for this uncommitted increment. Earlier CI
results cover only the baseline and are not evidence for these new storage files.

## Not run and limitations

- Live DeepSeek/HKGAI requests and real tool-result round trips: not run; no
  credentials, environment-file access, or online services were authorized.
- Real Docker isolation and execution broker: not run; a later tool integration
  gate owns these. A local subprocess is not sandbox verification.
- Full scheduler, coordinator-to-child CLI task, trusted evaluator, and complete
  team Week 1 gate: not run; this increment is a persistence component.
- Python 3.10 and Linux execution: not run locally; measured execution uses
  Python 3.11.15 on Windows. Compatibility annotations remain unchanged.
- Peer negotiation and multiple task sessions sharing one logical agent identity:
  not implemented by this MVP schema. Version 1 uses fresh agent/session IDs; it
  does not claim the later full-platform peer-assignment capability.
- Remote CI, commit, and push for this increment: not run; no new authorization
  was assumed. Remote history was not audited or rewritten.

## November 8, 2026 follow-up: four P2 review fixes

The earlier sections retain their historical 308/358-test evidence. This
follow-up starts from `a78a6a2d50d0375aa45499e2bdfc044750a79082` in the detached
Member A review checkout. It covers only these
review findings, not D integration or the complete team Week 1 gate:

- Persisted unknown usage now accepts complete, monotonic observation snapshots
  while its hold is reserved or uncertain. Known values, attribution, estimates,
  and provenance cannot be rewritten. Replay retains the first usage identity;
  supplementation after generation changes remains accounting-only.
- Request and parent-allocation monetary totals must match their evidence and
  currency. Unknown values are not zero, mixed-currency totals are not converted,
  and unknown descendants cannot close under monetary holds. Empty allocations
  cannot fabricate calls, tokens, or monetary charges.
- Validated tool decisions and argument envelopes support checked copies using
  their nonserialized live host context, with fresh schema, reference, policy,
  and authorization validation. Storage-only contexts cannot authorize copies.
- The README lightweight test setup includes Pydantic 2. Its current checksum
  and reason were synchronized in the provenance ledger; original source hashes,
  record counts, other entries, and verification rules were not changed.

There are 114 new regression cases: 67 accounting, 45 contextual-copy, and two
README setup/provenance cases. SQLite schema/migration version remains 1;
`evoagentx/`, `pyproject.toml`, and `.github/` were not changed. Terminal usage
remains immutable except for exact replay; this is not a post-settlement billing
adjustment mechanism.

### Reproduction environment and results

A new isolated Python environment was created and the revised README's minimal
build/test dependencies were installed, including `pydantic>=2.9,<3`. Package
download required an approved retry after the initial sandbox network failure.
Execution used Python 3.11.15, SQLite 3.51.2, Pydantic 2.14.3, pytest 9.2.0,
pytest-asyncio 1.4.1.post1, Ruff 0.17.4, and setuptools 79.0.1 on Windows.

The `python` command in this section resolves to
`C:\Users\25965\AppData\Local\Temp\macp-p2-clean-5197dcc813d048ab8fa8e7c09d6bbfb7\venv\Scripts\python.exe`.
Commands ran from the sibling `source` directory with empty `PYTHONPATH` and
`PYTHONDONTWRITEBYTECODE=1`. That candidate was built with `git archive` of the
baseline plus an explicit nine-file overlay, verified with SHA-256 comparisons.
No local `.env` or unrelated untracked files were copied. The candidate was
installed with `python -B -m pip install --no-index --no-deps --no-build-isolation -e .`
(exit 0), so isolated packaging and CLI checks used this candidate, not an older
editable installation. This follow-up record was appended after the test runs.

The focused command was:

```text
python -B -m pytest -q -p no:cacheprovider tests/macp/unit/test_contracts.py tests/macp/unit/test_store.py tests/macp/unit/test_idempotency.py tests/macp/unit/test_accounting_reconciliation.py tests/macp/unit/test_tool_decision_copy.py tests/macp/unit/test_readme_setup.py
```

| Check | Exit | Observed result |
| --- | --- | --- |
| Focused command above | 0 | 422 passed, 0 skipped, 10.36 seconds |
| `python -B -m pytest -q -p no:cacheprovider` | 0 | 472 passed, 0 skipped, 112.30 seconds; includes offline packaging checks |
| `python -B -m ruff check --no-cache src/macp tests/macp scripts` | 0 | All checks passed |
| `python -B -m ruff format --no-cache --check src/macp/contracts/decisions.py src/macp/storage/sqlite_store.py tests/macp/unit/test_tool_decision_copy.py tests/macp/unit/test_readme_setup.py tests/macp/unit/test_accounting_reconciliation.py` | 0 | Five Python files already formatted |
| `python -B scripts/check_project_artifacts.py` | 0 | 538 baseline records and 473 English text files verified |
| `python -B scripts/check_upstream_baseline.py` | 0 | 538 adaptation records verified |
| `python -B -m macp --help` and installed `macp --help` | 0 each | CLI foundation help only |
| `git diff --exit-code -- evoagentx pyproject.toml .github src/macp/storage/migrations.py` | 0 | Protected implementation/dependency/CI paths unchanged |
| `git diff --cached --exit-code` and `git diff --check` | 0 each | Index unchanged; no tracked whitespace errors |

Regression reproductions failed before their fixes. The initial integrated full
run passed 471 tests, but the separate provenance check caught the stale README
checksum; a second README regression and the ledger update addressed it. A
formatter-induced lint suppression placement was corrected before the final
checks. A broader formatting probe also flagged pre-existing layout in
`ports.py`; its unrelated layout was retained, and the final format command is
limited to the five files listed above.

Independent cross-review confirmed that usage updates preserve transaction
rollback and generation boundaries, checked tool copies do not inherit stale
authorization, and the empty-allocation fix does not block observed model
requests. These are local offline component results. No live provider calls,
Docker execution, remote CI, branch creation, commit, push, or D merge was run.

## Week 1 Member D: Evaluation, Observability, and CI

Run ID: `week-01-member-d-20261107`
Environment: Windows, Python 3.11.7, local deterministic fixtures
CI workflow: [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)

### Delivered contracts

- `src/macp/evaluation/fixtures.py` loads two immutable Python repair fixtures and verifies every declared file with SHA-256 before use.
- `src/macp/evaluation/scoring.py` accepts only schema-valid evidence with a successful public-test exit status, a measured elapsed duration, and an artifact hash. An agent completion claim cannot override a failed test.
- `src/macp/telemetry/records.py` records outcome, elapsed time, attempts, observed tool exit status, and provider usage only when it was supplied by a provider.
- Fixture manifest SHA-256: `72eca3ef433c6594e48732a525c61af5a3479e48d06df9de15e3333fc85b731f`.

### Fixture registry

| Fixture | Objective | Correct solution | Intentionally incorrect solution |
| --- | --- | --- | --- |
| `inclusive-sum` | Include every input number. | Passes public tests. | Fails the final-number assertion. |
| `display-name` | Trim whitespace and preserve title case. | Passes public tests. | Fails the title-case assertion. |

Each fixture includes an initial file, independently authored public tests, correct and intentionally incorrect repair candidates, and SHA-256 entries for all declared files.

### Executed verification

| Command | Exit code | Result |
| --- | ---: | --- |
| `.\\.venv311\\Scripts\\python.exe -m pytest -q tests/macp/unit/test_fixture_registry.py tests/macp/unit/test_packaging.py` | 0 | `14 passed in 3.93s` |
| `.\\.venv311\\Scripts\\python.exe -m ruff check src/macp tests/macp scripts` | 0 | All checks passed. |
| `.\\.venv311\\Scripts\\python.exe scripts/check_project_artifacts.py` | 0 | Passed after excluding ignored local IDE metadata from the repository-artifact scan. |
| Incorrect `inclusive-sum` candidate public test | 1 | `1 failed, 1 passed`; the failed assertion observed `1 == 6`. |

The raw incorrect-candidate output and exit code are retained locally at `.macp/runs/week-01-member-d-20261107/`. This ignored runtime directory contains no credentials or provider requests.

### Environment note

The required Member D command passed. A separate full-suite attempt stopped in the pre-existing distribution suite after two tests because this local Windows sandbox denied `setuptools` permission to rename an sdist from its sandboxed temporary directory (`WinError 5`). This environment failure is not counted as a fixture or scoring pass and should be rechecked by the existing GitHub Actions matrix.

### Acceptance conclusion

Accepted for Member D Week 1 deterministic scope. The fixtures, scoring rule, telemetry schema, unit checks, and Python 3.11 CI step are present and the deliberately incorrect candidate produced a real failing public-test result. These records do not claim live-provider, Docker-sandbox, or end-to-end runtime verification.

### Member D shared-contract integration follow-up (2026-11-08)

Member A's Week 1 changes were merged into the local D branch before this
follow-up. The integration adds `score_handoff()` in
`src/macp/evaluation/scoring.py`, consuming the shared `HandoffResult`,
`CheckEvidence`, and `SnapshotRef` contracts. It compares submitted checks with
host-resolved durable observations and the candidate snapshot, rejects failed or
timed-out checks, and leaves missing observations inconclusive. Current scope,
generation, artifact references, and required check coverage remain the host
verifier's responsibility. The evaluator itself performs no task-state mutation.

`export_observations()` in `src/macp/telemetry/records.py` exports shared tool and
usage records while preserving nullable fields and provider/fake provenance.
The original fixture scoring entry point remains available; production callers
must explicitly integrate the host-verified handoff entry point.

`tests/macp/unit/test_handoff_scoring.py` covers successful verification, failed
checks despite a completion claim, timeout, missing durable results, candidate
snapshot mismatch, denied host verification, and tool-observation export.

#### Local verification supplied by the developer

Evidence source: terminal output supplied by the developer in this chat on
2026-11-08 (Asia/Taipei). These results were not independently rerun for this
documentation update. The terminal showed the active `.venv311` environment and
the repository root `E:\\HKUST-MAIE5221-NLP_Project-`. No separate run identifier,
raw-output archive, or explicit shell exit-code printout was supplied for this
follow-up; none is invented here.

| Command | Observed result |
| --- | --- |
| `python -m pytest -q tests/macp` | 487 passed in 119.44 seconds; no failures or skips reported |
| `python scripts/check_project_artifacts.py` | Verified 538 baseline records and 489 English text files; starter configuration checks passed |
| `python -m ruff check src/macp tests/macp scripts` | All checks passed |

The earlier local distribution temporary-directory permission failure did not
recur in this reported full-suite run. The original failure record above remains
part of the historical evidence.

#### Integration status and remaining work

The reported offline component suite passes after integration. Runtime wiring of
the durable check resolver, current host verification, and consumption of the
acceptance verdict still requires coordination with Member A. Remote CI status
was not supplied for this follow-up. These observations establish no live-provider,
Docker-isolation, or end-to-end runtime acceptance result.

### Member D PR review corrections (2026-11-09)

- Durable SQLite read and verification errors now produce an inconclusive verdict.
  A regression test uses a temporary SQLiteStore with a renamed operations table
  to exercise a real database read failure rather than only a mock exception.
- Handoff scoring inspects every check. Verified failures take precedence over
  missing, incomplete, or unreadable checks in either order; failure reasons are
  sorted to keep the complete verdict independent of check ordering.
- Legacy fixture scoring requires finite, non-negative elapsed time and at least
  one canonical lowercase SHA-256 hash. Empty, malformed, or partially invalid
  hash collections and non-finite durations are rejected.

Focused verification:
`python -m pytest -q tests/macp/unit/test_handoff_scoring.py tests/macp/unit/test_fixture_registry.py`
completed with 37 passed in 3.61 seconds. Project-wide Ruff checks passed.

The full offline suite completed outside the Windows execution sandbox with
508 passed in 129.42 seconds. That run started before the final host-verifier
database-error test was added; the subsequent 37-test focused run includes that
additional regression. The isolated distribution rerun passed all five tests in
37.81 seconds. Project artifact validation verified 538 baseline records and
489 English text files, and `git diff --check` passed. The initial sandboxed full
run encountered environment failures and is not reported as passing.

## Member B: original offline worker evidence

Date: 2026-11-07. Baseline: `e7e0c91`. This accepts B's offline implementation;
A's shared-contract freeze and the whole team's gate remain pending.

## Delivered

- Fixed fake BaseLLM responses with sync/async/batch API and request snapshots.
- Real Agent/Action integration returning the validated decision in Message.content.
- Strict shared decisions, typed failures, one logical request and no hidden repair.
- Authorized, bounded context; fresh sibling memory; duplicate/overlapping turn denial.
- Actual attempt/timing/version records; unavailable tokens/cost remain null.
- Cold-import checks without optional runtimes or network; missing validators fail closed.

## Reproduce

Use Windows CMD from the repository root with Python 3.11 activated. Local checks
use the ignored `.venv-b` environment (Python 3.11.15), separate from Anaconda base.

```cmd
python -m pip install -r requirements-adapter.txt "setuptools>=64" wheel pytest pytest-asyncio ruff
python -m pip install --no-deps --no-build-isolation -e .
python -m pytest -q
python -m macp.agents.demo
python -m macp.agents.demo --invalid
python -m ruff check src/macp tests/macp scripts
python scripts/check_project_artifacts.py
```

The valid demo exits 0 after one request. The invalid demo rejects a forged
permission field, exits 2 after one request and does not retry. Both dispatch
zero tools and report `task_acceptance="not_evaluated"`. They are adapter checks.
Windows socket guards allow asyncio's internal socketpair only; ordinary network
connections are denied. Cancellation before provider entry records zero attempts.

## Verification

The post-cleanup offline suite passed 124 tests in 161.63 seconds, including
72 focused B unit cases and two demo integration cases, without skips or warnings.
Ruff, source/English checks (538 baseline records and 471 English text files),
and `git diff --check` passed. Wheel/sdist checks retain every module after
removing four redundant package initializers; the installed CLI also passes
outside the checkout.

Tested runtime: Python 3.11.15, Pydantic 2.14.3, jsonschema 4.26.0, compatible SDK
2.54.0, pytest 9.2.0, pytest-asyncio 1.4.1.post1. No live client is constructed.

## Handoff and limitations

[ADR 0001](../adr/0001-bounded-worker-contract.md) records the observed import
failure, adaptations and draft schema. A confirms contracts/admission/persistence;
C supplies schemas and real tool evidence; D independently determines acceptance.
Fixed responses and host fixtures are retained in the unit tests.

Live calls, Docker, durable state, authenticated grants/reservations, repair-task
execution and hosted CI were not verified. Week 2's runner/tool-result/handoff and
Week 3's correction/retry/live smoke remain separate deliverables. Required tests
and source/attribution records are retained for later review.

## Member B: local develop integration (2026-11-08)

Integration baseline: `origin/develop` at
`07f858ba84e4d85f7504be81b6067365711ddb28`, including the merged Member A and
Member D increments. Local branch: `B`. The naming rules are preserved in
`AGENTS.md`, `CONTRIBUTING.md`, and the implementation plan.

The shared contract, storage, evaluation, and telemetry implementation files
match this develop baseline exactly. B's existing lazy backend adaptations and
minimal dependency file are preserved. The shared decision draft is replaced by
A's version 1 contracts, and B invokes `parse_decision` with an explicit host
`DecisionContext`. Tool proposals use registered strict, frozen typed models
and explicit reference validators. Missing authorization fails closed, and
checked tool copies retain A's live authorization behavior.

Host request and context identities now use shared UUID4 identifiers; profile
versions use the registered-name format. Result claims supply
`check_operation_ids` and `remaining_issues`, messaging uses plural recipients
and a channel, and waits include the correlation alternative. Schema, prompt,
and context metadata identify version 1. Host existence registries are kept out
of prompts; the host selects separate visible reference/profile/capability/tool
subsets without granting authority by visibility.

The offline demo and tests follow these contracts. README and CI resolve the
same minimal adapter and Pydantic 2 requirements. This document keeps the A, B,
and D historical records, and the provenance ledger keeps all 538 original
hashes and adaptation records. Earlier local B evidence describes its original
snapshot and does not override the integrated follow-up.

Verification used the existing ignored `.venv-b` environment with Python
3.11.15, Pydantic 2.14.3, pytest 9.2.0, and Ruff 0.17.4. In the following
Windows CMD commands, activate that Python environment first:

```cmd
python -m pytest -q
python -m ruff check src/macp tests/macp scripts
python scripts/check_upstream_baseline.py
python scripts/check_project_artifacts.py
```

Final integrated verification:

| Check | Exit | Observed result |
| --- | --- | --- |
| `python -m pytest -q` | 0 | 589 passed, no skips or warnings, 275.67 seconds |
| `python -m ruff check src/macp tests/macp scripts` | 0 | All checks passed |
| `python scripts/check_upstream_baseline.py` | 0 | All 538 adaptation records verified |
| `python scripts/check_project_artifacts.py` | 0 | 538 baseline records and 504 English text files verified |
| `python -m macp.agents.demo` | 0 | Valid version 1 result claim, one fake request, zero tool dispatches |
| `python -m macp.agents.demo --invalid` | 2 (expected) | Forged authority rejected, one fake request, zero tool dispatches |
| `git diff --check` and staged whitespace check | 0 | No unresolved conflicts or whitespace errors |
| Source comparison with the develop baseline | 0 | Shared contracts, storage, evaluation, and telemetry unchanged |

The initial focused run exposed an obsolete error-precedence expectation. A
subsequent README check caught its not-yet-synchronized hash; both were corrected
before the final full run. Six integration regression cases cover missing and
denied host authorization, the obsolete result outcome, strict identity copies,
live tool-copy authorization, private registry projection, and explicit visible
prompt subsets. The missing-authorization case updates the earlier draft check;
the six added cases raise the combined suite from 583 to 589 tests.

No live provider request, Docker execution, remote CI run, or push is part of
this local integration. Durable scheduling, tool dispatch, and end-to-end
repair-task acceptance remain their separate integration gates.
