# Week 3 Member B: Review and continuity adapters

Date: 2026-11-20 (America/New_York). Owner: Member B. Local baseline:
`1b458e4` on branch `B`. This is an additive offline component delivery, not the
combined Week 3 release record. The Week 1 and Week 2 records and frozen source,
fixtures, contracts, policy, migrations, and existing CLI are unchanged.

## Delivered and observed

| Gate / contribution | Offline evidence | Not established by these checks |
| --- | --- | --- |
| RFT-06: review and bounded rework | The fixed inclusive-sum flow binds an admitted Reviewer target, a hashed patch and the exact checks. Review exposes a report-only scope. A request for changes feeds bounded findings to a fresh Coder and permits one new Coder/Reviewer pair. The replay uses 14 unique requests/reservations across four child sessions and one fake root ledger. Missing, failing, tampered or stale evidence cannot yield a completed synthesis. | Real tool observations, production dispatch/root budget reconciliation, independent evaluation and human delivery acceptance. |
| RFT-07: next-turn human correction | The runner records the projected input revision and newly included message hashes for observed requests. A mid-request clarification discards the old proposal but retains its charge. Wrong recipients, agent-authored corrections, unapproved references, and missing or oversized input fail closed. | Authenticated workspace API, production thread/receipt storage and final candidate delivery checks. |
| RFT-08: confirmed notes | A note is keyed by workspace and stable teammate, with confirmation source, per-note version and snapshot hash. SQLite versions survive reopening in a fresh session. A separate teammate cannot read the snapshot; an authorized withdrawal only removes it from future projections. | Production membership and sandbox review for the host's chosen database location and callbacks. |
| Retry accounting | Invalid JSON produces one separately admitted correction. The integration test saves the failed receipt, reconstructs the runner, requires a new request and reservation, and rejects another correction after the second failure. Explicitly classified transient transport failures can get one separately charged retry; cancellation, authority failures and opaque provider errors do not. | A live or automatic retry loop. Unknown usage stays null. |

## Host integration

- Use `WorkspaceTurnRunner` through `WorkspaceTurnHost` for these flows. It
  composes the existing EvoAgentX Action once per turn with a fresh authorized
  projection. The legacy Coder runner and its Week 2 replay remain unchanged.
- Before admitting a Reviewer turn, bind both children to the same run and
  store the validated Coder `submit_handoff`, assembled `HandoffResult`,
  candidate snapshot, and required check IDs as `ReviewEvidence`. The candidate
  resolver must supply the complete UTF-8 patch (up to the v1 preview limit of
  1,024 characters); a Reviewer sees only that artifact, up to eight matching
  check summaries, eligible human clarifications, and its own confirmed notes.
  No Coder transcript, mutable workspace, raw streams or tool capabilities are
  transferred. Revalidate the current candidate and input revision in storage.
- `ReviewPlan.with_revision` returns an updated plan; persist it under the same
  work item before admitting the new pair. Pass the persisted `RevisionPair` to
  the new Coder runner so it receives only the review's bounded findings. The
  host must serialize competing transitions and supply the original root
  budget/deadline. `synthesize_report` cites the evidence but is advisory only.
- `load_thread_inputs` returns the current revision and selected authorized
  messages, including each pending correction after the given receipt cursor.
  Keep the original assignment binding on restart and restore its turn history.
  The runner does not truncate new corrections silently. The count limit is eight
  pending messages of up to 512 characters each. The whole required projection
  must also fit the encoded context and Action prompt budgets.
- Before any request, the host must persist and verify admission and a reservation
  on the original root ledger. The request/result callback validates current
  authority, candidate release, input revision and retry lineage; verify again
  at dispatch. Persist each `TurnReceipt` before accepting a proposal or admitting
  a follow-up. Keep full messages, check observations and request traces on the
  host. Local history and deadlines do not replace durable scheduling, generation
  fences or crash reconciliation.
- Put `TeammateNotes` in a host-owned SQLite file outside every worker workspace.
  Authenticate confirmation of the exact note text and source message, and check
  current membership and teammate scope in the supplied callbacks. Notes and
  correction bodies remain task data, not permissions or verdicts.

## Reproduction

Use the existing Windows Python 3.11 environment. No credentials are required.

```cmd
python -m pytest -q tests/macp/integration/test_handoff_review.py tests/macp/unit/test_retry_policy.py tests/macp/unit/test_teammate_notes.py tests/macp/integration/test_workspace_corrections.py
python -m pytest -q
python -m ruff check src/macp tests/macp scripts
python scripts/check_english.py
python scripts/check_project_artifacts.py
python scripts/check_week02_b_baseline.py --sync-record docs/acceptance/week-02-member-b-develop-sync.json
```

### Verification results

Windows, Python 3.11.15, Pydantic 2.14.3, pytest 9.2.0, and Ruff 0.17.4.
Package-index access was disabled for the full regression. Evidence is retained
locally under the ignored `.macp/week-03-member-b/` directory.

| Check | Observed result | Local evidence |
| --- | --- | --- |
| Focused Week 3 suite | **39 passed** in 5.24 seconds | `focused.log`, `focused.xml` |
| Complete MACP offline suite | **897 passed, 9 skipped** in 205.69 seconds; no failures. Seven skips require Windows symlink privileges and two depend on Windows device stat behavior. | `full.log`, `full.xml` |
| Review/rework and separate retry request trace | Three scenarios passed; observed fake request IDs, statuses, durations and attempt counts are recorded. The test cases are independent ledger instances, not one aggregated run. | `attempt-trace.log` |
| Static and baseline checks | Ruff, English/artifact/provenance validation, and synchronized Week 2 entry snapshot checks passed. The 503 original paths and 62 frozen v1 files are preserved. | `static.log` |
| Imported `tests/src/agents/test_agent.py::TestAgentAsyncExecution` | Attempted, but could not collect without optional `litellm` (exit 4). The focused suite exercises the same imported Agent/Action through the fake adapter. | `imported-agent.log`, `imported-agent.xml` |

DeepSeek/HKGAI live and real Docker verification were **not run**; the adapter
here remains fake-only. No production tool, external provider, or sandbox claim
is made.

## PR #22 review follow-up (2026-11-23)

- The review of `a6f5a76` identified a context overflow after saving four
  full-length Chinese notes. Before the fix, the new CJK, supplementary Unicode,
  and exact-capacity cases failed with `context_limit_exceeded`; the ASCII control
  passed. The runner now fits a prefix of complete notes in stable note-ID order
  using the existing 12,000-byte serialized context check, including JSON
  escaping. `omitted_count` marks a partial projection when the note envelope
  fits; if the envelope itself cannot fit, only required data is sent. Saved
  notes, snapshot hashes and versions, and required corrections and review
  evidence are unchanged. The receipt identifies the full authorized snapshot,
  not the subset sent to the model.
- The local merge of `develop` at `a6ce2a6` keeps `sandbox_executor`,
  `labelled_containers`, and `week03_host`. The original baseline command is
  specific to the earlier base: it rejects the new upstream CI workflow digest.
  The [cumulative sync record](week-03-member-b-develop-sync.json) records that
  exact upstream change without replacing the original records or frozen hashes.

Local Windows/Python 3.11.15 verification used the commands above against the
merged base with package-index access disabled. The follow-up evidence is under
`.macp/week-03-member-b/pr22-review-20261123/`.

| Check | Observed follow-up result | Local evidence |
| --- | --- | --- |
| Focused Week 3 suite | 43 passed in 29.18 seconds, including all four new cases | `focused.log`, `focused.xml` |
| `python -m pytest -q tests/team_integration` | 14 passed in 4.46 seconds | `team.log`, `team.xml` |
| Full offline suite | 2,155 passed, 17 skipped, 46 deselected in 733.32 seconds; no failures. Skips cover Chrome, running-cancel opt-in, and platform capabilities. Four JUnit property warnings were retained. | `full.log`, `full.xml` |
| `python scripts/check_evaluation.py` | 187 passed. An initial run with a longer custom output path failed writing `complete.json`; the rerun used the default CI path and passed. | `evaluation.log`, `evaluation-ci-path.log`, `.macp/d-evidence/d-components-8c4e7769061b45698dcf4eccb17ace36/` |
| Fixture registration, Ruff, English text, artifact and baseline checks | All three fixtures registered; static checks passed. The cumulative sync check verified 503 original files and unchanged frozen v1 files. | `fixture-registration.log`, `static.log`, `baseline-current.log` |

Use the follow-up record when repeating the baseline verification on this base:

```cmd
python scripts/check_week02_b_baseline.py --sync-record docs/acceptance/week-03-member-b-develop-sync.json
```

Real Docker, Chrome, live providers, and GitHub CI on the updated branch were
not run in this local follow-up.

## PR #22 follow-up: correction encoding and note receipts (2026-11-23)

The [follow-up review of `d021d82`][pr22-follow-up] against `develop` at `a6ce2a6`
raised a remaining RFT-07 issue and a separate RFT-08 evidence request.

- **RFT-07:** The Week 3 path now serializes the inner context JSON using UTF-8
  before measuring the existing 12,000-byte context cap. Three consecutive
  confirmed corrections of 512 CJK characters each, without a note store,
  produced a 6,165-byte context and a 27,924-byte Action prompt. One fake request
  included all three bodies, and the receipt recorded all three source hashes
  and the final revision. The frozen Week 2 projector and Action are unchanged.
  The Action's separate 32,768-byte prompt cap still applies: six such messages
  fit the context but exceeded the full prompt (`prompt_limit_exceeded`), and
  eight exceeded the context (`context_limit_exceeded`). Neither rejection sent
  a request, advanced the receipt history, or silently dropped a correction.
- **RFT-08:** The stored note snapshot version and hash still identify the full
  authorized snapshot. `TurnReceipt.included_notes` now records only the IDs
  and versions present in the attempted request. An empty list means the request
  contained no note entries; null means no request was attempted or the receipt
  predates this evidence. Optional notes are omitted whole and in stable order
  when necessary to fit **both** byte budgets, including when even the note
  envelope cannot fit. SQLite history and snapshot hashes are unchanged.
- **Earlier review:** The note-overflow regressions still require the next
  turn to succeed with all required data, and all three integration fixtures
  remain registered. These checks do not change RFT-06 review or rework rules.

Local Windows/Python 3.11.15 evidence is under
`.macp/week-03-member-b/pr22-follow-up-20261123/`. Verification was offline with
package-index access disabled.

| Check | Observed result | Local evidence |
| --- | --- | --- |
| Regressions before the fix | 2 passed and 9 failed, including both CJK correction reproductions and the missing note receipt evidence. The ASCII correction control and oversized-context rejection already passed. | `before.log`, `before.xml` |
| Initial UTF-8 projection | 46 passed and 3 failed at the frozen Action prompt cap. The final implementation preflights that cap as well as the context cap, dropping only optional notes. | `focused-first-pass.log`, `focused-first-pass.xml` |
| Exact reproduction and byte-limit diagnostics | One request and three acknowledgements for the three-message case. No requests or receipts for the six- and eight-message cases. | `context-sizes.log` |
| Focused Week 3 suites | 51 passed in 4.30 seconds. | `focused.log`, `focused.xml` |
| Full offline suite | 2,163 passed, 17 skipped, and 46 deselected in 842.87 seconds, with no failures. Four JUnit property warnings were retained. | `full.log`, `full.xml` |
| Team integration | 14 passed in 4.21 seconds. | `team.log`, `team.xml` |
| Frozen context, Action, and single-turn runner | 104 tests passed in 1.74 seconds. | `week02.log`, `week02.xml` |
| Static and pinned baseline checks | Ruff, English text, distribution configuration checks, and `git diff --check` passed. The cumulative sync check verified all 503 original files and frozen v1 files. | `static.log` |
| Fixture registration | `sandbox_executor`, `labelled_containers`, and `week03_host` were available. | `fixtures.log` |

The offline adapter checks do not establish production host admission or final
acceptance of RFT-06/07/08. Real Docker, Chrome, DeepSeek/HKGAI, and GitHub CI
were not run for these local changes.

[pr22-follow-up]: https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/pull/22#issuecomment-7082777647
