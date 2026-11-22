# Week 2 Member D Acceptance

**RFT-05 passed.** A returned the browser result for the original retained run at
08:53 UTC on November 22. D matched all 22 fields and reviewed both members'
masked views. [Original-run acceptance and field values](week-02-d-verification.md#owner-host-browser-receipt)

## D verification with C's declared inputs

All five previously failing D Docker diagnostics passed on the local D merge
`bbf0480` with C `fb91130`, A's Python export bridge and D's updated fixture
caller. The four controls passed each candidate module and its public test in
`input_paths`, with independent read grants for every file. The entry script
called `pytest.main(sys.argv[1:])` inside the pinned Linux image.

| Fixture | Correct solution | Incorrect solution |
| --- | --- | --- |
| `inclusive-sum` | Exit 0, both public tests passed | Exit 1, the final-number test failed and the empty-input test passed |
| `display-name` | Exit 0, the title-case test passed | Exit 1, the title-case test failed |

For the fifth diagnostic, `report.txt` had SHA-256
`cc03c2637da3f6e730aba2d8f931e410d87892a0423e359f724751e7c4ec9ade`.
D matched the stored operation, job and attempt to the export receipt.
Both the host registration and D's observation returned
`artifact_b2f80cb8e8cc466c963e26223b4b2d63` on that run.

The focused Docker suite passed 8/8 on
`sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.
It included C's control showing exit 4 without declared inputs and a passing
public test with the input declared. The 28 offline cases included a denied
read grant: the broker returned `UNAUTHORIZED` and the executor received zero
requests. [Docker JUnit](../../.macp/d-inputs-mwrydyg1/docker.xml) and
[offline JUnit](../../.macp/d-inputs-mwrydyg1/offline.xml).

## Earlier published D run on November 22

On `8bd5649`, the GitHub-hosted Linux Docker job recorded **15 passed,
5 failed and 1 skipped**. The real `inclusive-sum` workspace test passed
through A's fixture host. That test reads the independent Coder and root
observations and confirms that human delivery acceptance is false. Both base
jobs passed on Ubuntu and Windows. The workflow concluded with the five Docker
failures listed below. [Docker
job and artifact](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/actions/runs/45004533358/job/137153057637)

| D diagnostic | Observed result |
| --- | --- |
| Four controls using the generic `python.run` broker | Inner pytest exited 4 for every candidate. The tool stages its script; granting read access to the other fixture files does not send them to the job. No public test ran. |
| Generic text export into the v1 evaluator | The job wrote the expected bytes. The content-derived identifier failed the v1 artifact ID validator. The evaluator has no trusted publication receipt for this export. |
| Independent executor check | Supplying the manifest-verified candidate and its public test directly to C's Docker executor produced exit 0 for both correct solutions and 1 for both incorrect solutions. Named public-test results and successful cleanup were observed in all four cases. This diagnostic checked the fixtures and the executor only. |
| Isolated C PR #20 comparison | On C `964fc54`, the same five generic broker tests failed in 8.46 s. Fetching that tip alone does not resolve these observations. |

The Docker run also included one collection-level skip from D's opt-in HTTP
cancellation module. Moving its opt-in condition to a test marker yielded
one genuine Docker pass and one HTTP deselection in the focused rerun.
Explicit HTTP selection still reproduced the in-flight cancellation failure.
The five broker diagnostics and their assertions remain in the suite.

The remote image was `sha256:f8e788ab4241d104e75cff0448d36af6e8f67f690b976d88ed0cc337fd2ead7e`.
The independent local runs used image
`sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.
The local [pytest evidence on C](../../.macp/ci-45004533358/pr20-controls.xml)
and [direct executor readback](../../.macp/ci-45004533358/direct-controls.txt)
record the separate invocations. The generic path needs an agreed multi-file
input and a trusted export-to-v1 mapping before it can certify both pilot
fixtures. The fixed A host already supplies these bindings for its own repair.

## Post-merge handoff on develop `bcdec7b`

This earlier handoff preceded A's original-run browser return.
The [Week 2 D verification](week-02-d-verification.md) maps the role card
to actual test results, trace measurements, fixture hashes and published CI.
The [workbench handoff](workspace-view-handoff.md) gives the commands for
A's retained run and the field-by-field browser comparison.

Local handoff commit: `56ec25a0f67cacf7495f080eecefbdc872b9e0c6` on
`handoff/d-week2-rft05`. At this commit, five view checks passed in
33.21 seconds. On D's retained run the browser matched 22 field and access
comparisons, including both shared verdicts and denial of private details.
D reopened the existing run using read-only browser requests. The [field
comparison](../../.macp/w23-release-mwrjs2v2/final/fields.md),
[masked owner screenshot](../../.macp/w23-release-mwrjs2v2/final/owner-view.png),
[masked member screenshot](../../.macp/w23-release-mwrjs2v2/final/member-view.png)
and [failure trace](../../.macp/w23-release-mwrjs2v2/final/failure-trace.md)
are local evidence. For A's original run the [field checklist](../../.macp/w23-release-mwrjs2v2/original-run-56ec25a/fields.md)
records the earlier unverified values from D's machine before A returned the receipt.

The D thread and task page is implemented. Chrome and the CLI agreed on the
same locally retained, Docker-verified repair, its patch and both independent
checks. A subsequently verified its original retained run on its own host. The [view handoff](workspace-view-handoff.md) contains the entry point,
observed results and replay commands.

The three-file D handoff patch also applied cleanly to an isolated copy of
PR #19 at `a9d5f1f`. All four view checks passed there in 55.79 seconds
using D's retained fixture. The patch and results are in
`.macp/w23-host-mwriwqfo/D-workspace-view.patch` and
`.macp/w23-host-mwriwqfo/pr19-browser.txt`. D's default offline suite
reported 660 passed, three opt-in browser checks skipped and five cases
deselected by the offline marker filter.

### November 22 historical candidate, C PR 18

The team merged C PR 18 (`7c7d383`) into develop at `4467509`. Both commits
have Git tree `272a4e29186e44507ff7830089977015e0384c6b`. The measurements
below used the PR source with D's local acceptance tests and the pinned Docker
image before that merge. The subsequent check verified tree identity and the
continued absence of the workspace entry point. A, B and published D remain
at `3009ff3`, `1b458e4` and `9d98570`, respectively.

| Observed on C at `7c7d383` | Result |
| --- | --- |
| Six selected Docker lifecycle checks | All passed, including stream capture, ordinary export, timeout and cleanup. The implementation now takes the workload exit status from the foreground Docker exec process. |
| Both repair fixtures, correct and incorrect solutions | All four outer checks failed. Inner pytest exited 4 and ran zero tests. The public test file was absent from the container in each case. |
| Single-file job exporting `report.txt` | Broker exit 0 and exact file bytes verified. D could not construct A's `OperationObservation` with the returned artifact ID. |
| Offline team interfaces, fixture flow and pipeline reporter | 50 passed in 8.49 seconds. The focused Docker selection separately recorded 6 passes and 5 failures in 15.20 seconds. |

The current `python.run` interface stages only the named entry script. Its public
schema has no argument for staging the candidate module and public tests, even
when the grant lists those paths. The four inner results therefore supply no
verdict on either solution. The artifact case returned
`artifact_c11d283aa9eb69962dd1deeb54508e39`, which fails A's UUID4 identifier
validation. The durable registration and mapping of the exported bytes is still
open. A/C need to expose authorized multi-file inputs and a registered artifact
reference before D can repeat this handoff. The prescribed workspace demo
also still exits 1 because A's package entry point is missing.

Raw evidence is local under `.macp/c18-mwrde1j2/`. `docker-final.xml`
contains per-operation broker output, input hashes and the export-contract
failure. `offline-interfaces.xml`, `workspace-demo.txt`, `sources.txt` and
`publication-test-source.txt` identify the other results and exact tested sources.
The image ID was `sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.
After the run, Docker listed no containers with the project sandbox label.

To repeat the five D checks, set `MACP_SANDBOX_IMAGE` to that image ID in a
checkout containing PR 18 and the recorded D test module, then run
`python -m pytest -q -m sandbox tests/macp/integration/test_docker_repair_fixtures.py`.

The CI recorder now requires an observed
`test_published_report_reference_reaches_evaluator` case in its fixture test
module. Applied to the earlier 16-pass Docker report, it identifies that case
as missing. Applied to the PR 18 selection, it retains all five observed
failures. The recorder regression suite passed 12 tests. The failing regression
before the change, the passing suite, and both archived report assessments
are under `.macp/publication-gate-mwrdo6zv/` as `before.xml`, `after.xml`
and `recorded-suites.txt`. In the D worktree, `python -m pytest -q tests/macp`
passed 659 offline tests in 142.93 seconds and deselected the five Docker
cases. The same directory retains `d-offline.xml`.

### Earlier November 22 integration against develop

The inspected remote heads were A `3009ff3`, B `1b458e4`, C `49b068a`,
D `9d98570` and develop `f546dbf`. The team has integrated C into develop.
In an isolated combination of that develop commit and D, all 12 implemented
Docker cases passed. The offline suite recorded 1,201 passes and 11 platform
skips. It deselected the 12 Docker cases that ran separately.

A fresh run on this pinned combination executed
`python -m pytest -q tests/macp/integration tests/team_integration` in Python
3.11.7. It passed 64 cases in 15.36 seconds with 12 Docker cases deselected.
The JUnit record is `.macp/week23-root-totals-mwradadj/team-offline.xml`.
The two suites cover the available B/C adapters and D evidence flow.

| Week 2 gate | Observed result | Remaining evidence |
| --- | --- | --- |
| RFT-01 | Component baseline and original offline checks pass | Real one-child runtime regression |
| RFT-02 | B demonstrates fresh Coder assignments | Persistent workspace identity and restart through A |
| RFT-03 | D retains B's thread and input revisions | Two authenticated humans, ordinary chat before a Run, membership and sender checks through A |
| RFT-04 | No authenticated claim/intake entry point in the inspected host | Concurrent claims, duplicate submit and preservation of the original budget |
| RFT-05 | Both fixed fixtures now run through C's broker in Docker and D reads their observations | A's root dispatch, trustworthy completion status, contract-compatible artifact IDs and the resulting scored handoff |

The required workspace demo exited 1 because the combined source has no
`macp.workspace.__main__`. D's thread/task view follows the real RFT-05
execution. The [gate audit](week-02-03-gate-audit.md) identifies the combined
source and evidence.

### Fixed repair controls through the Docker broker

On November 22, D dispatched the checked-in correct and incorrect solutions for
both Week 1 fixtures through C's registered `python.run` tool. The public test
files came from the validated fixture manifest. D read each operation through
`tool_result_to_observation`. These were test-only operations on known source.
They produced no agent Run, work item or delivered artifact.

| Fixture | Solution | Inner public tests | Exit code | Broker duration |
| --- | --- | --- | ---: | ---: |
| inclusive-sum | Correct | 2 passed | 0 | 3005 ms |
| inclusive-sum | Incorrect | 1 failed, 1 passed | 1 | 2506 ms |
| display-name | Correct | 1 passed | 0 | 2446 ms |
| display-name | Incorrect | 1 failed | 1 | 2524 ms |

All 16 selected Docker cases passed their expectations in the recorder. The
recorder found no skips, missing required controls, new remaining containers or
source drift. The local image ID was
`sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.
The combined code pins are in `.macp/w23-mwray1jd/sources.txt`. Raw observations
are in `.macp/w23-mwray1jd/docker/sandbox-8c62c1996fee431a98f5507c2baa5de4/junit.xml`.
Each fixture case includes the operation ID, file digests, tool output and exit
status. The adjacent `result.json` contains the image, timings and cleanup result.

On a checkout containing C's executor and these D tests, the recorder accepts
the reviewed image by its immutable local ID.

```text
python scripts/check_sandbox.py --image sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449
```

Historical check (November 21): C now provides Docker execution code, but its actual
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
