# Week 3 Member D Report and Release Checklist

The [November 23 follow-up](week-03-d-workbench.md#november-23-follow-up-on-bs-note-adapter)
verifies nine clarifications across two batches, interrupted request accounting,
and B's note readback against the Docker host. The two-agent fixture ran with
equal limits. RFT-08 still needs authenticated host note wiring. RFT-12 has
zero matched pairs pending the single-agent host and second fixture.

The [November 23 workbench verification on A PR 24](week-03-d-workbench.md)
records the real Docker review and rework paths, Chrome decisions against the
authenticated status API and the outstanding single-agent comparison. The
sections below preserve earlier checkpoints with their original baselines.

The browser and CLI comparisons now cover a retained successful repair,
deadline failure, cancellation and event backfill after reconnect. See the
[browser evidence and replay instructions](workspace-view-handoff.md).
The v1.3 single-agent versus fixed Coder-Reviewer pilot still has zero paired
trials. The next comparison requires a single-agent host and both pilot
fixtures under matching limits.

The post-merge regression used A's merged source and the current B/C/D
integration snapshot. It passed 2,067 default tests with 16 skips and 43
deselections. The typed failure, cancellation and event-backfill browser
checks ran separately. The [Week 2 D record](week-02-d-verification.md)
identifies the host, fixture, measurements and the completed original-run browser comparison.

## Clean checkout and browser reproduction

D commit `010721e592d344fa423c1208bd6fb867d0fd40d5` was cloned into an
empty directory and installed into a new Python 3.11.7 environment using the
README setup and Playwright 1.65.2. Git reported a clean checkout before
installation. With `PYTHONPATH` cleared, the installed package resolved to
that clone. All 62 Git blobs in B's frozen v1 list match their baseline commit.
On disk 61 of 62 also match the manifest's raw hashes; the policy file has
the previously recorded line-ending difference.

| Check | Measured result |
| --- | --- |
| `python -m macp.workspace demo --provider fake` | Exit 0. Run `run_59888862be89412b88e572b8d07d12c5` reached `waiting_for_human` after one request and zero tools. |
| Fresh `inclusive-sum` with real Docker | Work item `workitem_cb5717ae28a24ae2b2def4dde1e3066b`, run `run_2e64170478374d57ab7859c6ed0ad987`. Six scripted model requests, four tool requests, 22 events. Submission to root validation took 6.744940 s. Coder and root checks exited 0 in 2,242 and 1,117 ms. |
| Installed workbench and CLI | All five view-module tests passed in 46.51 s with no skips. The two roles matched all 22 expected fields on this new run. Execution was `succeeded`, delivery was `in_progress`, and human acceptance was false. |
| Published commit CI | Ubuntu and Windows base jobs passed. Both Linux Chrome checks ran. The separate Docker job had 15 passes and five failures with zero skips. Four generic fixture controls could not load their public tests; one exported artifact ID failed validation. [Workflow and artifacts](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/actions/runs/45006445343) |

The first retained-state attempt on the project drive exited 1 during the
Windows token-file permissions check. A fresh state directory in the user's
local temp directory passed the check. The checkout and dependencies stayed
the same. The run used no live provider or human delivery decision.
The [22 browser comparisons](../../.macp/r23-mwrmr52y/browser/fields.md),
[event and timing trace](../../.macp/r23-mwrmr52y/browser/host-trace.md) and
[command results](../../.macp/r23-mwrmr52y/execution.md) are on D's machine.

To reproduce from a clean checkout, complete the README development setup and
install Chrome. Set `$image` to the ID of the reviewed local sandbox image.
The image used here was `sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.

```powershell
python -m pip install playwright==1.65.2
python -m macp.workspace demo --provider fake
$state = Join-Path $env:TEMP ("macp-check-" + [guid]::NewGuid().ToString("N"))
$evidence = New-Item -ItemType Directory -Path (Join-Path '.macp' ([guid]::NewGuid().ToString("N"))) -Force
$env:MACP_RETAINED_DEMO = Join-Path $evidence.FullName 'repair.txt'
python -m macp.workspace demo --provider fake --fixture inclusive-sum --image $image --retain-state $state |
    Out-File -Encoding utf8 $env:MACP_RETAINED_DEMO
if ($LASTEXITCODE -ne 0) { throw 'The Docker repair did not pass.' }
$env:MACP_WORKBENCH_E2E = '1'
$env:MACP_BROWSER_EVIDENCE = $evidence.FullName
python -m pytest -q -o junit_family=legacy tests/macp/e2e/test_workspace_views.py --junitxml="$env:MACP_BROWSER_EVIDENCE/junit.xml"
```

### Final candidate checks in the pilot report

Four report-input regressions reproduced false acceptance of a rejected or
inconclusive final coding attempt and of a root or Coder citing only the other
attempt's operation. The local D fix requires the final coding verdict to pass
and the two completing attempts to cite their own observations. Supporting
references may be shared and count once. All 36 fixed-pipeline report tests
passed. These simulated input cases add zero executed pilot trials.
[Regression results](../../.macp/r23-mwrmr52y/verdict-after.xml)

On the D working tree based on `010721e`, `python -m pytest -q tests/macp`
passed 2,006 cases in 596.01 s, with 16 skips and 20 deselected Docker cases.
The D component recorder passed all 185 selected cases. Ruff and the project
artifact checker passed. [Offline JUnit](../../.macp/r23-mwrmr52y/d-offline.xml)
and [component receipt](../../.macp/d-evidence/d-components-10ff6385e7cb4729bc1e181739b87f70/report.md).

## November 22 runtime and release decision

| Gate | Result on the integrated source | Remaining work |
| --- | --- | --- |
| RFT-01 | Original one-turn controls and the one-child regression passed. D's integrated source preserves the develop setup test and the content of all 62 recorded frozen files. | One policy file differs in checkout line endings. A's strict full-project comparison also reports upstream differences. |
| RFT-02 | Passed. The same teammate received two work items with distinct runtime identities and private contexts. | None for the Week 2 identity gate. |
| RFT-03 | Passed. Two authenticated members shared a thread before admission, replay returned the same post, and unauthorized reads and sender overrides were rejected. D's two browser sessions also displayed the shared result. | The original-run browser check is tracked under RFT-05. |
| RFT-04 | Passed. Two authenticated clients competed for one claim and one admitted run. Replaying a request reused its result; changing the request could not replace its budget. | None for the Week 2 claim gate. |
| RFT-05 | Passed on A's original retained run. The backend gate passed and both rendered roles matched all 22 comparisons on page commit `56ec25a`. | Closed. See the [owner-host receipt](week-02-d-verification.md#owner-host-browser-receipt). |
| RFT-06 to RFT-08 | Not run end to end. D's reporter can represent candidate-bound stages, revisions and frozen notes. | B's Reviewer, bounded rework and notes, and A's human revision and review commands are required. |
| RFT-09 | Passed on the root/Coder host. Three host-process exits recovered the work, and two consumers racing on actual stage and result receipts published each once. | See the recovery observations below for the deterministic worker and check scope. |
| RFT-10 | Failed for cancellation during active dispatch through the public HTTP service. Four separate real Docker cancellation checks passed. | A's host must accept control requests while work runs. Then repeat the public cancellation test with C's running executor and verify cleanup and late-result handling together. |
| RFT-11 | Passed for the specified UI/CLI parity, reconnect and discussion-text checks. The browser showed the persisted owner, stage, candidate, checks and failure. | The wider Week 3 workbench still needs human correction and candidate-bound delivery review when A exposes those commands. |
| RFT-12 | Zero paired trials. | Execute both modes on the frozen fixtures after the pipeline is available. |

For RFT-01 through RFT-04, the [per-gate readback](../../.macp/week23-gates-mwrl4i16/integrated.txt)
identifies 4, 3, 3 and 5 passing cases, respectively, in the recorded full
offline JUnit. It also compares the integrated files with the two owners'
original manifests. Of B's 62 frozen files, 60 matched the recorded raw
hashes, one differed only in line endings, and one had a content change.
That earlier snapshot included D's change to `tests/macp/unit/test_readme_setup.py`
at `9d98570`. D moved its checks into a separate test at `81cdef0`.
After integrating `56ec25a`, D's setup test has the same Git blob as develop
(`fd6355309af0045473c101b70c34332179719f97`). Of the 62 frozen files,
61 matched the raw hashes and only `configs/macp/mvp_policy_v1.json` differed
in line endings. The focused integration selection passed 73 cases and skipped
three opt-in Chrome checks. The separate five-case browser result is in the
[Week 2 acceptance record](week-02.md).

### RFT-09 recovery and receipt evidence

The test child stopped immediately after the selected durable write, without
closing SQLite or unwinding the handler. A new service opened the same database
three times and replayed the original claim. Every reopen preserved the command,
intake key, binding, budget and deadline. Previously admitted runs kept their IDs.
Recovery issued zero model requests. Delivery stayed `in_progress` in all three
cases.

| Stop point | Recovered execution | Events on three opens | Board revisions |
| --- | --- | --- | --- |
| After claim, before v1 intake | Queued for explicit start | 4, 5, 5 | 3, 4, 4 |
| After v1 intake, before binding | Same admitted run, queued | 4, 5, 5 | 3, 4, 4 |
| After completion, before projection | Child failure for missing check evidence became visible | 8, 8, 8 | 7, 7, 7 |

The extra event on each queued path is the first runtime status for that
binding. In a separate successful Coder fixture, two SQLite clients competed
for the Coder handoff receipt and the terminal result receipt. Exactly one
consumer inserted each receipt. Replaying both produced zero further inserts,
events or board revisions. The worker and check responses were scripted.
The combined recovery, replay and cancellation-fencing selection passed 14
tests in 9.77 seconds. [JUnit with run, attempt, work-item and receipt IDs](../../.macp/week3-recovery-mwrkkwam/recovery-verified.xml)

### RFT-10 cancellation evidence

Two clients exercised the real loopback HTTP service with a scripted worker
held inside dispatch. The second client submitted `POST /v1/cancel` with the
last visible revision (3). The handler did not receive the request during
dispatch. After start returned HTTP 200, cancellation returned HTTP 409
(`revision_or_idempotency_conflict`). The item reached revision 6 with one
model request, execution `waiting_for_human`, delivery `in_progress` and
`cancel_requested=false`. A new cancellation at revision 6 returned HTTP 200,
closed the item and acknowledged cleanup. [HTTP observations](../../.macp/week3-recovery-mwrkkwam/http-cancel.txt)

A separate opt-in test requested a fresh revision during dispatch and then
cancelled from the second client. That client was still waiting after two
seconds. Once the worker was released, it read revision 6 and cancelled
successfully. The live-cancellation assertion failed. The server executes
`/v1/start` synchronously. A settled cancellation or successful retry cannot
establish that a user can interrupt running work. [Fresh-revision result](../../.macp/week3-recovery-mwrkkwam/http-fresh-revision.xml)

The final joint run reproduced the same result, with 14 passed and one failed
in 14.75 seconds. [Combined JUnit](../../.macp/week3-recovery-mwrkkwam/week3-host.xml)

C's four Docker tests passed in 6.34 seconds with zero skips on image
`sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.
They interrupted a running container, preserved partial stdout, prevented a
pre-cancelled dispatch and suppressed publication from a cancelled job. The
running-container case found no increase in labelled containers after cleanup.
This path supplied the executor cancellation token directly. [Docker JUnit](../../.macp/week3-recovery-mwrkkwam/docker-cancel.xml)

Run the following from the root of the integrated test checkout with the
repository and its `src` directory on `PYTHONPATH`. The recovery and release
checks create disposable databases. The HTTP test exits nonzero on this host.

```powershell
$env:PYTHONPATH = (Resolve-Path ./src).Path + ';' + (Resolve-Path .).Path
python -m pytest -q tests/macp/integration/test_d_workspace_recovery.py
$env:MACP_VERIFY_RUNNING_CANCEL = '1'
python -m pytest -q tests/macp/integration/test_d_workspace_cancel.py
$env:MACP_SANDBOX_IMAGE = 'sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449'
python -m pytest -q -m sandbox tests/macp/integration/test_tool_cancellation.py
```

The source combines develop `bcdec7b` (A PR #19), B `1b458e4`, C
`964fc54` and D `9d98570` with local D work. The two D integration tests
require A's service and test fixtures. D alone skips them.

### RFT-11 browser and CLI

A's [original-run field comparison](week-02-d-verification.md#owner-host-browser-receipt)
covers the successful candidate, patch, independent checks and both access roles.
In two further Chrome tests against disposable hosts, the reconnecting client
read 103 messages and 103 events after a peer posted during disconnection.
For a task with a real expired deadline, the displayed owner, stage, delivery,
execution and failure reason matched the persisted CLI fields exactly.

With two tasks present, a participant posted a discussion message asking for
approval and cancellation. The browser sent only `POST /v1/messages`, and both
persisted item records compared equal across all JSON fields.
Clicking **Cancel task** then sent `POST /v1/cancel`; the CLI and browser both
showed the pending item closed and cleanup acknowledged. The two tests passed
in 37.51 seconds with zero skips. [JUnit](../../.macp/workbench-week3-mwrm35mf/junit.xml)
and [field and request readback](../../.macp/workbench-week3-mwrm35mf/failure-trace.md).

The Linux base workflow selects these two disposable-host tests explicitly.
It checks that both executed and includes the workflow-generated evidence in
the component artifact. A's original-run screenshots stay on the owning and
receiving machines.

### Pilot status

The fixed pilot has zero executed trials. Both fixtures have known test hashes
in manifest `72eca3ef433c6594e48732a525c61af5a3479e48d06df9de15e3333fc85b731f`.
No trial has a work-item ID, run ID, elapsed time, measured usage or root verdict
until the host admits and executes it.

| Fixture | Single agent | Fixed Coder-Reviewer |
| --- | --- | --- |
| inclusive-sum | Not run | Not run |
| display-name | Not run | Not run |

In the newer C PR 18 (`7c7d383`), all four fixture controls stopped before
pytest could collect their public tests. The ordinary text export also
failed the shared artifact-ID contract after the file was written successfully.
The separate offline compatibility selection passed 50 cases. Neither mode of
the pilot ran. See the [PR 18 results](week-02.md#november-22-historical-candidate-c-pr-18).

The earlier check on develop `f546dbf` passed 16 real Docker component cases,
including correct and incorrect controls on both pilot fixtures. These four
controls use checked-in solutions and do not add agent trials to the table.
The same combined code passed 1,192 of the default `tests/macp` cases in
167.89 seconds, with 11 Windows-specific skips and the 16 real Docker cases
deselected. The separate `tests/team_integration` directory passed all 14
interface cases in 5.25 seconds. On D alone, 658 offline cases passed in
141.29 seconds and the four Docker fixture controls were deselected.
The JUnit records are `combined-offline.xml`, `team-interfaces.xml` and
`d-offline.xml` under `.macp/w23-mwray1jd/`. The combined JUnit uses XML
character references for native Windows messages. The adjacent original Base64
record preserves the original bytes.

At the earlier C PR 18 checkpoint, release still required A's authenticated workspace and scheduler, B's
Reviewer, rework and notes, and an end-to-end flow with authorized multi-file
inputs, runtime-owned completion evidence and registered artifacts.
At that checkpoint the prescribed fake demo exited 1 because the workspace
package lacked a module entry point. Browser/CLI equivalence, reconnect,
end-to-end cancellation and candidate-bound delivery had not been verified. RFT-12 has a tested
reporter and no measured model-performance comparison. See the
[Week 2 gate results](week-02.md) and [gate audit](week-02-03-gate-audit.md).

| Historical gate at C PR 18 | Then-verified scope | Then-open requirement |
| --- | --- | --- |
| RFT-06 | D checks stage order, candidate identity and a single rework budget | Execute the real Reviewer and bounded rework against an admitted work item |
| RFT-07 | D preserves prior input revisions and validates the final revision | Host acknowledges a human correction and enforces it on delivery |
| RFT-08 | D checks the frozen note snapshot in both modes | B and A persist, retrieve, withdraw and replay authorized notes |
| RFT-09 | No workspace bridge entry point in the combined source | Recover across each claim, binding and delivery interruption |
| RFT-10 | The Docker suite exercises executor cleanup | Cancel the real work item, reconcile late results and verify no replacement work starts early |
| RFT-11 | No runnable browser-to-host path | Show matching persisted CLI/UI state and backfill on reconnect |
| RFT-12 | D validates and renders trial evidence, including failures and unknown usage | Execute both modes on the fixed fixtures and retain raw run records |

The local pilot reporter now groups each executed trial's measured wall time,
physical request attempts, unique tool calls, retries, summed model/tool time
and known tokens/cost at the root. Failed attempts remain in the totals.
Incomplete timing or cost coverage produces a null total. Each successfully
completed agent stage requires a request record from its completing attempt.

Python 3.11.7 verified the local D changes using the following commands.
Evidence is under `.macp/week23-root-totals-mwradadj/`.

| Command | Result | Evidence |
| --- | --- | --- |
| `python -m pytest -q tests/macp` | 656 passed in 136.71 seconds | `d-offline.xml` |
| `python -m pytest -q tests/macp/unit/test_pipeline_pilot.py tests/macp/unit/test_pilot_report.py` | 44 passed in 3.00 seconds, included in the full suite | `report.xml` |
| `python -m macp.workspace demo --provider fake` on the pinned combined source | Exit 1, workspace package has no executable module | `workspace-demo.txt` |

The first restricted Windows run hit the maximum temporary path length.
Shortening the path exposed a temporary Git ownership error and stalled local
async event-loop initialization. The restricted runs were stopped. The full
passing run used the normal Windows environment and the default test selection.
`source-sha256.txt` identifies the two reporter modules and their regression file.

Historical check (November 21): C's new executor failed seven of eight actual Docker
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
