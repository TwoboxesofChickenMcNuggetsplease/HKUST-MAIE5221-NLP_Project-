# Week 2-3 v1.3 Completion Audit

## Publication scope: 2026-11-21

The user authorized committing and pushing the completed D code, tests,
documentation and CI configuration to branch D, without merging into develop.
This publication does not claim complete Week 2/3 runtime acceptance. Local-only
statements in the histories below describe the state when each check was captured.
Raw `.macp/` evidence remains local; the checked-in records retain results,
source identifiers and reproduction instructions. Remote CI must be assessed
separately against the published commit.

## Latest continuation check: 2026-11-21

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
