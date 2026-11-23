# Week 3 workbench on A PR 24

## Current D integration with A `c3660de`

The Coder and Reviewer follow the [eight-correction window in A's API](week-03-member-a-api.md#deliver-exactly-what-was-checked).
Once the first Coder acknowledged eight corrections, the host admitted the ninth.
D's regression captured all seven replacement model calls. Each received the
latest eight bodies in order (input revisions 3 through 10). Both roles recorded
those eight hashes. The authorized thread retained the original nine bodies.
The earlier nine-body prompt result below belongs to commit `17b88b5`.

The export counts a legacy zero-attempt usage row as zero when a matching turn
receipt survives. An outstanding PR 24 finding concerns older databases that
lost the receipt before the host stopped. An ambiguous provider-error row can
still count as one observed request. The D export uses A's implementation.

Local verification passed 79 offline integration and unit cases, eight Docker
cases, and six workbench cases (four Chrome scenarios and two rendering
checks). The Docker selection included the eight-message prompt inspection and
the equal-budget fixture checks. The Chrome scenarios covered clarification and
resume, replacement of a Coder-Reviewer pair, and both human review decisions.
JUnit reports are in `.macp/d-update-c3660de/` in the primary checkout.
The `browser/` subdirectory holds the four screenshots and their JSON receipts.

## November 23 follow-up on B's note adapter

The D integration at `0c29c91` contains A `e1df252`, B `bdafe63`,
C `a43166c` and the two host fixes below. The remote heads observed during
verification were D `af04142` and develop `acbf0f9`. This checkout is local.

| Gate | Actual observation |
| --- | --- |
| RFT-07, fresh Coder and Reviewer | Eight pending clarifications filled the queue. A ninth received HTTP 409. After the first Coder acknowledged the eight, the host accepted the ninth. The replacement Coder and Reviewer each recorded the exact nine body hashes and the projected message hashes for revisions 2 through 10. The original start used six model requests, explicit resume used seven, and Docker independently checked the revision-10 candidate. |
| RFT-09/12, interrupted accounting | Stopping after the physical request was recorded and before the start command's final receipt left the command uncertain on restart. The claimant's export reported one observed model request and an unknown total. The ordinary member received no accounting. |
| RFT-08, confirmed notes | The B readback, persistence, withdrawal and scope selection passed 38 tests. D also matched every recorded model request in the three Docker runs below with its actual turn receipt. All 27 had an empty included-note list and null snapshot version/hash. Authenticated host confirmation, restart, fresh-session inclusion, cross-teammate denial and withdrawal are still pending on A's host. |
| RFT-11, UI/CLI | All 11 browser and rendering cases passed. The retained Week 2 comparison matched all 22 fields. Chrome rejected an otherwise successful candidate in `run_6479dfe4f32d4a3eb03c5b8741bffdea` and accepted the checked reworked candidate in `run_252baea0380c48879c61376d0a5ff9ee`. Both decisions were read back after restart. |

The nine-clarification case used `workitem_08fab003a1b54440a60369c191cc1677`
and `run_a6fbab0819c74bfc920804283f5d7fd5`. The candidate SHA-256 was
`395283e5a33c130ed848f5690cc25373c04781bbae55b722b223a19f50e9bb53`.
The root check was `operation_a47ddc0cde29a1915678254f751f59732f06d34fc41438f2983948ff1bf4af8a`.
An intermediate fix stopped after one replacement Coder request with
`assignment_mismatch` because the next turn dropped part of its original
assignment. Commit `1cfd35b` keeps required input stable within a revision.
The prompt byte limits, per-message checks and eight-pending limit still apply.
Commit `6737e95` reconciles measured usage on the bound Run after restart.

### Scripted Docker measurements on B's adapter

Each independent claim used the same immutable Linux image below and allowed
14 model requests, 8,192 tokens and 600 seconds on its root ledger. All roots
succeeded and awaited human delivery review. No human intervention occurred in
these three runs. Actual tokens and cost were unknown.

| Fixture mode | Work item | Run | Model / tool requests | Model / tool seconds | Submission to root check (s) |
| --- | --- | --- | --- | --- | ---: |
| Root and Coder (`off`) | `workitem_f855315ec39e4da88e2e4f2e3c28c341` | `run_d71662b2f8094c7481e45ee7eefb866c` | 6 / 4 | 0.344 / 2.903 | 6.478293 |
| Direct review (`accept`) | `workitem_0628d762eca644e1a03aa7c3ae3aa6e7` | `run_46bc81d687f44226b11be17710f59bcd` | 7 / 4 | 0.476 / 3.431 | 7.777460 |
| Bounded rework (`request_changes`) | `workitem_fa08513c73b44dc584380388c154bf51` | `run_182b6ad2b93040bfaafdbd2fb8cc27ba` | 14 / 7 | 0.928 / 4.674 | 12.936562 |

The RFT-12 pilot has zero eligible pairs.

D registered one prospective offline repetition for each fixture using
`fixed-responses-v1`, the measured image, 14 requests, 8,192 tokens, a
600-second root deadline and the empty-note condition. The proposed single
arm uses the same `coder_v1` profile as the team's Coder. The host still has
to demonstrate that mapping. The input has four `not_run` records and no
Run IDs. The pilot CLI reported two planned pairs, zero pairs with both
arms executed and null paired completion rates. Earlier Docker control runs
retain their own measurements above.

The configuration fingerprint is
`c0b3632f5e5bfdbd64f7e1dcd4aab7194f378174d02fee5c40276b0f818d9f24`.
The local evidence directory `.macp/pr24-d-evidence/paired-pilot-plan-83675b9/`
contains `source-inputs.txt` with the hash inputs, `pilot-input.txt` with the
validated trial records, and `report.md` rendered by the normal CLI. This
command reproduces the report from the D integration worktree.

```text
python -m macp.evaluation.pilot ../pr24-d-evidence/paired-pilot-plan-83675b9/pilot-input.txt
```

Before starting either arm, compare the actual profile, checks, image and
source inputs with the plan. Changes require a new fingerprint for both
arms. The two report modules passed 53 tests, including disjoint fixture
versions and repetitions, absent arms and unsuccessful matched runs.
The broader selection with fixture integrity and B/C telemetry passed 75
tests. Both JUnit receipts are in the parent evidence directory as
`paired-pilot-report.xml` and `paired-report-integration.xml`.

| Fixture | Single agent | Fixed Coder-Reviewer |
| --- | --- | --- |
| `inclusive-sum` | Not run. The host has no single-agent entry point. | The runs above exercised real tools. Their note receipts do not establish the frozen note condition for the paired trial. |
| `display-name` | Not run. The host has no single-agent entry point or fixture selector for this case. | Not run. The host fixture selector accepts only `inclusive-sum`. |

A's remaining handoff is the single-agent entry point, the second fixture in
both modes and the authorized host note controls.
B supplied the [host readback contract](week-03-member-b.md#rft-08-host-readback-handoff-2026-11-23).
D can repeat the same public claims and compare prompt inclusion with durable
receipts when those paths ship. Live provider trials remain deferred.

Raw evidence is in the main checkout under `.macp/pr24-d-evidence/`.
`combined-sandbox.xml` records 55 passes, one Windows symlink privilege skip,
the three runs above and their redacted per-request note receipts.
`combined-linux/junit.xml` records the skipped case passing on Linux.
`combined-review-browser/` contains the 11-case JUnit, browser captures and
field comparisons. `review-regressions.xml` records 33 passing offline tests.
`notes-bdafe63.xml` records the 38 note and scope cases. The Docker command
below uses the fixture image configured in the following sections.

```text
python -m pytest -q -m sandbox -o junit_family=legacy tests/macp/integration tests/team_integration --junitxml=combined-sandbox.xml
```

A new Python 3.11.7 environment installed the README dependencies and the
editable checkout. Invoked from outside the repository in Python isolated
mode, the demo reached `waiting_for_human` with one fake model request,
zero tool calls and human acceptance false. The installation and demo evidence
are in `combined-clean-dependencies.txt`, `combined-clean-install.txt` and
`combined-clean-demo.json` in the same evidence directory.

B's verifier passed all 503 original files. All 62 frozen v1 file hashes
matched the manifest on disk. A's author-specific entry check reported nine
changed paths in the combined B/D documentation, inputs, turn projection and
workbench. Its full result is `combined-a-author-check.txt`. The author
manifest remains pinned to A's original scope. A's head still runs a deadline
sweep on every 25 ms HTTP poll. The two functional fixes above leave that
separate performance finding open.

The full offline selection passed 2,283 tests, skipped 18 and deselected 59
in 811.15 seconds (`combined-offline.xml`). Of the skips, the four opt-in
browser cases passed in the dedicated browser selection, the two-client cancel
case passed with `MACP_VERIFY_RUNNING_CANCEL=1`, and eleven POSIX filesystem
cases passed inside the network-disabled Linux image. The latter used the
fixtures defined by the selected modules. The two informational Windows
`CON` and `AUX` device-stat probes were still skipped when run in a terminal.
The same Windows selection passed 17 device-name checks. The corresponding
records are `combined-two-client-cancel.xml`, `combined-linux-offline/junit.xml`
and `combined-win-devices.xml`.

The final browser selection on the committed runtime passed all 11 cases.
`combined-final-browser/` retains the 22 matching fields and the final human
decision receipts. The claimant rejected `run_abf1a824658344bba386f5ab493f177b`
and accepted `run_d7f5fcfe278e45fb8a97eca5c1196b0a`. Commit `17b88b5` also
inspected the actual model prompts in the nine-clarification regression. All
six fresh Coder requests and the Reviewer request received the complete ordered
text. The offline and real-Docker selections both passed
(`combined-nine-prompts-final.xml`). An initial test probe intercepted only
the Reviewer's synchronous provider method. The final probe observes the
shared asynchronous call before either provider consumes the prompt.
The local file `combined-evidence-sha256.txt` lists the SHA-256 hashes of
28 verification artifacts, including the final Chrome captures and receipts.

## Initial workbench integration

D integrated the task view with A's authenticated workspace at `e1df252`.
The workbench, tests and workflow are in local integration commit `8446492`.
The browser reads the task, status and permitted evidence from the same host as
the CLI. Separate buttons submit a clarification, request a resume, or accept
or reject the reviewed delivery. Human review pins the displayed item and input
revisions, input hash, candidate and snapshot hashes, and both sets of check
operation IDs. The status and export APIs supply the persisted decision receipt.

## Run the page

Use the development environment in the README, Chrome and a previously built
Linux sandbox image. On the machine that owns a retained workspace, set
`$state` to that workspace directory and use its original image and review mode.

On D's machine the reviewed source and its verified Python environment are
under `.macp`. From the main repository root, this starts the task page on D's
retained rework Run using its recorded state and exact image ID.

```powershell
$run = Get-Content -Raw .macp/pr24-d-evidence/request_changes.json | ConvertFrom-Json
$state = $run.retained_state
$image = $run.image_id
& ./.macp/pr24-d-evidence/combined-clean-env/Scripts/python.exe -I -m macp.workspace.views --state $state --image $image --review-mode request_changes --port 8765
```

From another checkout installed according to its README, launch the same
service with its local interpreter.

```powershell
python -m macp.workspace.views --state $state --image $image --review-mode request_changes --port 8765
```

Open `http://127.0.0.1:8765/` and sign in with the member's local credential.
For a retained demo, use its output to select the member who claimed this item.
In a second PowerShell window set `$run` to the parsed demo output from the
same state directory as the running service. On D's verification machine the
following commands start at the root of the main checkout:

```powershell
$run = Get-Content -Raw .macp/pr24-d-evidence/request_changes.json | ConvertFrom-Json
$ownerId = $run.claim.command.actor_id
$members = Get-Content -Raw (Join-Path $run.retained_state 'control/member-tokens.json') | ConvertFrom-Json
Set-Clipboard -Value $members.tokens.$ownerId
```

Paste into **Member token** and click **Open workspace**. A sign-in rejection
can occur if the service was started with a different state directory.
Select **View evidence**. A reader with artifact access sees the reviewed
candidate, the advisory model outcome and the independent root check.
On eligible work, **Submit clarification** records an input revision.
**Request resume** asks the host to resume under its current authority checks.
Pending or unresolved cleanup is displayed on the selected task. After review,
**Accept delivery** and **Reject delivery** submit separate human decisions.
[A's API and eligibility rules](week-03-member-a-api.md)

To create disposable acceptance state, choose a new path under an existing
local trusted directory. The following commands use the checked-in fixture and
a scripted model. The scripts retain a member token file in the local state.

```powershell
$image = 'sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449'
$state = Join-Path $env:TEMP ('d-workbench-' + [guid]::NewGuid().ToString('N'))
python -m macp.workspace demo --provider fake --fixture inclusive-sum --review-mode request_changes --image $image --retain-state $state
```

## Observed fixture runs

All three CLI runs used the same real Docker image
`sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.
A read-only transaction matched each model request to a reservation on its
original root ledger, each recorded tool to a completed operation, and the
final Coder and root operations to the same candidate. Each run reached
`succeeded` with human acceptance false. Token consumption and cost were
unavailable for every request. All times are seconds.

| CLI review mode | Work item and Run | Model / tool calls | Calls / tokens allowed | Model / tool time | Submission to root verification |
| --- | --- | --- | --- | --- | ---: |
| `off` | `workitem_9adcfa9adf3f4033945c0a518897de26`, `run_6de58f216372409ca1f16f6669837d97` | 6 / 4 | 6 / 8,192 | 0.333 / 3.227 | 6.654665 |
| `accept` | `workitem_e8f572d440b54c22ba511aeb48facc31`, `run_00aec6eaf0c044a8b6678d82f8550045` | 7 / 4 | 7 / 65,536 | 0.476 / 5.235 | 9.641654 |
| `request_changes` | `workitem_cddeaff396744931a978630b457dffab`, `run_94c3966215494a7ea0bd70ce25865c67` | 14 / 7 | 14 / 65,536 | 0.948 / 6.276 | 14.704702 |

In the rework run both Coder attempts used six requests each and both
Reviewers used one each. All four children belonged to the original root.
The root performed the independent check with zero model requests.
The final snapshot hash was
`ad885a02d9bf58dfa6d3297e57e25effd54859af015a986044cad00e0e9d4543`.
All three observed Reviewer receipts recorded input revision 1, an empty
included-note list, and null note version and hash. These receipts do not
establish a versioned note snapshot across both pilot arms.

### Same limits through the claim API

D submitted three independent `inclusive-sum` work items through the
authenticated host on the same image with 14 model calls, 8,192 tokens and
600 seconds allowed per root. Each ledger matched the authorized claim and
each physical request matched its reservation. All final Coder and root
checks inspected the same candidate within their Run. All three executions
succeeded. There were zero submitted human corrections or delivery decisions.
The fake provider's actual token and cost fields were unknown.

| Review mode | Work item / Run | Model / tool calls | Model / tool seconds | Submission to root check (s) |
| --- | --- | --- | --- | ---: |
| `off` | `workitem_f852f6b06c8c46928e4478afa106ca60`, `run_83c03584eea549049f03578e3d172f4a` | 6 / 4 | 0.565 / 16.249 | 25.435810 |
| `accept` | `workitem_59ba919a3aef465bbac4aa1616db7afd`, `run_de497e78ee77438d8dbda0be6969c53a` | 7 / 4 | 0.690 / 19.740 | 28.218744 |
| `request_changes` | `workitem_8c133d95bba6454fbca2b00836fad1ec`, `run_bf541908d213406ca96e6c5bd06f1658` | 14 / 7 | 1.842 / 29.707 | 50.625091 |

The default path used a root and a Coder. Direct review added one Reviewer
request. Rework added six Coder and one Reviewer request after the first
review. All stages used one ledger per Run. The JUnit properties preserve the
candidate hash, check IDs, request counts by role, timings and item state.
With `MACP_SANDBOX_IMAGE` set to the immutable image above, reproduce with:

```text
python -m pytest -q -m sandbox -o junit_family=legacy tests/team_integration/test_member_a_review_budget.py --junitxml=common-root-budget.xml
```

## Browser evidence

The following decisions came from Playwright operating Chrome on fresh,
disposable D workspaces. Before submitting each decision the test compared
the visible hashes, Reviewer request and Coder/root operation references to
the CLI status of the same Run. A second member could read the shared work
item and had no private candidate hash or acceptance button. Reopening the
workspace returned the same human decision receipt.

| Run | Interaction | Persisted result |
| --- | --- | --- |
| `run_b8e8c1aa8d2046148f7352ca6cda4f4a` | Reject a directly reviewed candidate | Execution `succeeded`, delivery `in_review`, accepted false. Receipt `deliveryreview_c28c75c8175d4089af57702311d9ce68`. |
| `run_cf633655139c46d88597bf9b1ab7b6bc` | Accept the candidate reviewed after one rework | Execution `succeeded`, delivery `done`, accepted true. Receipt `deliveryreview_96d2481e470744c9abd1e5e4a797413e`. |
| `run_8886e92401d54570bb112b8f45de2d61` | Submit clarification and explicitly resume | Acknowledged revision changed from 0 to 2 on the same Run. |
| `run_ae6ace9b99554c1c93ff297fe509c1d6` | Clarify after a durable Coder result, then explicitly resume | No target before resume. One fresh pair produced a target for input 2 on the same Run and deadline, with human acceptance false. Observed requests increased from 6 to 13 under the original cap of 14. |

The initial Chrome suite passed nine cases and failed one incorrect assumption
that revision 1 had already been acknowledged. The API returned 0. The page
now offers a human-wait resume after a new clarification. The corrected case
verified acknowledgement of revision 2 after the explicit resume.
A later browser run completed the UI assertions but failed to delete the
Windows test database after forcibly terminating its host. The browser helper
now shuts down the real HTTP server and waits for its SQLite owner to close.
An additional recovery test stops the fixture host between durable coding and
review. The interrupted start leaves the reported request total unknown, even
after a successful resume. The test verifies the observed counts separately.
The final suite passed all 11 cases in 137.24 seconds, including seven
Chrome scenarios and four rendering checks. On the retained Week 2 path
both member views and the CLI matched all 22 recorded field comparisons.

Local evidence lives under `.macp/pr24-d-evidence` in D's main checkout.
`ledger-comparison.json` contains the per-attempt request and operation
readbacks. The `workbench-final` directory contains the final JUnit,
redacted captures and receipts. Earlier attempts are kept separately.
The Linux workflow requires a non-empty screenshot and JSON receipt for
each of the four new interactions. It has been configured locally.
Reproduce the new Chrome cases from this branch with Playwright and Chrome:

```powershell
$env:MACP_WORKBENCH_E2E = '1'
$env:MACP_SANDBOX_IMAGE = $image
$env:MACP_BROWSER_EVIDENCE = (New-Item -ItemType Directory -Force .macp/week3-workbench).FullName
python -m pytest -q -m 'not live' tests/macp/e2e/test_week3_workbench.py --junitxml="$env:MACP_BROWSER_EVIDENCE/junit.xml"
```

## Regression and freeze checks

The integrated Docker suite passed 51 cases. Windows skipped one host symlink
case, which passed inside the same pinned Linux image on a separate run with
networking disabled. An earlier full selection passed 50, skipped one and
timed out waiting for the cancellation test's in-container marker. The
unchanged cancellation test passed alone and in the final full selection.
The first offline run passed 2,279 cases and failed one packaging check when
Git declined to inspect the independent worktree on this filesystem. The
recheck used a process-local `safe.directory` for this exact checkout. It
passed 2,280 tests with 17 skips and 54 deselections in 773.43 seconds across
`tests/macp` and `tests/team_integration`. The final browser run also covers
the opt-in fresh-pair case added after the offline selection was collected.
Ruff passed, the upstream ledger matched 538 records, and the English check
covered 701 text files.

The README installation in a new Python 3.11.7 environment resolved the
editable project to this checkout from an external working directory. With
Python isolated mode, the installed demo reached `waiting_for_human` after
one scripted model request and zero tool requests.

Before D's changes, A's Week 3 verifier checked all 676 entry files and
matched the 62 frozen v1 files in Git and on disk. After integration B's
503-file verifier passed. A's author-specific check flagged D's workbench,
its browser test helper, D's Week 3 report and the pilot contract after D
updated its list of outstanding prerequisites.
The A checker and its manifest retain their original hashes.

## Release gate readback

| Gate | Scope of the evidence on this integration |
| --- | --- |
| RFT-01 | The historical Week 1 freeze is covered by the baseline checks above. The four D-owned Week 2/3 paths are explicit integration changes. |
| RFT-02 through RFT-05 | The existing identity, shared-thread and atomic-claim gates retain their [Week 2 evidence](week-02-d-verification.md). Both rendered roles also passed the 22 field checks on D's own retained Docker Run. |
| RFT-06 | Direct review and one bounded rework executed with real Docker checks, distinct stage identities and one root ledger per Run. The browser and CLI agreed on the final candidate. |
| RFT-07 | Chrome submitted a revisioned clarification and resumed the same Run. Candidate-bound acceptance and rejection each produced their own durable receipt. A's [supersession evidence](week-03-member-a-review.md) covers refusal of an obsolete candidate. |
| RFT-08 | All 36 note, grant and resource-scope tests passed on the integrated checkout. B's worker consumed a confirmed note in a fresh session, and C's broker denied ungranted reads. The PR 24 fixture constructs its Reviewer without a note store and its Coder records no snapshot hash. A non-empty confirmed note through this fixture still requires host wiring. |
| RFT-09 | A's [recovery evidence](week-03-member-a.md) and the integrated offline selection exercise process exits and racing receipt consumers. The browser also read each human decision again after reopening the same workspace. |
| RFT-10 | The public running-container cancellation case passed. The suite checks acknowledged cleanup and a fenced queued Reviewer. Windows host filesystem coverage is reported separately above. |
| RFT-11 | Real Chrome sessions and CLI confirmed the shared thread/board, private evidence, current target and persisted human decisions. Read-only replay matched 22 fields. |
| RFT-12 | Zero matched pairs. Reviewed fixture receipts and measurements are available; the single-agent entry point and second fixture are outstanding. |

## Remaining comparative pilot

PR 24 supplies the fixed Coder-Reviewer path for `inclusive-sum`. Its
`off` mode still admits both a root and a Coder. The CLI accepts only
`inclusive-sum`. RFT-12 therefore has zero matched pairs. A's remaining
handoff is a single-agent entry point and `display-name` support for both
arms using the same claim limits and trusted checks. The shipped claim API
already accepts the common limits used above. Live model trials
remain deferred. [Pilot input contract](pipeline-report-contract.md)

The standalone note and scope receipt is `note-scope-native.xml` beside
`common-root-budget.xml` in the local evidence directory. To reproduce:

```text
python -m pytest -q tests/macp/unit/test_teammate_notes.py tests/macp/unit/test_week3_scope.py tests/macp/integration/test_workspace_artifact_scope.py
```
