# A/B/C/D Interface Compatibility Record

Status (November 17): eight B worker-to-D trace scenarios and six C broker-to-D
scoring scenarios pass on the current combined source. The complete v1.3
runtime, Docker, workbench and pilot gates remain not run. No branch merge,
commit, push or remote CI was performed. The original inspection below is
historical; the November 17 section pins the newer source and evidence.

## Source inspection

After `git fetch origin`, the inspected references were:

| Reference | Commit | Observed implementation |
| --- | --- | --- |
| A | `3009ff3` | Existing v1 contracts/storage; no Week 2 scheduler |
| B | `ea923cd` | Existing one-turn adapter plus a planning document; no new runner integration |
| C | `dfcd36e` | Registry, authorizing broker, result contract, workspace path policy, and tests |
| develop | `4ae2e15` | Includes B's planning document |
| D | `af5e3ef` plus local changes | Evaluation, telemetry, reporting, and the new result bridge |

C is based on develop at `4ae2e15`, so the compatibility source includes A's
contracts and B's existing adapter. C's own `week-01-member-c.md` explicitly
excludes container lifecycle, timeout termination, artifact publication, and
real resource-limit enforcement. The Raft adaptation document is a proposal,
not implemented Week 2/3 evidence or authorization to expand D's scope.

## Implementation and host responsibilities

`src/macp/telemetry/tool_results.py` exposes:

```python
observation = tool_result_to_observation(
    result.model_dump(), expected_operation_id=host_operation_id,
)
```

The host supplies C's captured result and the expected operation identity.
The bridge copies artifact IDs into an immutable tuple and applies A's strict
`OperationObservation` validation. It rejects malformed IDs, operation mismatch,
unknown fields, missing measurements, type coercion, and contradictory success
or timeout fields. It preserves null streams and exit codes on refused calls.
It does not manufacture a test pass, capture data that C truncated, authorize
an operation, or accept model-generated evidence.

The runtime must still bind the exact candidate snapshot, persist the result,
verify the operation is a required test (not merely a successful file read), and
check current scope/generation/artifact ownership before calling `score_handoff`.
Constructing a `CheckEvidence` object alone does not establish those facts.

## Isolated compatibility checkout

The existing D worktree and its uncommitted files were preserved. The source was
built with `git archive origin/C`, extraction into a new ignored directory, and
an explicit 13-file D source/test/document overlay. No local `.env` was copied.
The snapshot retains C's workflow; it does not claim a resolved Git merge or
validation of a combined remote workflow.

Local evidence root:
`.macp/team-check-dfcd36e-036c687540e94e05ba29608ff0ef8e87/`.

- `source-manifest.json`: full C commit and overlay SHA-256 values used for the
  full-suite run.
- `source/`: the exact combined checkout, except for a subsequent import-group
  formatting fix in the opt-in compatibility test.
- `final-source-manifest.json`: post-format overlay hashes; the six focused
  checks were rerun after this formatting-only change.
- `broker-checks.txt` and `broker-checks-final.txt`: focused results.
- `full-suite.txt` and `full-suite-result.json`: full stdout, exact command,
  timestamps, and exit code.
- `source/.macp/team-evidence/`: captured check records, scenario classifications,
  run summaries, completion markers, and Markdown handoffs for all six scenarios.
- `docker-version.txt` and `docker-version-normal.txt`: both environment probes.

A dedicated `.venv-team` environment installed the development tools and C's
`requirements-adapter.txt`, then installed the snapshot with
`python -m pip install --no-index --no-deps --no-build-isolation -e .`.
The package is bound to this isolated snapshot, not to the original D worktree.
Only offline tests ran; no provider credentials or live model requests were used.

To repeat the checks against the retained source from a PowerShell opened at
the repository root:

```powershell
Set-Location .macp/team-check-dfcd36e-036c687540e94e05ba29608ff0ef8e87/source
& E:/HKUST-MAIE5221-NLP_Project-/.venv-team/Scripts/python.exe -m pytest -q tests/team_integration/test_member_c_evaluation.py
& E:/HKUST-MAIE5221-NLP_Project-/.venv-team/Scripts/python.exe -m pytest -q tests/macp tests/team_integration
```

The opt-in test lives outside the default D-only `tests/macp` testpaths because
C has not been merged into D. Run it explicitly in a source tree containing C.
Missing C or jsonschema produces an import/collection failure, not a skipped
or passing compatibility result. The test uses C's real broker and shared Grant
records. Its handler executes only an immutable, checked-in repair fixture on
the local host; it is not a generated-code executor or Docker substitute.

## Observed results

| Check | Exit | Result |
| --- | --- | --- |
| D result-bridge unit tests | 0 | 12 passed, 0 skipped, 0.54 seconds |
| D component recorder | 0 | 115 passed, no failures/skips/deselections/errors, 75.94 seconds |
| C broker -> D scoring/export scenarios | 0 | 6 passed, no skips, 8.72 seconds |
| Combined `tests/macp tests/team_integration` | 0 | 782 selected: 775 passed, 7 skipped, 150.75 seconds |
| Post-format focused rerun | 0 | 6 passed, no skips, 2.77 seconds |
| Combined source Ruff check | 0 | All checks passed after the import-group fix |
| Combined artifact checker | 0 | 538 baseline records and 525 English text files verified |
| Original D artifact checker before this record | 0 | 538 baseline records and 502 English text files verified |

D's new component archive is
`.macp/d-evidence/d-components-4f1bc7d90da24bf39262f69a465abe9b/`.
The older 575-test D-only full-suite result remains historical. The 775 result
above applies to the combined snapshot and must not be relabeled as a D-only
run or a completely passed required team gate.

| Broker scenario | Actual observation | D outcome |
| --- | --- | --- |
| Correct fixture | Handler ran; public test exit 0 | Accepted |
| Incorrect fixture | Handler ran; public test exit 1 | Rejected |
| Tool authority denied | Handler did not run; `UNAUTHORIZED`, null exit | Rejected |
| Resource authority denied | Handler did not run; `UNAUTHORIZED`, null exit | Rejected |
| Unavailable prerequisite | Handler did not run; `TOOL_UNAVAILABLE`, null exit | Rejected |
| Handler exception | Handler entered once; `HANDLER_ERROR`, null exit | Rejected |

The seven skips are C path-policy cases requiring symbolic links. Windows
returned `WinError 1314` (insufficient privilege) when creating them. The skipped
cases cover an internal link, linked workspace root, external file/directory,
parent pivot, sibling-prefix collision, and link loop. Their assertions did not
execute, so they remain unverified on this host. Security settings were not
changed to manufacture a pass.

The initial archive command used incorrect PowerShell argument syntax and
failed before extraction; the corrected command succeeded. Dependency setup
was retried after the new environment finished creating. The first combined
lint check found differing import classification for C modules absent from D;
an explicit import group fixed it in both source trees. These setup/style
failures are retained separately from the successful final checks.

## Docker and remaining gates

The first restricted-environment Docker probe could not access the named pipe.
A read-only retry in the normal Windows environment succeeded (exit 0): client
and engine 29.8.0, API 1.56, Docker Desktop 4.92.0, Linux/amd64 engine.
No container was launched. A reachable daemon is feasibility evidence, not proof
of C's unimplemented isolation, quota, timeout, cancellation, or cleanup controls.

Still required: A's runnable root/child engine and durable check publication;
B's worker-to-tool wiring and bounded review/correction execution; C's actual
container executor and selected sandbox tests; and the frozen two-mode pilot.
The original missing-C-branch blocker is resolved. These implementation and
acceptance dependencies remain. All changes stay local as requested.

## Approved v1.3 integration follow-up (November 17, 2026)

After a fresh fetch, the user approved the v1.3 team card and Raft amendment
contained in B. This explicit selection supersedes the earlier uncertainty about
scope. It does not turn planned commands or missing backend gates into delivered
functionality.

| Reference | Current inspected commit | Observation |
| --- | --- | --- |
| A | `3009ff3ffae03082943ced82399959a54ee6b201` | Shared contracts/storage; no workspace API or scheduler |
| B | `1b458e4b1a9b03c98d9a8162f63e2919caf5d7b2` | New workspace bindings/context, bounded Coder runner, host-evidence handoff, fake replay; includes current develop/C |
| C | `023ed1423711afba510bd84aa7ff2c57b1541279` | Hardened broker/result/path policy; no container executor |
| develop | `9832a71aeaf9eddbe09aa12b6cabf96ef34f4479` | Merged C foundation |
| D | `af5e3ef` plus local changes | Adds workspace trace adapter/tests to prior D components |

### B worker trace boundary

`capture_worker_turn()` in `src/macp/telemetry/workspace.py` accepts B's actual
host-observed WorkerTurn. It copies workspace/revision attribution, v1 identities,
context/message hashes, observations, request counts and failure states. The
`WorkspaceTrace` aggregate rejects duplicate request/turn identities and an
attempt changing its workspace execution binding.

The current adapter accepts B's fake-provider/unavailable-usage contract. A
validated model response and a host authorization failure are separate facts.
Missing timestamps are not synthesized and aggregated request counts are not
expanded into fictitious physical request records. Partial child evidence remains
partial; no root task or acceptance verdict is invented. Pre-request exceptions
without WorkerTurn records remain in the host event log rather than being
manufactured as model usage. A real provider/usage extension requires a reviewed
adapter contract.

| B scenario | Observed model attempts | Preserved outcome |
| --- | --- | --- |
| Valid scripted Coder replay | 6 | Handoff assembled; task acceptance not evaluated |
| Scripted failed check | 6 | Handoff retains failure; D scoring rejects it |
| Missing check at handoff | 6 | `handoff_check_unavailable` retained in raw host report |
| Stale result | 1 | Model record validated; worker result `turn_unauthorized` |
| Invalid decision | 1 | `invalid_decision`; no accepted proposal |
| Provider exception | 1 | `provider_error`; private exception details absent from trace |
| Model timeout | 1 | Worker `model_timeout`; request `cancelled` and charge count retained |
| Denied context | 0 | No worker turn/request fabricated; denial retained in host report |

B's existing test modules passed 82 cases during the separate review. Two new
review probes demonstrated that tool stdout/stderr does not reach the next model
prompt when the operation has a generic safe summary. That finding is preserved
at `.macp/review-b-4a4d11a768764550b488cbcfb771d287/`. B production code was not
edited, and the passing D trace tests do not resolve that finding.

### Exact combined source and observed verification

The new snapshot is:
`.macp/team-check-b-1b458e4-cf9fcdd4a8894d45862354054590cfd5/`.
It was made from `git archive` of the pinned B commit plus 14 explicitly listed
D source/script/test overlays. `source-manifest.json` records every overlay hash.
No secrets, virtual environment or working-tree branch metadata were copied.
The review snapshot remains unchanged and separate.

The existing Python 3.11 `.venv-team` supplied dependencies. For these commands,
`PYTHONPATH` explicitly put this snapshot's `source/src` and `source` first.
The previous editable installation was not changed. No new package installation
or live-provider request occurred.

| Executed check | Result | Evidence |
| --- | --- | --- |
| New D trace unit tests | 22 passed, 0.50 seconds | Included again in the D recorder |
| D component recorder | 137 passed, 14.88 seconds; zero failed/skipped/deselected/errors | `.macp/d-evidence/d-components-9327a44a54b84e81a5ff5b8ba295fbc2/` |
| `python -m pytest -q tests/team_integration` | 14 passed, 6.87 seconds | `team-integration.txt`, XML and exit record |
| `python -m pytest -q tests/macp tests/team_integration` | 972 passed, 9 skipped, 170.15 seconds; exit 0 | `full-suite.txt`, `full-suite.xml`, `full-suite-result.json` |

Scenario evidence is under `source/.macp/team-evidence/`: B exports retain the
raw scripted reports and typed D traces; C exports retain captured fixture
streams/checks and D summaries. Full-suite repetition creates separate evidence
directories. The nine skips comprise seven Windows symlink-privilege cases and
two CON/AUX stat checks unavailable on this Windows build. None counts as passed
isolation evidence. A host fixture subprocess remains distinct from Docker.

The D workflow now records the expanded D component suite. When both B's runner
and C's broker exist in the checkout, it also runs `tests/team_integration` and
uploads only `.macp/team-evidence/`, including JUnit output. Adapter dependencies
are installed only when the owner-provided requirements file exists. Until those
owners are integrated, that optional step is not run and is not a passed team
gate. The combined source above retains B's original workflow; its test results
are local command evidence, not a remote execution of D's edited workflow.

The first lint check of the new opt-in B test found import classification differed
between the D-only and integrated checkouts. Separate explicit B imports fixed
that issue before testing. All changes, raw evidence and workflow edits remain
local. The current full runtime, fixed Coder-Reviewer pilot, backend-dependent
workbench, actual browser interaction and real Docker gates remain incomplete.

## Continuation check: 2026-11-21

The [latest check](continuation-check-2026-11-21.md) records new C `bd64dfe` and
develop `d5a4bfd` code, 166 passing D component tests, and seven failures in C's
real Docker suite. C now supplies an executor, but startup, input/output and
artifact contract defects prevent accepting the new runtime path. A and B's
remaining runtime dependencies are unchanged. Earlier results above retain
their original source attribution.
