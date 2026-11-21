# Week 2 Member D Acceptance

Status: D's independent components pass; the Week 2 end-to-end gate remains
**not run**. Component tests do not establish runtime or sandbox acceptance.

Latest check (November 21): C now provides Docker execution code, but its actual
suite failed seven of eight cases. The exact C+D snapshot passed 166 component
checks. D then added a separate Docker evidence recorder and local CI job;
the expanded D component suite passed 175 cases. See the
[continuation record](continuation-check-2026-11-21.md) for source pins and evidence.
The full Week 2 runtime/view gate is still not run. No remote CI is claimed.

Historical source update (November 17): the user approved the v1.3 team card from
B at `1b458e4`. D now preserves workspace attribution from B's actual worker
turns. Its 137-case component gate and 14 B/C-to-D interface scenarios pass.
See [team interface evidence](team-interface-check.md) for exact source pins and
raw results. Older branch inspections and test records below remain historical.

## Scope and inspected sources

Authority: the Week 2 Member D card in
[team_execution_and_acceptance.md](../team_execution_and_acceptance.md).
The local card predates the approved v1.3 revision; the November 17 amendment
below records that expanded scope without rewriting another owner's document.
Local baseline: D at `af5e3ef`, plus the uncommitted files described here.
The evidence recorder hashes the exact tested Python sources, fixture manifest,
and pytest configuration before and after execution.

On November 12, 2026, `git ls-remote --heads origin` confirmed:
A at `3009ff3`, B at `ec8d98a`, D at `af5e3ef`, and develop at `fb4f63d`;
no C branch was advertised. Tree inspection found shared contracts, SQLite
storage, and B's single-turn fake demo, but no runtime scheduler or tool/sandbox
implementation. The demo explicitly reports zero tool dispatches and
`task_acceptance=not_evaluated`. No other branch was merged or modified.

## Delivered components

- `src/macp/telemetry/summary.py`: immutable attempt/run records bound to shared
  task, attempt, agent, generation, handoff, and usage contracts. Every task must
  have consistent, recorded, acyclic ancestry with exactly one root. Failed
  descendants and retries remain in the record.
- `export_run()`: a fresh run directory containing `summary.json`, `handoff.md`,
  and a final `complete.json` marker with file hashes. Existing exports are never
  overwritten. `load_run_export()` validates file hashes, identities, metrics,
  rendered handoff content, and schema. Interrupted or malformed bundles fail.
  Hashes detect corruption; only a trusted host can establish provenance.
- `tests/macp/integration/test_evaluation_evidence_flow.py`: eight simulated
  observation scenarios exercising scoring, export/reload, and pilot reporting,
  plus failed-child root-budget checks.
- `tests/macp/integration/test_fixed_fixture_evidence.py`: both fixed fixtures
  execute their correct and incorrect checked-in candidates using real pytest
  subprocesses. Captured results flow through a saved check record, scorer,
  summary export/reload, and report. These trusted local fixtures are not model
  execution, broker execution, or Docker isolation.
- `scripts/check_evaluation.py`: an executable component gate retaining source
  hashes, timestamps, per-test phase outcomes, exact arguments, raw output, and
  per-scenario exports. Zero tests, skipped modules/cases, deselected cases,
  collection/setup/teardown errors, source drift, or test failures prevent a pass.
- `.github/workflows/ci.yml`: records component evidence even after another
  check fails unless the job is cancelled, then uploads only the dedicated
  evidence directory. The artifact is retained for 14 days. Remote execution
  of these uncommitted changes has not occurred.

## Metrics and authority

`accepted_attempt_rate` is accepted attempts divided by all recorded attempts,
including failed children; it is not task completion rate. Run elapsed time is
host-measured wall time, not a sum of overlapping child times. Handoffs retain
tool operation IDs, exit status, timeout, duration, artifacts, and worker exit
reason separately from schema validity and acceptance.

Every physical request attempt is counted once by request ID and attempt index.
Usage must match its run/task/attempt/agent/generation. Duplicate usage IDs are
rejected. Partial coverage, missing tokens, or missing costs remain null.
Costs combine only when all actual values are known in one currency. Estimates
never fill actual values; an empty request list does not claim zero cost.
Live and fake provenance cannot be mixed into one evidence category.

The host supplies acceptance and complete-request-coverage assertions. Record
validation alone cannot authenticate those assertions, recover omitted requests,
or change a durable task to succeeded. Production integration must call the
trusted scorer with A's current authority verifier and durable broker resolver.

## Observed component evidence

The 97-case record below is historical. The token-component follow-up at the
end of this document supersedes it with 103 passing cases and a new archive.

Environment: Windows, Python 3.11.7, SQLite 3.41.2, Pydantic 2.14.3, pytest 9.2.0,
pytest-asyncio 1.4.1.post1, Ruff 0.17.4, setuptools 65.5.0, and wheel 0.48.0.
A newly created `.venv-report` used the README's minimal test dependencies and
an editable install of this checkout.

Command:

```powershell
.\.venv-report\Scripts\python.exe scripts/check_evaluation.py
```

Result: exit 0; 97 selected, 97 passed, 0 failed, 0 skipped, 0 deselected,
0 errors; pytest reported 22.68 seconds. Sources were unchanged during the run.

Archive:
`.macp/d-evidence/d-components-b31e428241f94d7fb038b8738762f20d/`.
It contains `result.json`, `report.md`, `stdout.txt`, `stderr.txt`, and
`scenarios/`. Every scenario retains the exported run ID, task/attempt/agent
IDs, operation references where available, fixture hash, handoff, and report.

| Scenario | Observed D outcome | Evidence boundary |
| --- | --- | --- |
| Successful observation | Accepted | Simulated host observation |
| Model failure | Inconclusive | Simulated missing checks |
| Tool failure | Rejected | Simulated nonzero check |
| Denied access | Rejected | Simulated host verifier denial |
| Missing credentials | Inconclusive | Simulated unavailable checks; no credentials accessed |
| Unsupported usage | Accepted checks; tokens/cost null | Simulated observation; no provider request |
| Useful output after budget denial | Rejected | Simulated host verifier denial |
| Claimed pass without valid check reference | Inconclusive | Simulated missing durable observation |
| Failed child exceeds shared request/token budget | Cannot count as accepted | Recorded parent/child usage component test |
| Correct inclusive-sum and display-name candidates | Accepted; actual test exit 0 | Local checked-in fixture execution |
| Incorrect inclusive-sum and display-name candidates | Rejected; actual test exit 1 | Local checked-in fixture execution |

Actual fixture outputs are under `scenarios/actual-<fixture>-<solution>/`,
including `execution.json`, separate stdout/stderr, `check.json`, the tested
candidate, a run bundle, and the component report. Configuration placeholders in
component probes are not presented as a frozen production pilot.

The first new fixture-pipeline run failed four cases because subprocess output
decoding used an incompatible Windows encoding. The child now starts in UTF-8
mode; duration is converted to integer milliseconds for the shared contract.
The four-case rerun passed in 3.75 seconds, followed by the 97-case gate above.
Earlier 74/87-case component records remain historical and are superseded.

The required directory command, executed with the same interpreter,
`python -m pytest -q tests/macp/integration`, returned exit 0 with 14 passed,
0 failed/skipped, in 4.15 seconds. This directory currently contains only D's
component integration tests. It does not contain the unavailable team runtime
tests. Reload verification checked all 12 exported run bundles, found no source
hash mismatches, and confirmed actual fixture exit codes 0, 0, 1, and 1.

## Week 2 completion checklist

| Requirement | Status | Remaining evidence |
| --- | --- | --- |
| Failure-preserving summaries and Markdown export | Component pass | Connect actual engine records |
| Actual fixed fixture test to scorer to export | Component pass | Replace local harness with authorized broker execution |
| Eight failure/success scenarios | Component pass only | Run through the actual model/runtime/broker boundaries |
| Complete fixture -> decision -> broker -> artifact -> acceptance trace | Not run | A/B/C runnable integration |
| Only trusted acceptance changes task state | Not run | A's task-state transition and current authority checks |
| Real sandbox results | Not run | C's implementation and explicitly selected executed test results |
| Remote CI for this revision | Not run | Commit/push and inspect matching revision |

A must supply the task/attempt engine, artifact publication, current-generation
host verification, and durable tool-result lookup. B must connect admitted
decisions and request observations to that engine. C must supply the authorized
broker and isolated execution. These are external dependencies for the full
gate, not missing substitutes to implement inside D's evaluator.

## Token-component budget follow-up (November 12, 2026)

Review found that a provider can report input/output token components while its
total remains unavailable. The pilot's overrun check previously ignored those
known components. It now uses the reported total when present, or the sum of
known input/output components as a lower bound when the total is absent. This
lower bound is used only to reject proven overruns; unknown metrics remain null.
Reported totals are not double-counted with their components, and estimates
never become actual usage. All root and failed-child request records contribute.

The regression first reproduced three failures (input-only, output-only, and
known components without a total). After correction, all eight selected budget
cases passed, including exact-budget limits and estimates exceeding actual use.
Raw before/after output is preserved at:
`.macp/d-evidence/token-components-dd868cff8b7e4f9c81f34b9b417cfd47/`.

The complete `python scripts/check_evaluation.py` rerun returned exit 0:
103 selected, 103 passed, 0 failed/skipped/deselected/errors, in 16.71 seconds.
Archive: `.macp/d-evidence/d-components-ac28a6ddf2e94d488a124e18c5603126/`.
All 12 run bundles reloaded successfully and every recorded source hash matched
the updated code. These results supersede the earlier component evidence;
the missing team runtime, actual pilot, sandbox, and remote CI remain not run.

## Approved v1.3 scope and workspace tracing (November 17, 2026)

The user explicitly selected B's v1.3 card and the Raft Week 2/3 amendment at
`1b458e4b1a9b03c98d9a8162f63e2919caf5d7b2`. This adds D's small workspace view
and fixed Coder-Reviewer pilot to the original scoring/telemetry responsibilities.
It does not relax the backend-first gate: the view follows real RFT-05 execution.

`src/macp/telemetry/workspace.py` adapts B's actual `WorkerTurn` using
`capture_worker_turn()`. It retains workspace, work item, thread, teammate,
claim/input revisions, original-message hashes, context hash/version, observation
IDs, and v1 run/task/parent-task/attempt/session/agent/grant/request/reservation
identities. Model status and host outcome remain separate: a validated model
response can still be rejected as stale. Timeout retains the observed request
and cancellation status. Duplicate requests and conflicting attempt bindings fail.

The current B request contract supplies fake-provider records with unavailable
tokens/cost and no wall timestamps. D retains those facts without manufacturing
timestamps, physical-attempt identities or A `Usage` rows. Aggregated observed
request-attempt counts remain counts. The trace declares partial worker coverage
and `task_acceptance=not_evaluated`; it does not invent a missing root attempt or
remove the real child-parent relation to force a complete `RunSummary`.

Twenty-two focused trace cases passed in 0.50 seconds. The complete D recorder
passed 137 cases in 14.88 seconds, with no failures, skips, deselections or errors.
Its source-hashed archive is
`.macp/d-evidence/d-components-9327a44a54b84e81a5ff5b8ba295fbc2/`.
The recorder now includes these trace tests in the existing CI component step.
The subsequent fixed-pipeline reporting addition brings the current D gate to
166 passing cases and the full D suite to 638 passing cases. Exact final evidence
is recorded in the [Week 3 follow-up](week-03.md); the 137-case record remains
attributable to the earlier source.

Eight actual B worker-to-D trace scenarios and six C broker-to-D scenarios passed
in the isolated combined source. Their raw data and source identity are recorded
in [team interface verification](team-interface-check.md). B's fake tools remain
scripted; the C tests execute only checked-in fixture code locally. Neither is
Docker or authenticated workspace-runtime acceptance.

| v1.3 Week 2 requirement | Current evidence | Remaining work |
| --- | --- | --- |
| Workspace/revision-aware traces and unknown usage | Component and B interface pass | Connect A's durable host event/usage records |
| Two humans, chat without Run, forged sender and membership denial | B context-denial component only | A authenticated workspace API and RFT-03 scenarios |
| Duplicate submit/claim and one root budget | No actual workspace host | A RFT-04 integration |
| Real root/Coder/broker/Docker/evaluator execution | Separate B and C compatibility cases | A runtime and C isolated executor; full RFT-05 |
| Small thread/task view and event cursor | Not implemented | A API DTOs and passed RFT-05 backend gate |
| Visible workbench and events-to-view evidence | Not run | Actual authenticated UI/host flow after backend gate |

B's reviewed adapter also drops tool stdout/stderr from the next-turn context.
Two isolated regression probes reproduce that information-flow gap. The review
record is `.macp/review-b-4a4d11a768764550b488cbcfb771d287/review.md`.
Its fix remains with B; D's partial trace does not conceal or repair that issue.
