# Week 3 / Member A: runtime, recovery and delivery controls

Verification record for the 2026-11-16 through 2026-11-22 task card, assembled
on 2026-11-23. This is A's local integration evidence, not a replacement for
[D's release record](week-03.md) or a claim about live model performance.
The [collaboration amendment](../raft_collaboration_weeks_02_03.md) and the
[Week 3 Member A card](../team_execution_and_acceptance.md#member-a-runtime-and-integration-2)
define the scope. The change summary surveyed the older `ec8d98a` B checkout;
its missing tools are not missing from this integration.

## What the host now proves

| Gate | Observed A integration result | Limit |
| --- | --- | --- |
| RFT-06: fixed review | One claimant, Run, root ledger and deadline. An immutable Reviewer target exists before the Coder handoff; only a durable, scoped coding check releases it. Direct acceptance used 7 observed model requests; one review-requested revision used 14, a distinct Coder/Reviewer pair and an independently checked final candidate. | These are scripted model requests with real Docker tools. A Reviewer recommendation is not a trusted verdict; a passing test double is not a delivery target. |
| RFT-07: correction and acceptance | Revision 2 was stored as an authenticated thread message, included in an observed Coder request and supplied to the Reviewer. An obsolete revision was denied even with the right patch bytes. Only an authorized human accepting the current input, artifact/snapshot hashes and checked operations changed `in_review` to `done`. | An observed superseded model call remains charged. It cannot publish its decision. Unmeasured tokens and cost are unknown. |
| RFT-09: crash and deduplication | Actual process exits after extension claim, after v1 intake/before binding, and after completion/before projection recovered the original work on repeated opens. Racing consumers applied each durable handoff and result once; readback and restart alone made no model request. | A new process does not inherit arbitrary stacks. An unobserved external request, orphan reservation or lost dispatched resume command is not safe to replay. |
| RFT-10: cancel while work is running | Two loopback HTTP clients used one storage owner. The second cancelled while a real container was running pytest. The command first showed cleanup pending; the host closed only after removing the container. Late results could not publish, no replacement ran, and no new labelled containers remained. | Unknown cleanup remains blocked across restart. A timeout or a stop request is not a cleanup receipt. |

[Per-round runs and candidate hashes](week-03-member-a-review.md),
[portable observation records](week-03-member-a-traces.json), and the
[API/CLI guide for D](week-03-member-a-api.md) contain the details. In the
dedicated cancellation observation, the Run was
`run_1bde2aad07934a29a43f7e9eac453e09`, job
`job_00fccfaae0d04660a3044274b617bbde`. The measured post-cancel interval to
acknowledged cleanup was 0.359 s; it is one measurement, not a latency promise.

The separate D recovery harness killed the process at the three specified
transaction boundaries and reopened the same database three times. After claim and
after intake, event counts stabilized at `4 / 5 / 5` and board revisions at
`3 / 4 / 4`; after completion they stayed at `8 / 8 / 8` and `7 / 7 / 7`.
The two receipt races each had exactly one winning insertion. See
`week03-a-d-recovery.xml` and the matching portable samples above. This is
evidence for deduplicating **local state changes**, not exactly-once provider
or container execution.

## Continuation and integration boundaries

- `status`, `resume` and `export` accept an authorized work-item ID or its
  bound Run ID. Reads use the same stored facts as the HTTP service. Only a
  typed command at a verified safe boundary can issue another request. A reply
  to `ask_human` must come from the addressed human; an ordinary comment,
  including text that resembles approval, cannot grant new authority.
- A checked candidate, a Reviewer's advisory decision, independent root
  success and human delivery acceptance are four separate records. The fixed
  fixture requires the actual broker and image for `done`. A pre-start
  correction does not create a Run; a terminal Run is never reopened. New
  requirements after termination need a linked new item and a separate claim.
- A corrected script cannot silently reuse a prior check or artifact. If a
  required next step no longer has a current input and no execution is in
  flight, the host can report a terminal failure requiring a linked item. If a
  scoped tool is unresolved, the host reports the wait; cancel and confirm
  cleanup before authorizing replacement. No timeout grants a new lease.
- Once the original Coder has finished, only an authenticated `resume` at an
  idle, funded boundary can admit the one fresh pair for a new human input.
  The old patch, operation IDs and advisory remain attributed to the old
  revision, including when the new patch happens to have the same bytes. A
  second revision pair, an unresolved reservation or insufficient budget does
  not qualify. [Status reasons and next actions](week-03-member-a-api.md#deliver-exactly-what-was-checked)
  distinguish these cases for the workbench.
- A cancellation or deadline sweep after restart checks durable model
  reservations for the original Coder, a corrected request at the same effect
  slot, and the Reviewer. Without an observed request outcome, the Run stays
  blocked even after the deadline; no successor is admitted. A known returned
  response with unavailable token/cost measurements is different: cleanup can
  be acknowledged while its usage remains unknown. Both sides were exercised
  for each of the three request types.
- Fixture host review is opt-in (`--review-mode accept` or `request_changes`).
  Without it the original one-child path remains the default. The coordinator
  and independent checks here are deterministic; they are not additional model
  turns. Notes were held empty for these fixture runs. B/C's note gate and D's
  comparative pilot are not claimed by this record.

## Browser handoff

D's existing `tests/macp/e2e/test_workspace_views.py` passed all five cases
in a real local Chrome run (`week03-a-browser-recheck.xml`, 107.05 s). The
retained, real one-child fixture was `run_3370cfb9caa5497a947c2aa20846b40e`.
All 22 recorded owner/member/CLI comparisons matched, including both check IDs,
their Docker origin and the private-evidence denial. The other browser cases
covered reconnect, an actual failed board and inert untrusted text. The local
captures `w3-a-ui-recheck-01/{fields.md,owner-view.png,member-view.png,failure-board.png}`
are under `.macp/verification/`; no control file or raw database is published.
This verifies compatibility with D's existing views, not browser controls for
the new review flow. D can integrate those against the documented API.

For reproduction, first retain a new genuine Coder-only demo and its JSON
stdout. Set `MACP_WORKBENCH_E2E=1`, `MACP_RETAINED_DEMO` to that JSON and
`MACP_BROWSER_EVIDENCE` to a new private output directory before running the
browser module. An earlier Chrome invocation passed the functional assertions
but failed once during Windows temporary-directory teardown (`WinError 32`);
the independent rerun used the directly managed Python 3.11.5 interpreter
with the same environment packages. It finished with zero skips or failures.

## Reproduce

Use the project's development environment, a trusted local `macp-sandbox:week2`
image, and a new, private test directory. No image pull or live provider is
needed. The measured host used Windows, Python 3.11.5, SQLite 3.41.2, pytest
9.2.0, Pydantic 2.14.3, Docker Desktop engine 29.9.2 and Docker image
`sha256:2e46f2e0f1e74d8bf85b1dbb11b55ba00a0656556f8ed736ca281eccd98583f5`.

```powershell
python scripts/check_week03_a_baseline.py
python -m pytest -q tests/macp/integration/test_workspace_recovery.py tests/macp/integration/test_restart_recovery.py tests/macp/integration/test_cancel_fencing.py tests/macp/unit/test_completion_delivery.py
$env:MACP_VERIFY_RUNNING_CANCEL = '1'
python -m pytest -q tests/macp tests/team_integration
python -m pytest -q -m sandbox tests/macp/integration
python -m ruff check src/macp tests/macp scripts
python scripts/check_english.py
python scripts/check_project_artifacts.py
python scripts/check_upstream_baseline.py
```

To retain local JUnit observations pass `-o junit_family=legacy` and
`--junitxml=<new-local-evidence-file>`. On Windows, `--basetemp` should point
to a **new, dedicated** directory; pytest may clear a reused directory. Run
real Docker selections serially because the cleanup checks take a before/after
inventory. Test credentials and retained databases are not release artifacts.

## Local verification results

Counts below are executions, not distinct work items. The role card, focused
regressions, browser and Docker runs overlap other selections; do not sum the
rows. JUnit basenames refer to `.macp/verification/` on the verification host.

| Check | Outcome | Local record |
| --- | --- | --- |
| A's four named task-card files, default selection | 27 passed; 1 real Docker case deselected and exercised separately. | `week03-a-card-final.xml` |
| Default offline selection: `tests/macp` and `tests/team_integration` | 2278 passed, 16 skipped, 0 failures/errors. The three disjoint reports cover all 2294 selected node IDs; 52 others were excluded by the default markers. | `week03-a-unit-final.xml`, `week03-a-integr-final.xml`, `week03-a-overlay-final.xml` |
| Existing runtime/host compatibility after the fixes | 71 passed, 1 Docker case deselected. Included the original fixture, workflow, tool dispatch, D's process exits and an actual two-client cancel with `MACP_VERIFY_RUNNING_CANCEL=1`. | `week03-a-impacted-final.xml` |
| Full `-m sandbox tests/macp/integration` rerun, pinned real engine/image | 51 passed, 1 skipped, 516 other tests deselected. All four reviewed delivery paths, the original one-child path and the public running-cancel case passed here. | `week03-a-sandbox-final.xml` |
| D's existing workbench with opt-in Chrome and retained real fixture | 5 passed, 0 skipped; 22 retained comparisons matched. This row is not new browser UI for the review controls. | `week03-a-browser-recheck.xml` |
| Repository checks | Ruff, Python compilation and `git diff --check` passed. English/artifact checks covered 697 text files, and the upstream ledger verified 538 records. The separate Week 3 freeze check passed with the historical differences disclosed below. | Commands above and [freeze manifest](week-03-member-a-baseline.json). |
| Live model, hosted CI, D's comparative pilot | Not run for this handoff. The real Docker rows used fake model turns. | No claim of release-wide acceptance, live performance or token cost. |

The offline count combines a broad regression run and the final targeted
changes, not one monolithic invocation. The unit/default-e2e/team shard had
1762 passes and 16 skips; the main integration shard had 478 passes. After
the late correction and restart fixes, the five affected integration files
(`test_workspace_review_pipeline`, `test_workspace_obsolete_inputs`,
`test_cancel_fencing`, `test_workspace_control_api`, `test_workspace_review_supersession`)
had 38 passes. An independent `--collect-only` comparison found zero duplicate,
missing or obsolete IDs. The 16 default skips were ten Windows symlink cases,
two reserved-device-name cases, one POSIX FIFO case, and three opt-in browser
cases. Those three browser cases ran in the separate Chrome pass; the platform
skips were not converted into passes.

In the full sandbox run the one unexecuted case was
`test_a_symlink_out_of_the_workspace_is_refused`: Windows declined to create
the test symlink (`WinError 1314`). This is not a pass for that path. The
full run's public-cancel cleanup interval was 0.703 s, with no new labelled
containers remaining. Its independent report SHA-256 was
`65107bf214eeddd1e989da42c50205c4fb42de42ae43b2f60cd7492bff4e0df8`.

The first broad offline run is retained as a failed diagnostic, not counted as
a pass: 2251 passed, 17 skipped, one failure. A legacy authority hook rejected
the changed call signature. Unchanged inputs now preserve that hook; changed
inputs require revision-aware authorization and fail closed otherwise. The
original failing test passed unchanged in the later impacted-host run. The
Chrome teardown failure and its successful separate rerun are recorded above.

## Baseline and release ownership

Local `A` was fast-forwarded to the integrated `develop` commit
`acbf0f9f601ce3855d276d0c0afea61708df0479`, tree
`6ea18cadcc0ea50823e4dfa0f6ab10d906ad6fb6`. B and C's required components
are present; a browser and comparative research pilot are downstream, not
prerequisites for A's dispatch/control work. Remote refresh was unavailable;
this identifies the tested local commit, not an assertion about remote HEAD.

The [freeze manifest](week-03-member-a-baseline.json) pins 676 entry paths:
663 protected files and 13 pre-existing additive host modules that A can
change. The 62 pinned v1 files match and the historical Week 1 plan sections,
policy, migrations and acceptance records were not rewritten here. Ten files
already differed at entry from the much older 537-file A manifest. They remain
reported, not waived: the historical strict comparison still flags them (527
of 537 raw matches). Existing tests were not edited to fit the new flow.
No hosted CI, push, external model run, research result or RFT-12 pass is
implied by the local verification.
