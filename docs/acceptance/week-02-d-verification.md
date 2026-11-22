# Member D Week 2 verification after A's merge

**RFT-05 passed on A's original retained run.** A recorded the real Docker
repair and 15 required isolation checks, then reopened that same run in
Chrome on the owning machine. D verified the returned receipt, all 22 field
comparisons and both masked screenshots. [A's backend record](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/blob/bcdec7b9a781cab0bb7d800e72b9a18ceb1172d5/docs/acceptance/week-02-member-a.md#L83)

The D handoff uses a worktree based directly on develop merge `bcdec7b`.
Use the [startup and browser verification commands](workspace-view-handoff.md)
on A's host. The original-run script checks the supplied IDs before it opens
the browser. Each attempt writes a new `result.md` and a `fields.md`. A
successful run additionally records masked screenshots for both members
and a trace from the authenticated projections. A missing prerequisite,
skipped test or discrepancy cannot produce a pass.

## Owner-host browser receipt

A recorded PASS at 2026-11-22 08:53:44.546071 UTC on page commit
`56ec25a0f67cacf7495f080eecefbdc872b9e0c6`, included in D commit
`8bd5649`. Both views show the same work item and event cursor 22. The
owner sees the patch and distinct Coder and root checks. The ordinary
member sees the shared result and a private-evidence denial. The field
values below matched the expected column in all 22 rows. D also compared
the fixed identifiers and Docker image with A's recorded backend values.

| Rendered field | Matched value on A's original run |
| --- | --- |
| Work item | `workitem_214c1c72ab6149dfae5bb940e6f670dc` |
| Execution | `succeeded` |
| Delivery | `in_progress` |
| Run | `run_7032ef0e7d2a43938dc77f255ad312a8` |
| Run status | `succeeded` |
| Human acceptance | `No` |
| Candidate | `snapshot_c19fdcbe58b446fd94399e65c8bfe514` |
| Candidate hash | `eedb8c5e07b077cb0efbd7f6d224c7afdd4af71dbf20cf53d3cf86142288fdbf` |
| Patch | `artifact_e248369f21ef4d988c261bd9613689ca` |
| Patch hash | `46cb3b3694110ce2a2c6c8b8eade0b33f6e51d2eea29df45f97a1fb7cf2b02ff` |
| Coder check | `operation_c452795ff07e6faf98e9553c7973aeeb3b55204716408d101cd5c6998b8fb3d6` |
| Root check | `operation_d458d67a4ae334551b452bd166cb064ef7b61e499785dfc502e1cc8cde8ebe06` |
| Coder exit | `0` |
| Root exit | `0` |
| Coder image | `sha256:2e46f2e0f1e74d8bf85b1dbb11b55ba00a0656556f8ed736ca281eccd98583f5` |
| Root image | `sha256:2e46f2e0f1e74d8bf85b1dbb11b55ba00a0656556f8ed736ca281eccd98583f5` |
| Shared runtime_coding_stage | `accepted` |
| Shared runtime_coding_stage backend | `docker` |
| Shared runtime_root_validation | `accepted` |
| Shared runtime_root_validation backend | `docker` |
| Member shared delivery | `in_progress` |
| Member private detail | `Evidence is private.` |

A supplied `result.md`, `fields.md` and two masked PNGs in
`RFT-05-A-original-run-view.zip`. The archive SHA-256 is
`b388defd723427865ada5bc6d6b37465e7cefa2d35647aac0ca62ccf909afda7`.
D reviewed the [owner screenshot](../../.macp/a-original-rft05-b388defd/owner-view.png)
and [member screenshot](../../.macp/a-original-rft05-b388defd/member-view.png)
and preserved both with the [returned field table](../../.macp/a-original-rft05-b388defd/fields.md)
and [owner-host result](../../.macp/a-original-rft05-b388defd/result.md) locally.
A ran the browser check on its original database. D reviewed that handoff
without executing a new demo. Reproduction uses the [existing-state instructions](workspace-view-handoff.md).

## Week 2 card coverage

| D requirement | Observed result |
| --- | --- |
| Thread, two teammates, authenticated sender and task list | Real Chrome sessions for two distinct members rendered the same conversation, Coder and Reviewer roster and shared task. A chat-only thread admitted zero tasks. The selected task uses `/v1/item`, the shared feed polls `/v1/events` by cursor and protected checks use `/v1/evidence`. |
| Identity, execution, typed failure and delivery | In D's retained run the owner saw `succeeded`, delivery `in_progress` and human acceptance `No`. A separate deadline failure showed `run_deadline_expired`; explicit cancellation showed acknowledged cleanup. The browser checks compare the displayed values to the CLI. |
| Same-run artifacts and checks | D's local repair produced candidate SHA-256 `eedb8c5e07b077cb0efbd7f6d224c7afdd4af71dbf20cf53d3cf86142288fdbf` and patch SHA-256 `46cb3b3694110ce2a2c6c8b8eade0b33f6e51d2eea29df45f97a1fb7cf2b02ff`. The owner saw separate Coder and root operations on the same candidate. The other member saw shared activity and received HTTP 403 for private details. |
| Reconnect and user input | The browser loaded 102 messages across pages, went offline, and caught up to 103 after a second member posted. The control-like text remained ordinary discussion. |
| Trace and scoring | D's host trace keeps workspace, thread, work item, claim/input revisions, v1 task, attempt, agent, session and check references. In the local six-request scripted run, submission to the root-validation event took 6.478586 s. Docker check durations were 2,015 ms and 1,243 ms. Provider tokens and costs remain unavailable. D's worker trace tests cover failed requests and prevent duplicate counting. The browser consumes the trusted verdict. |
| Duplicate submission and authorization | The integrated test suites passed replay of messages, duplicate submissions and claims, two concurrent authenticated claims for one run, rejection of forged senders, and denied binding/dispatch after membership revocation. |
| Failure cases | The integrated suite passed the provider, unknown-tool, invalid-handoff and failed-test cases. A claimed success with failing public tests was rejected; missing check evidence remained inconclusive. |
| Fixtures | The two-fixture manifest SHA-256 was `72eca3ef433c6594e48732a525c61af5a3479e48d06df9de15e3333fc85b731f`. Public test SHA-256 was `e69bbbf478e4033256cca0a61f33813488659ee2eb2310d6d42f9dd1e08f3efc` for inclusive-sum and `fb1dce3cd738a080a2b789f0fecaef9945ed3fd350431fe3591a6473d9095ece` for display-name. |

## Reproduction and evidence

- D's independent run: `run_00aa2d4eda0b4a42b6cb53bf23887eef`; work item:
  `workitem_e3d436519fce4068853bf1a83a094017`. D reopened this preserved state.
  An ID or content-hash match on that run cannot establish a browser result on A's original state.
- Integrated source: A `a9d5f1f` (identical tracked tree to develop `bcdec7b`),
  B `1b458e4`, C `964fc54`, D `9d98570` and local D changes.
  `python -m pytest -q tests/macp/integration`: 430 passed; 43 sandbox cases
  deselected by the default marker. `python -m pytest -q tests/macp`: 2,067
  passed, 16 skipped, 43 deselected. The skips include three opt-in browser
  tests, exercised separately, and 13 platform-specific cases.
- Separate local admission smoke: `python -m macp.workspace demo --provider fake`
  exited 0 on a disposable DB with one fake request, zero tools and
  `waiting_for_human`. A sandboxed invocation stalled and was stopped; the native
  run supplied this result. Original RFT-05 verification uses existing state only.
- D's verification machine stores the evidence under `.macp/w23-release-mwrjs2v2/`:
  `week2-integration.xml`, `offline.xml`, `admission-host.stdout`,
  `published-ci.txt`, and the browser run output. The complete browser comparison
  covers displayed fields, timestamps, masked owner/member screenshots, visible
  failure and cancellation. The Week 3 paired pilot still needs upstream Reviewer
  and human-review contracts.
- Published CI before this local handoff: develop `bcdec7b` passed its two base
  checks; D `9d98570` passed its two base checks and Docker job. This local
  handoff has a separate local test record. [Develop CI](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/actions/runs/45000439826)
  and [D CI](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/actions/runs/44975731158).
