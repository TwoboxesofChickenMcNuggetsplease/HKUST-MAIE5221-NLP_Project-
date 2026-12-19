# Week 2 Member B: Workspace worker adapters

Date: 2026-11-14 (America/New_York). Owner: Member B. Branch: `B`.
Status: offline component delivery; complete team RFT-02/RFT-05 acceptance is
pending A/C/D integration. This record supplements, and does not replace,
the [Week 1 acceptance history](week-01.md).

## Authority and baseline

The latest local authority is the November 12
[v1.3 team card](../team_execution_and_acceptance.md) and
[Raft Week 2/3 amendment](../raft_collaboration_weeks_02_03.md), together with
the [implementation plan](../multi_agent_collaborative_platform_implementation_plan_v1.1.md).
The current branch and prior owner record identify this checkout as Member B.

Entry commit: `ea923cdecb53d5a35d8eb4d0c0ad2cd9772709b0`.
The entry tree already contained edits to the implementation plan, team card and
upstream source ledger, plus the untracked Raft amendment. Those inputs are
preserved byte for byte. The [baseline manifest](week-02-member-b-baseline.json)
records 503 existing tracked-file hashes as a content digest, 62 explicit frozen
v1 file hashes, and the four local guidance/source-ledger hashes. The complete
entry snapshot is retained locally in `.macp/week-02-member-b/baseline.json`.

## Delivered work

| Member B Week 2 commitment | Observed implementation | Evidence |
| --- | --- | --- |
| Teammate/profile mapping | Coder and Reviewer registrations; consistent admitted v1 binding; no role-based grant; fresh private worker per session | `test_teammate_bindings.py` |
| Authorized thread context | Host resolvers; objective, acceptance criteria and input revision; v1 message links; full-message hash receipts; bounded previews | `test_workspace_context.py` |
| Single-turn runner | Frozen EvoAgentX Action composed in a new module; one logical request; host authorization before/after; typed failure, duplicate/concurrent denial, cancellation and timeout accounting | `test_single_turn_runner.py` |
| Evidence-linked handoff | Host candidate hashes, base snapshot, changed files, required checks and ended attempt; model supplies narrative only | `test_handoff_assembly.py` |
| Legal Coder fixture transcript | Six v1 decisions for `inclusive-sum`, three explicitly simulated tools, valid publication/handoff/report references | `test_fake_provider_run.py`, `tests/data/workspace/coder_inclusive_sum.json` |
| Owner evidence and integration handoff | This record, pinned baseline, reproducible demo, resolver/authorizer protocols and integration sequence | [ADR 0002](../adr/0002-additive-workspace-worker.md) |

No existing implementation, test, fixture, migration, policy, dependency or CLI
file is edited by this increment. No upstream source adaptation is required.
Only new files are added. Registry state is local; A owns durable teammate and
assignment persistence. Reviewer execution and notes retain their Week 3 scope.

## Verification environment

Windows; Python 3.11.15 in the existing `.venv-b` environment; Pydantic 2.14.3;
pytest 9.2.0; Ruff 0.17.4. The Anaconda base `python` is 3.13.5, so verification
used the existing supported environment. No dependency or interpreter installation
was needed. Reproduction commands below use `python` after activating Python 3.11.

## Verification results

The final complete offline suite passed **667 cases in 212.96 seconds**, with
zero failures and zero skips. This includes the retained Week 1 tests, new
extension tests, wheel/source-archive checks and isolated installed-wheel checks.
The final focused extension suite passed **73 cases in 3.94 seconds**. The team
card's exact three-file command passed **38 cases in 1.71 seconds**. The earlier
full suite passed 666 in 199.58 seconds before the final audit added one case;
that earlier result is retained separately.

| Final check | Exit | Observation / raw evidence |
| --- | --- | --- |
| `python -m pytest -q` | 0 | 667 passed, zero skips; `.macp/week-02-member-b/full-final.log` and `full-final.xml` |
| Five-file focused extension suite | 0 | 73 passed, zero skips; `focused-audit.xml` |
| Exact three-file team-card command | 0 | 38 passed; `card-command.log` and `card-command.xml` |
| `python -m ruff check src/macp tests/macp scripts` | 0 | All checks passed |
| `python scripts/check_english.py` | 0 | 519 English text files verified |
| `python scripts/check_project_artifacts.py` | 0 | 538 source records and 519 English text files verified |
| `python scripts/check_week02_b_baseline.py` | 0 | 503 original files and all frozen/local-guidance hashes preserved |
| `git diff --check` | 0 | No tracked whitespace errors; added-file whitespace checked separately |
| Existing help and worker demo | 0 each | Original CLI available; original demo still makes one fake request |

Final regression command/exit/timing is stored in `full-final-result.json`;
static-check outputs are in `final-static-checks.json`. Authored-file SHA-256
values are retained locally in `delivery-files.json` alongside the entry snapshot.
The commands below omit only evidence-output arguments for readability.

```cmd
python -m pytest -q tests/macp/unit/test_teammate_bindings.py tests/macp/unit/test_workspace_context.py tests/macp/integration/test_fake_provider_run.py
python -m pytest -q tests/macp/unit/test_single_turn_runner.py tests/macp/unit/test_handoff_assembly.py
python -m pytest -q
python -m ruff check src/macp tests/macp scripts
python scripts/check_english.py
python scripts/check_project_artifacts.py
python scripts/check_week02_b_baseline.py
```

Initial development failures are retained: the first lint run found six import/
UTC-style findings; automatic formatting of only new files corrected them. The
first focused pytest run selected 62 tests: 61 passed and one failed because the
test modified an immutable thread input after constructing its worker. The
frozen Action correctly rejected the resulting assignment mismatch. The test
now constructs each private message before worker creation. Additional timeout,
backend-error and omitted-history cases brought the focused count to 72. The
final audit rejects a fake runner bound to a live-provider Run, records the
actual rejected fake response rather than the valid template, and exports
transcript/context versions and the transcript hash. Its focused run passed 73.
Raw JUnit evidence: `.macp/week-02-member-b/focused-initial.xml` and
`focused-final.xml`, followed by `focused-audit.xml`. These development failures
are not counted as passing runs. The first full regression, exact team-card
command, checks and old CLI/demo have logs and exit codes in
`.macp/week-02-member-b/verification-results.json`.

## Deterministic transcript and raw evidence

```cmd
python -m macp.workspace.coder_demo --output .macp/week-02-member-b/coder-valid.json
python -m macp.workspace.coder_demo --case invalid_decision
python -m macp.workspace.coder_demo --case provider_error
python -m macp.workspace.coder_demo --case denied_context
python -m macp.workspace.coder_demo --case stale_result
python -m macp.workspace.coder_demo --case missing_evidence
python -m macp.workspace.coder_demo --case failing_check
```

Valid assembly exits 0; rejected cases exit 2. The failing-check case exits 0
because it assembles the observed failed check; the independent frozen evaluator
rejects it in the integration test. Assembly is not delivery acceptance.

The demo exports every request identity, attempt count, timing, prompt/schema/
profile versions, input/claim revisions, original-message hash, base/candidate
snapshot, candidate artifact hash and check operation ID. Unknown tokens and cost
remain null. Full synthetic messages, observations, prompts and scripted provider
responses are retained under `raw_evidence`, outside bounded prompt previews.
Runtime evidence stays in ignored `.macp/`; the fixed credential-free transcript
is the only checked-in response fixture.

| Identifier / pin | Value |
| --- | --- |
| Teammate | `teammate_coder` |
| Work item / input / claim revision | `workitem_1` / `1` / `1` |
| Root Run | `run_0000000000004000800000000000000a` |
| Coder Task / Session / Agent suffix | `0000000000004000800000000000000c` |
| Coder Attempt | `attempt_0000000000004000800000000000000c` |
| Baseline source SHA-256 | `48a4d15b1fddd2409c6dc9f1ad1d021d7965397248ef39b2f6ef41facf760c35` |
| Correct candidate snapshot SHA-256 | `c5315915273df46530b3dc94cf8b69ea975831f99ebf0e834472946226604c3c` |
| Patch artifact SHA-256 | `46cb3b3694110ce2a2c6c8b8eade0b33f6e51d2eea29df45f97a1fb7cf2b02ff` |
| Scripted check | `operation_4b67d342c39b77eb155afb9707f7077c3c4447d7798e6dc301ab6989e557bab4` |
| Fixture manifest SHA-256 | `72eca3ef433c6594e48732a525c61af5a3479e48d06df9de15e3333fc85b731f` |
| Coder transcript SHA-256 | `6848d1159c1702505c001fd3bcd9c206e08982c24d6125de55b3718c5ea42c03` |
| Final replay request range | `request_000000000000400080000000000004b1` through `request_000000000000400080000000000004b6` |

All seven module-command cases were actually executed. Valid and failing-check
assemblies exited 0; invalid decision, provider error, denied context, stale
result and missing evidence exited 2 as expected. The valid case made six fake
requests and simulated three tools; the invalid/provider/stale cases made one
request each, denied context made zero, and missing/failing evidence made six.
Every case executed zero real tools. Raw reports are
`.macp/week-02-member-b/coder-<case>-final.json`; `demo-results.json` records
observed and expected exits. A failing check is preserved and independently
rejected by the integration scoring assertion.

## RFT coverage and unresolved integration

| Gate | B's observed result | Remaining owner dependency |
| --- | --- | --- |
| RFT-01 | Baseline verification covers the 503 entry files, frozen v1 contracts/tests and Week 1 history | A still owns the full team baseline/one-child execution gate |
| RFT-02 | Offline adapter proves one teammate across two work items with distinct sessions, agents, grants, providers, request identities and private prompt contents | A's persisted teammate/claim/execution binding and restart integration are not run |
| RFT-05 | Legal fake Coder transcript and check-linked handoff; denied/stale/invalid/missing/failing evidence tests | Real coordinator dispatch, C's broker/Docker jobs, durable scoring and D's thread/task projection are not run |

The locally available `origin/C` ref `dfcd36e` contains registry/broker/result
interfaces and path policy. They are not integrated into branch B. Its displayed
registry uses JSON Schema definitions and its result has a separate shape;
integration still needs closed immutable `ModelProposal` argument classes and
conversion from actually observed results into the frozen v1 evidence contracts.
The demo schemas and observations do not silently replace that owner input.
No branch was merged and no frozen interface was loosened to accommodate it.

The inspected owner notes are `origin/C:docs/acceptance/tool_layer_interfaces.md`
and `origin/C:docs/acceptance/week-01-member-c.md`. The latter is dated November
13 and explicitly records no implemented container launch, lifecycle, cleanup,
timeout enforcement or snapshot export. Its example tool is named `file.read`;
the scripted B fixture uses `fs.read` only as a demo registration. Final tool
names and closed argument models must be supplied together at integration.
The earlier C note's suggestion that B invoke `broker.dispatch` directly is
superseded by the current team boundary: B returns a proposal, A persists and
authorizes dispatch, and C's broker executes it. No tool handler is called by B.

Live DeepSeek/HKGAI verification: **not run**. Real Docker isolation and tool
execution: **not run**. Authenticated multiuser workspace service, atomic claims,
durable bridge recovery, root-ledger enforcement, workbench/browser verification
and human delivery acceptance: **not run** in this component increment.
Neither fake observations nor the offline test count establish those gates.

Local Docker prerequisite: client 29.7.2 exists, but `docker version` exited 1
because the `desktop-linux` engine pipe was unavailable. No container was
launched. This failed prerequisite probe is retained in
`.macp/week-02-member-b/docker-prerequisite.json`, separate from unrun isolation
assertions. The engine was not started as part of this adapter task.

An extra imported backend check was attempted with
`python -m pytest -q tests/src/agents/test_agent.py::TestAgentAsyncExecution`.
Collection exited 4 because the minimal offline environment has no optional
`litellm` package. Zero assertions ran, so this is a collection failure and is
not presented as a passing imported test. Raw evidence is `imported-agent.log`
and `imported-agent.xml` in the same local evidence directory. The unchanged
EvoAgentX Agent/Action path is exercised by the passing project adapter tests;
the missing optional imported test remains separately visible.

## November 14 follow-up: refresh develop and inspect Member C PR

The initial implementation and 667-test result above used the existing local B
baseline without a new fetch. After the user's synchronization request, the host
fetched `refs/heads/develop` and `refs/heads/C` from origin. GitHub PR #11 was
read directly using the repository's configured Git authentication after the
connector returned 404. The authenticated response reported `state=open`,
`merged=false`, `merged_at=null`, `base.ref=develop`, and head
`dfcd36e05d02dc89135e709dc53ab58235ef46d0`. Its mergeability flag was true but
its mergeable state was blocked; this record does not infer the blocking rule.

Fetched develop is `4ae2e1589cb10b20e29406ed64bbbda111108c07`. It contains two
additional merge-history commits over `ea923cd`, with an identical committed
file tree. Member C's head is not its ancestor and `src/macp/tools/` and
`src/macp/sandbox/` are absent from that develop tree. Fetching develop therefore
does not supply C's unmerged implementation.

Before synchronization, all 21 local changed/new files were copied into an
ignored ZIP snapshot. `git merge --ff-only origin/develop` then advanced B to
`4ae2e15`; SHA-256 checks confirmed that all 21 local files were unchanged by the
fast-forward. The original 503-file baseline check also passed. The snapshot
path, before/after commits, PR state and local file hashes are retained in
`.macp/week-02-member-b/develop-sync-20261114.json`.

This follow-up changes only this acceptance history. No executable source,
test, fixture or dependency changed during synchronization, so the earlier
667-test run remains attributable to the same executable content; it is not
reported as a new run. Member C's PR was not merged or otherwise modified.


## November 16 follow-up: synchronize merged Member C foundation

The user requested that the latest remote develop be merged into this local B
checkout after PR #11 was merged. The fetched target was
`9832a71aeaf9eddbe09aa12b6cabf96ef34f4479`; the local B branch fast-forwarded from
`4ae2e1589cb10b20e29406ed64bbbda111108c07` to that commit. C's reviewed head
`023ed1423711afba510bd84aa7ff2c57b1541279` is included. No new local merge commit
was needed, and no branch was pushed by this synchronization.

All 21 pre-existing changed/new files and the staged/unstaged diffs were backed
up to `.macp/week-02-member-b/before-develop-sync-20261116T054708Z.zip` before modifying the
checkout. Only the provenance manifest needed temporary stashing: its two local
planning-document adaptations were restored alongside C's incoming README
record. The combined JSON records were verified explicitly. Immediately after
restoration, the other 20 local files were byte-identical to the backup; this
follow-up section was appended afterward. The original staging state was
preserved, no conflicts remained, and the temporary stash was removed after
verification. The ZIP backup remains available.

Verification used the existing Windows Python 3.11.15 environment:

| Check | Observation |
| --- | --- |
| Combined repository offline suite | 849 passed, 9 skipped, zero failures/errors |
| Ruff | Passed |
| English artifacts | Passed |
| Current project artifact/provenance check | Passed |
| Frozen v1 files | All 62 hashes unchanged |
| Original 503-file entry comparison | Only README.md and docs/upstream/baseline_manifest.json differ, as expected from the authorized C/develop update |

Seven skips require unavailable Windows symlink privileges; two are informational
CON/AUX device-stat checks. The default suite does not execute live providers or
Docker isolation. Full logs, JUnit output, commands, timings, the merge log and
file-preservation receipts are retained under
`.macp/week-02-member-b/develop-sync-20261116/`.

`python scripts/check_week02_b_baseline.py` now exits 1 because it intentionally
compares against the original pre-C entry snapshot: it reports the changed
aggregate digest and the changed provenance-manifest guidance hash. This is
recorded separately from the passing current-tree provenance check. The original
baseline JSON and historical passing results are retained unchanged; they were
not rewritten to conceal the authorized README/provenance changes. The explicit
comparison above confirms that no other original entry file changed.

C's registry, broker, result and path-policy modules are now present locally.
The B fake replay still performs no real tool calls; A/B/C/D runtime integration
and actual Docker acceptance remain pending. The four agreed C boundary
follow-ups remain tracked in
[issue #12](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/issues/12).

## November 16 follow-up: Member B PR verification

A fresh review of the additive worker, context, teammate and handoff boundaries
found no new blocking runtime issue. The review did identify a reproducibility
gap in the historical entry checker after the authorized develop synchronization.
Its default historical mode and the original baseline manifest are retained.
The explicit
[develop synchronization record](week-02-member-b-develop-sync.json) binds to the
original manifest's SHA-256 and records exact before/after hashes for README.md
and the combined provenance manifest. This mode reverses only those two exact
hashes for the original aggregate comparison; it does not modify any file or
permit a frozen-file exception.

For the current synchronized tree, run this command from the repository root
with the baseline commit available in local Git history (use a full clone, or
fetch history first if the clone is shallow):

```cmd
python scripts/check_week02_b_baseline.py --sync-record docs/acceptance/week-02-member-b-develop-sync.json
```

The explicit sync check passed for all 503 original paths and all 62 frozen v1
files. Nine new regression cases verify that historical mode still reports the
original differences, the original manifest is not rewritten, and extra edits,
missing files, frozen-file exceptions, incorrect current hashes, a mismatched
manifest and forged original hashes are rejected. The original 73 B adapter
cases remain unchanged.

Fresh verification used Windows Python 3.11.15 with offline package installation
settings and no live-provider calls:

| Check | Observed result |
| --- | --- |
| `python -m pytest -q` | 858 passed, 9 skipped, zero failures/errors; 172.84 seconds reported by pytest |
| `python -m ruff check src/macp tests/macp scripts` | Passed |
| `python scripts/check_english.py` | Passed |
| `python scripts/check_project_artifacts.py` | Passed |
| `python scripts/check_upstream_baseline.py` | 538 adaptation records verified |
| Explicit synchronized entry check above | Passed |
| `git diff --check` | Passed |

The original baseline JSON retains its recorded CRLF bytes. Once new files were
staged, Git's default whitespace check flagged those carriage returns. The final
PR diff uses Git's `cr-at-eol` whitespace option to preserve the original record
while still checking trailing spaces, blank EOF lines and spaces before tabs.
This is a line-ending interpretation, not a change to the recorded hashes.

The nine skips retain the Windows symlink/device limitations described in the
previous follow-up. Full logs, JUnit results, command timings and the tested-file
hash inventory are retained locally under
`.macp/week-02-member-b/pr-review-20261116/`. The earlier 667/849 results,
Docker prerequisite failure and optional imported-test collection failure remain
part of the acceptance history; this run does not recategorize them.

This is an offline Member B component delivery. The replay still emits six fake
model requests and three simulated tool observations, with zero real tool calls.
Durable workspace orchestration, real Docker execution, A/B/C/D integration,
Reviewer/rework and live-provider verification retain their recorded later or
other-owner gates. The four inherited C findings in issue #12 are not fixed by
this PR.
