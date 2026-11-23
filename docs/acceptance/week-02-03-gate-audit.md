# Week 2-3 v1.3 Completion Audit

## November 23 D integration checkpoint

Week 2 retains its owner-host RFT-05 receipt and 22 matching browser fields.
The [current Week 3 gate table](week-03-d-workbench.md#release-gate-readback)
and [November 23 follow-up](week-03-d-workbench.md#november-23-follow-up-on-bs-note-adapter)
supersede the earlier waiting states below. RFT-08 lacks authenticated host
note evidence. RFT-12 has zero eligible single-agent versus fixed-team pairs.

## November 22 workbench verification

A PR #19 and C's November 22 updates enabled an independent real-Docker
repair with a rendered thread, task board and authenticated evidence. Both
roles and CLI parity were exercised on D's local retained Run. The original
A run also passed the owner-host browser comparison on November 22. D verified
all 22 field and access checks and both screenshots. [RFT-05 receipt](week-02-d-verification.md#owner-host-browser-receipt)

The [D handoff](workspace-view-handoff.md)
contains the page, role-specific results and original-run replay commands.
The historical generic C tool checks below cover a separate execution path.

The [Week 3 runtime results](week-03.md#november-22-runtime-and-release-decision)
cover RFT-09 process recovery and receipt deduplication, which passed. RFT-10
failed during active HTTP dispatch even though all four Docker cancellation
checks passed. B's Reviewer and A's revision/review commands remain pending.

## Publication scope: 2026-11-21

The user authorized committing and pushing the completed D code, tests,
documentation and CI configuration to branch D, without merging into develop.
This publication does not claim complete Week 2/3 runtime acceptance. Local-only
statements in the histories below describe the state when each check was captured.
Raw `.macp/` evidence remains local; the checked-in records retain results,
source identifiers and reproduction instructions. Remote CI must be assessed
separately against the published commit.

## November 22 follow-up on C PR 18

C `7c7d383` changes execution status reporting and file publication. Six
ordinary Docker checks passed against the same image. The four fixed repair
controls each exited 4 before collecting a public test, and a separate
successful text export returned an ID rejected by A's contract. Fifty offline
interface, fixture and reporting cases passed. Week 2 RFT-05 remains open,
with no runnable A workspace or B Reviewer for the Week 3 paired pilot. The
[PR 18 record](week-02.md#november-22-historical-candidate-c-pr-18) contains
the exact scope and evidence.

## Earlier November 22 check on develop

The [November 22 record](continuation-check-2026-11-22.md) supersedes the earlier
owner inventory. C advanced to `49b068a` and was merged by the team into develop
`f546dbf`. A and B are unchanged. An isolated three-way combination with D
`9d98570` passed 1201 offline tests (11 skips, 12 Docker deselections), and all
12 implemented real Docker cases passed separately. One CI file conflict was
resolved only in that snapshot; no real branch was merged.

The subsequent [Week 2 check](week-02.md) passed 64 offline integration and
team-interface cases on the same source pins. The [Week 3 report](week-03.md)
records the current D root-accounting changes and all four unexecuted fixture
and mode combinations. The workspace demo still exits before dispatch.

D then exercised the actual public checks for both fixed fixtures using C's
broker, the pinned Docker image and D's observation adapter. The expanded
recorder passed 16 cases, including all four controls. The correct solutions
exited 0 and the incorrect solutions exited 1. The [Week 2 record](week-02.md)
contains the per-fixture measurements and raw output locations. PR heads
inspected through PR 17 supplied no workspace entry point, bridge or scheduler.

The remaining runtime gates are still incomplete. Real probes also reproduce a
payload-writable completion signal that falsely reports success, and exported
artifact IDs that A/D reject. Those findings prevent treating passing component
checks as trusted sandbox or end-to-end acceptance. The new report and evidence
remain local and unpublished.

## Earlier continuation check: 2026-11-21

The [new continuation record](continuation-check-2026-11-21.md) supersedes the
dependency inventory below. C now supplies a Docker executor and file/Python
tools at `bd64dfe`, and develop `d5a4bfd` includes B's integration. Against C plus
the recorded D overlay, all 166 D component tests passed. The subsequent Docker
evidence/CI addition passed 175 D component tests. The unmodified real
sandbox suite failed 7 tests and passed only its cleanup check. Further probes
reproduced input/output lifecycle and artifact-ID compatibility failures. A's
workspace/runtime host and B's Reviewer/rework remain missing. Full RFT-05 and
Week 2/3 completion are still unaccepted. All work and evidence remain local.

## Historical audit: 2026-11-17

Date: 2026-11-17. Owner: Member D. Overall result: incomplete and dependency-blocked.
The user approved v1.3 and requested local-only changes. No branch was merged,
committed or pushed. PyCharm was not operated.

## Authoritative inputs

The approved card and Raft amendment are pinned at B
`1b458e4b1a9b03c98d9a8162f63e2919caf5d7b2`. A fresh fetch after the report work
confirmed A `3009ff3`, B `1b458e4`, C `023ed14`, develop `9832a71` and D
`af5e3ef` are unchanged from the preceding owner-interface checks.

A's tree still contains no workspace service/API or runtime scheduler. C's
sandbox tree contains only `__init__.py` and `policy.py`, not a container executor.
B's runner explicitly defers Reviewer execution, and no Reviewer/rework runtime
or notes implementation is present. The approved card requires the small view
to follow passed RFT-05 backend execution; a mocked page would not satisfy it.

## Requirement-by-requirement result

| Gate | Evidence inspected | Completion result / missing evidence |
| --- | --- | --- |
| RFT-01: frozen baseline and original behavior | Git status preserves tracked v1 source/tests/Week 1 files; 538 source records verified; 638 D offline cases pass | Component preservation verified; required actual one-child runtime gate still missing |
| RFT-02: persistent teammate, fresh sessions | B's 82-test review run includes two assignments with isolated sessions/providers; D copies real B attribution | Partial: A's persistent teammate/claim/binding and restart behavior unavailable |
| RFT-03: authenticated shared thread | B context-denial tests and zero-request denial trace | Partial: no actual two-human API, forged-sender or ordinary-chat-without-Run flow |
| RFT-04: atomic claim and deduplicated intake | No workspace host implementation in A | Not run: simultaneous claims, duplicate submission and budget preservation |
| RFT-05: real root/Coder/broker/Docker path | Eight B-to-D and six C-to-D cases; actual checked-in fixture subprocesses in C tests | Not run end to end: no A scheduler or C Docker executor; no actual event-to-view projection |
| RFT-06: candidate-bound Reviewer and bounded rework | New fixed-pipeline report validates stages, candidates, evidence and one rework pair | Component only: B Reviewer/rework execution and trusted final runtime verdict unavailable |
| RFT-07: human correction at a recorded revision | Report rejects stale final input and preserves older rework receipts | Component only: no actual bridge acknowledgment/publication/control flow |
| RFT-08: confirmed notes, restart and private scope | Reporter freezes fixed/empty note hashes | Not run: B notes persistence, retrieval, withdrawal and cross-teammate denial |
| RFT-09: recover bridge/runtime crashes | Reports retain failures and failed-request charges | Not run: no actual workspace bridge/runtime crash recovery implementation |
| RFT-10: cancel wins, containers stop and cleanup is visible | B timeout/cancel request observation reaches D | Partial: no actual container termination, cleanup acknowledgment or replacement-work control |
| RFT-11: UI/CLI persisted equivalence and reconnect | No A API or passed RFT-05 backend | Not run: view intentionally awaits its required backend gate; no browser capture or executable UI claimed |
| RFT-12: complete paired pilot evidence and separate provenance | Fixed single/Coder-Reviewer reporter; complete stage attribution/overhead, unknown usage and raw-reference checks | Reporter component pass; actual paired runs and real-provider/sandbox evidence absent |

The required `python -m macp.workspace demo --provider fake` entry point does not
exist in the inspected owner tree. The B-only `coder_demo` remains a different,
explicitly scripted component replay. The required real sandbox suite and visible
browser-to-host flow have not run. No skipped or zero-selected test is a passed
required gate. No remote CI has run for the local D changes.

## Verified local deliveries

- Fixed fixture scoring, failure-preserving run summaries, integrity-checked
  exports, C tool-result normalization and their regression tests.
- B workspace/revision/request trace adaptation with partial coverage explicitly
  distinguished from complete root usage or accepted task execution.
- Generic and v1.3 fixed-pipeline reports, frozen notes/configuration, current
  input/candidate checks, stage/retry/tool/model overhead and raw evidence refs.
- A source-hashed D acceptance recorder and CI steps for component evidence and,
  when B/C are integrated, their interface tests and evidence upload.
- English Week 2/3 histories, interface records and the pipeline host contract.

Final current D verification: **166 component cases** passed in 18.00 seconds;
**638 complete offline cases** passed in 136.05 seconds, with no failures or skips.
Ruff and artifact checks passed. All 45 recorded source hashes still match.

Current source evidence:

- `.macp/d-evidence/d-components-1e0f15b2d25d441f909fe0f16192d97c/`
- `.macp/d-evidence/pipeline-final-aadaac8dea4e4261b6f0ffd30afc7557/`

Earlier integrated source evidence: 14 interface scenarios passed; the complete
B/C plus earlier D snapshot passed 972 tests with 9 Windows-specific skips.
That record remains attributable to
`.macp/team-check-b-1b458e4-cf9fcdd4a8894d45862354054590cfd5/`, not to the later
pipeline implementation. B's separate tool-output-preview review finding remains
open in the inspected code and is not concealed by passing D trace tests.

## Conditions for resuming remaining D acceptance

1. A supplies the runnable single-host workspace/runtime, authenticated commands
   and event DTOs/cursor API, durable claim/intake/binding/usage/outcome records,
   publication checks and recovery/cancellation entry points.
2. B fixes or agrees the reviewed tool-output preview interface and supplies the
   actual Reviewer/rework/input-revision/notes adapters and complete request
   observations. The reporting tests are not a substitute for those executions.
3. C supplies the implemented Docker tool executor, immutable candidate export,
   resource/network/path controls, timeout/cancellation/cleanup and real tests.
4. Run and retain RFT-05, then implement D's small view against A's actual API;
   verify browser/CLI equivalence, reconnect, corrections, cancellation and
   candidate-bound human delivery review.
5. Execute the paired fixed-fixture pilot under the same verified configuration
   and root budget, with explicitly approved live-provider configuration for any
   real-model performance claim. Record every failure and missing measurement.

The same owner-runtime dependency has remained absent across successive checks.
The independently executable D reporting, trace, test and CI preparation is
finished for this local increment. Completing the full goal now requires owner
implementation/external-state changes; it must not be marked complete.
