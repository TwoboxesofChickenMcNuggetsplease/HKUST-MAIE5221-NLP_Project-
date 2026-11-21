# Week 3 Member D Report and Release Checklist

Status: independent reporting and evidence tooling implemented and tested.
The approved v1.3 single-agent versus fixed Coder-Reviewer pilot and complete
release gate remain **not run** pending A/B/C runtime and isolation evidence.

Latest check (November 21): C's new executor failed seven of eight actual Docker
cases; A's host and B's Reviewer are still unavailable. D's new Docker recorder
rejects skipped/missing/failed cases and retains exact source/image evidence.
The expanded D component gate passed 175 tests. The new CI configuration remains
local and has not run on GitHub. See the
[continuation record](continuation-check-2026-11-21.md). The full release remains
unaccepted; passing component checks do not close the runtime dependencies.

Historical source update (November 17): B's workspace runner is available and D's
workspace trace adapter has passed eight interface scenarios. Six C interface
scenarios also pass on the newer source. The user approved v1.3; its additional
pipeline/workbench requirements below supersede the original generic comparison.
See [team interface verification](team-interface-check.md) for actual evidence.
The fixed-pipeline reporter is now implemented with 166 passing D component
checks. Actual paired executions and the backend-dependent workbench remain
unrun. The final implementation follow-up below supersedes the initial generic
reporter limitation without relabeling historical pilot evidence.

## Requirement and implementation mapping

Authority: the Week 3 Member D card in
[team_execution_and_acceptance.md](../team_execution_and_acceptance.md).

`src/macp/evaluation/pilot.py` provides immutable `PilotConfig`,
`PilotTrial`, and `PilotReport` records plus a Markdown rendering command.
The frozen configuration includes provider/model, tool/fixture/evaluator/sandbox
hashes, and shared root request/token budgets. Canonical JSON determines its
fingerprint. Each fixture and repetition must have exactly one planned trial
per mode; unavailable trials remain explicit `not_run` entries.

Executed trials retain run ID, fixture/hash, root attempt, outcome, reason,
interventions, and complete run/usage records. Reused run IDs, duplicate trials,
configuration drift, provider/model mismatches, child or superseded root
attempts, and incompatible task topology are rejected. Accepted trials require
an accepted root with valid artifact/check evidence and complete request
coverage. Proven request/token overruns across root and descendants prevent
acceptance; unknown token values remain unknown and do not become estimated
actuals. Host policy remains responsible for reservations and authorization.

Completion rate is accepted executed trials divided by all executed trials.
Rejected, inconclusive, cancelled, and interrupted runs remain in the
denominator. Unexecuted trials are counted separately; no executions means a
null rate. Every failed child and retry remains visible in the underlying
summary. Reports are descriptive and make no statistical-significance claim.

These models validate consistency, not authenticity. The host must supply
trusted observations and a verified configuration snapshot; manually setting a
configuration hash is not evidence that a runtime used it. Simulated component
reports and actual local fixture probes do not establish an agent pilot.

## Clean-environment component reproduction

The following setup was executed in a newly created environment on Windows,
using Python 3.11.7. This reproduces components from the current checkout,
including uncommitted changes; it is not a clean-checkout runtime demonstration.

```powershell
.\.venv311\Scripts\python.exe -m venv .venv-report
.\.venv-report\Scripts\python.exe -m pip install 'setuptools>=64' wheel pytest pytest-asyncio ruff 'pydantic>=2.9,<3'
.\.venv-report\Scripts\python.exe -m pip install --no-deps --no-build-isolation -e .
.\.venv-report\Scripts\python.exe scripts/check_evaluation.py
```

Use a fresh directory name when repeating the setup if `.venv-report` already
exists. Package installation requires an available index or cache.
Installed versions: setuptools 65.5.0, wheel 0.48.0, pytest 9.2.0,
pytest-asyncio 1.4.1.post1, Ruff 0.17.4, and Pydantic 2.14.3.
No repository dependency definition or credential file was changed.

The first editable-install attempt failed because the restricted Windows
temporary path contained braces interpreted by setuptools. A retry using the
normal Windows environment succeeded. This environment issue is retained as
a setup failure, not a passing acceptance result.

The final component command returned exit 0 with 97 selected/passed, no failures,
skips, deselections, or errors, and 22.68 seconds of pytest execution. Exact
arguments, source hashes, phase timings and raw output are preserved in:

`.macp/d-evidence/d-components-b31e428241f94d7fb038b8738762f20d/`.

See [Week 2 evidence](week-02.md) for the eight simulated scenarios, real correct/
incorrect fixture execution, failure retention, and export integrity checks.
The earlier 533-test offline result predates later additions and does not
establish the final candidate's full-suite result.

## Report command and evidence handoff

Production integration supplies a host-generated `PilotReport` JSON file:

```powershell
python -m macp.evaluation.pilot .macp/pilot.json
```

The command validates before printing Markdown and exits nonzero for invalid or
unreadable input. Save that Markdown next to the original report and verified
run bundles. Each run bundle comes from `export_run()` and is checked with
`load_run_export()`; its completion marker is written only after both payloads.
The caller supplies an authorized host output root. Checksums protect against
corruption, not malicious replacement of the whole evidence store.

Reports retain every planned trial, failed run, intervention, observation,
provider/model, budget, and outcome. Human-facing output is Markdown; JSON is
internal structured evidence. No credentials or private transcripts belong in
the archive or commit.

## Release checklist

| Requirement | Authoritative evidence needed | Current status |
| --- | --- | --- |
| Same frozen configuration in both modes | Actual run records linked to provider, fixture, tool, evaluator, sandbox, and shared root budget snapshots | Reporter component pass; actual pilot not run |
| Descendants, failures, retries included | Actual run records and root ledger reconciliation | Summary and overrun component tests pass; runtime accounting not run |
| A restart/cancel/duplicate delivery | Before/after durable IDs, generations, claims, receipts and fault traces | Not supplied; not run |
| B bounded corrections and fake/live labels | Persisted correction attempts and request records | No Week 3 evidence supplied; not run |
| C isolation, quotas, timeout and cleanup | Executed Docker counts, policy/image identity and termination logs | No implementation/results supplied; not run |
| Clean-environment fake-provider CLI demo | Implemented end-to-end command plus captured fixture repair/handoff | Not run; component environment reproduction is separate |
| Full offline suite | Candidate output for `python -m pytest -q tests/macp` | Pass: 575 tests; token-component follow-up below |
| Real Docker suite | `python -m pytest -q -m sandbox tests/macp/integration` with actual executed cases | Not run; no sandbox tests in this D checkout |
| Remote CI | Successful checks tied to the final submitted commit | Not run; independent changes are uncommitted |
| Final release acceptance | All required evidence above | Incomplete |

Remote branch heads were rechecked on November 12, 2026 and still match the
Week 2 inspection. A runtime, C broker/sandbox, and the corresponding B integration
remain necessary. D's component output cannot satisfy those gates or justify
a completion claim for the complete second/third week.

## Earlier local candidate verification (November 12, 2026)

All commands below used `.venv-report/Scripts/python.exe` in this checkout.
The full suite ran with the normal Windows temporary directory, because the
restricted execution environment previously caused unrelated packaging errors.

| Command | Exit | Observed result |
| --- | --- | --- |
| `python scripts/check_evaluation.py` | 0 | 97 selected/passed; 0 failures, skips, deselections, or errors; 22.68 seconds |
| `python -m pytest -q tests/macp` | 0 | 569 passed; 0 failures/skips reported; 137.68 seconds |
| `python -m pytest -q tests/macp/integration` | 0 | 14 passed; 0 failures/skips; 4.15 seconds; D components only |
| `python -m ruff check src/macp tests/macp scripts` | 0 | All checks passed |
| `python scripts/check_project_artifacts.py` | 0 | 538 baseline records and 499 English text files verified |
| `git diff --check` | 0 | No tracked whitespace errors |
| `python -m pytest --collect-only -q -m sandbox tests/macp/integration` | 5 | Zero selected, 14 deselected; no sandbox gate executed |

Full-suite stdout and the exact command, timestamps, and exit code are retained
under `.macp/d-evidence/full-offline-5bb08923d710434ab598e018d55aedf0/`.
The component archive above retains individual test-phase counts and 12 complete
scenario run bundles. A separate reload check verified every bundle and found
zero differences between recorded source hashes and the final code. Correct
fixture candidates returned 0; incorrect candidates returned 1 and were rejected.

The new Python files were formatted. An initial lint check caught one import
ordering issue; that issue was corrected before the passing checks. The earlier
533-test result was superseded by this 569-test result. A subsequent budget
component correction changed the code and added six cases; its final verification
is recorded in the follow-up below rather than attributed to this earlier run.

These results complete the independently executable D component checks. They
do not replace the actual two-mode pilot, engine transitions/recovery, bounded
model correction integration, real Docker checks, or a clean-checkout end-to-end
demo. Those required results remain explicitly not run.

## Latest candidate: token-component correction

The budget audit found and fixed a missed overrun when only input/output token
components were observed. Known components now contribute to the overrun lower
bound if no reported total exists. No unknown total is invented, no estimate
is counted as actual usage, and a reported total is not counted again with
its components. Root and failed-child observations are both included.

The targeted regression demonstrated 3 failures before the fix and 8 passing
budget cases afterward. Raw outputs are retained at
`.macp/d-evidence/token-components-dd868cff8b7e4f9c81f34b9b417cfd47/`.
This includes boundary checks proving that usage exactly at the limit remains
valid and that estimates do not create false observed-budget violations.

| Final command | Exit | Observed result |
| --- | --- | --- |
| `python scripts/check_evaluation.py` | 0 | 103 selected/passed; zero failed, skipped, deselected, or errors; 16.71 seconds |
| `python -m pytest -q tests/macp` | 0 | 575 passed; zero failures/skips reported; 135.79 seconds |
| `python -m ruff check src/macp tests/macp scripts` | 0 | All checks passed |
| `git diff --check` | 0 | No tracked whitespace errors |

The complete component archive, including source hashes and 12 validated run
bundles, is `.macp/d-evidence/d-components-ac28a6ddf2e94d488a124e18c5603126/`.
The full-suite command, timestamps, exit code, and raw output are at
`.macp/d-evidence/full-offline-60e41011ab984b27ba5f7944a8998d46/`.
These results supersede the earlier 97/569-test records. The same isolated
environment was used; no test code changed after this final full-suite run.

The remote CI and team-dependent gates remain not run. Local test success does
not authorize a claim that the complete Week 2 or Week 3 release gate passed.

## Approved v1.3 release scope (November 17, 2026)

The user approved the v1.3 card and Raft amendment at B commit
`1b458e4b1a9b03c98d9a8162f63e2919caf5d7b2`. The existing `pilot.py` remains a
backward-compatible generic single/parent-child reporter and now also supports
the explicit fixed-pipeline extension documented below. Its historical generic
results are not a fixed Coder-Reviewer experiment and must not be relabeled.

The mandatory comparison now requires single-agent versus fixed Coder-Reviewer
execution, fixed/empty teammate-note snapshots, the same fixture/model/tools/
sandbox/trusted checks, and one root budget including coordinator, review,
rework, retry and failed-call overhead. The specialized pipeline record is now
implemented; actual paired executions remain to be completed. Fake runs can establish
mechanics, not model performance or the benefit of dynamic collaboration,
memory or the workbench.

The new workspace trace retains work-item/thread/input/claim attribution and
partial B request observations; it does not yet provide complete root usage.
Its 137-case D gate and eight B interface cases are recorded in the Week 2 and
team-interface documents. No Reviewer or rework implementation is present in
the inspected B head, and no A workspace host or C container executor supplies
the remaining execution evidence.

| Additional v1.3 deliverable | Current status |
| --- | --- |
| Fixed Coder-Reviewer pilot records, frozen notes and complete overhead | Reporter component pass; actual pilot pending |
| Thread/roster/tasks/stage/artifacts/checks workbench | Pending A API and backend RFT-05 acceptance |
| Correction, cancellation and candidate-bound human delivery review | Pending actual A/B/C execution/control interfaces |
| Reconnect backfill and UI/CLI equivalence | Not run; no persisted host API available |
| Untrusted display text cannot execute or approve | Must be tested in the actual view and typed host actions |
| RFT-06 through RFT-12 | Partial component coverage only; no complete gate passed |
| Clean `python -m macp.workspace demo --provider fake` flow | Entry point/runtime not implemented in inspected source |
| Visible browser-to-host evidence and explicit sandbox suite | Not run |

All owner histories remain intact. Work stays local; no remote CI result or
release approval is claimed for these uncommitted changes.

## Fixed-pipeline reporter implementation (November 17, 2026)

`src/macp/evaluation/pipeline.py` adds `FixedPipelineConfig`, `WorkItemTrace`,
`PipelineStage`, `AttributedOperation` and `PipelineEvidence`. `pilot.py` accepts
this explicit extension and compares `single` with `coder_reviewer`. The complete
host contract and rendering command are documented in
[pipeline report contract](pipeline-report-contract.md).

The new configuration freezes note/profile/required-check hashes and the original
root wall deadline alongside the existing model/tool/fixture/evaluator/sandbox
and request/token limits. Empty-note hashes are canonical. Legacy configuration
fingerprints and the original single/parent-child mode remain unchanged.

Every recorded task has one stage; retries remain distinct attempts. Fixed stages
share one root and follow coordinator, coder, reviewer, then at most one coder/
reviewer rework pair. A failed execution may end at a prefix, including the root
before children exist; it still contributes to the failed execution denominator.
Each trial has its own workspace work item and root budget. Duplicate requests,
tool operations, task generations and mismatched attribution cannot inflate counts.

Accepted results require the current input revision in the final coding/review/
root stages, exact candidate-bound coding/root checks, complete recorded tool
coverage, immutable raw evidence references, and observed agent-stage model
requests. Reviewer output cannot replace a coding candidate. Earlier input
receipts remain visible after rework. All coordinator/review/rework/failed-request
usage contributes to the same original request/token limit. Stage work time is
reported separately from root wall time; incomplete measurements remain unknown.

The tests use explicitly simulated host evidence. They cover valid single/fixed/
rework reports; empty/unexecuted comparisons; interrupted root-only execution;
missing or mismatched stages, candidates, checks, usage and raw references; stale
input; frozen notes; request/token/wall overruns; failed retries and their charges;
legacy fingerprints; and CLI validation/rendering. No simulated pass establishes
an executed agent pilot or real sandbox acceptance.

The first restricted-process run returned 48 passes and 10 failures in existing
export tests because Windows generated a temporary path exceeding its path-length
limit (`WinError 206`). Normal Windows execution resolved that environment issue.
An intermediate component gate passed 161 cases in 16.59 seconds and a full D
suite passed 633 in 144.34 seconds. Those runs preceded the final five input/raw-
evidence regression cases and are retained as intermediate evidence:
`.macp/d-evidence/d-components-4d8744087e5f4f27ba78608cf492cdf0/` and
`.macp/d-evidence/pipeline-full-ba3c7456edba42be8e4ea090813272c7/`.

The final component recorder passed **166 tests in 18.00 seconds**, with zero
failures, skips, deselections or errors and unchanged source hashes. Archive:
`.macp/d-evidence/d-components-1e0f15b2d25d441f909fe0f16192d97c/`.
The component recorder and existing CI evidence step include the 29 fixed-pipeline
report tests. These are report validation tests, not live pilot trials.

The final full D command `python -m pytest -q tests/macp` passed **638 tests in
136.05 seconds**, with zero failures or skips. Its exact command, timestamps,
exit code, JUnit and raw stdout are retained at
`.macp/d-evidence/pipeline-final-aadaac8dea4e4261b6f0ffd30afc7557/`.
Ruff, the project artifact checker (538 baseline records, 509 English text files)
and `git diff --check` passed. The executable source remained unchanged during
final verification. The older combined B/C/D 972-pass result remains tied to its
earlier snapshot and is not relabeled as testing the new pipeline reporter.

A fresh fetch after implementation confirmed A `3009ff3`, B `1b458e4`, C
`023ed14` and develop `9832a71` remain unchanged. A still has no workspace/runtime
modules; C's sandbox directory contains only initialization and path policy; B
still has no Reviewer/rework implementation. Actual paired trials, runtime fault
injection, mandatory Docker controls, authenticated workspace UI/CLI equivalence
and browser evidence therefore remain unrun. No remote operation was published.
