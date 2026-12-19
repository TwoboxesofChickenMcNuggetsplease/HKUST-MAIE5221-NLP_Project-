# Week 2-3 Continuation Check: 2026-11-22

## Latest decision after A PR #19

A advanced to `a9d5f1f` and C to `964fc54`. B remained at `1b458e4`
and develop at `4467509`. The integrated fixed-fixture host now passes
on real Docker. D's rendered workspace, browser/CLI comparison and recovery
tests ran locally. A can now replay its original retained run with the
[workbench handoff](workspace-view-handoff.md). The Week 3 paired Reviewer
pilot still awaits its upstream runtime.

## Earlier decision before A PR #19

Partial integration can proceed. C repaired the previously failing Docker
startup and transfer lifecycle, and its 12 implemented Docker cases now pass
locally. Full Week 2/3 acceptance remains incomplete: A's workspace/runtime host
and B's Reviewer/rework are missing, C's artifact references still fail A's
contract, and a new real-Docker probe reproduces a false-success vulnerability.

## Fetched branch state

| Branch | Inspected head | Change since the preceding check |
| --- | --- | --- |
| A | `3009ff3ffae03082943ced82399959a54ee6b201` | Unchanged; no runtime/workspace host |
| B | `1b458e4b1a9b03c98d9a8162f63e2919caf5d7b2` | Unchanged; Reviewer execution remains explicitly deferred |
| C | `49b068a1e3c9b4e50d8899c31b458244cd8f0ccb` | Four commits after `bd64dfe`: lifecycle, transfer, control/output separation and export-cap tests |
| develop | `f546dbfda9e830d1a5dc0bd6cd3014423a59ff77` | The team merged C through PR 17 |
| D | `9d98570e58ea7cfacd17a6afc8f167cb1d043a71` | Published D components plus the verified CI dependency-test repair |

The inspected develop workspace directory still contains only `__init__.py`,
`coder_demo.py`, `context_adapter.py` and `teammates.py`; there is no runtime
scheduler or authenticated workspace service. B's runner still raises
`reviewer_execution_deferred`. The previously reported loss of tool streams
from B's context projection remains in the unchanged source.

## Isolated source construction

Evidence root relative to the repository:
`.macp/progress-20261122-ec4a36c791764c9286a39415a65308a4/`.

The snapshot starts from a git archive of develop `f546dbf`, then applies D's 27
changed files relative to common ancestor `af5e3ef`. Overlapping files were
combined using three-way file merges, preserving the develop requirement-file
parser and D's base-job scoping repair in `test_readme_setup.py`.

One textual conflict occurred in `.github/workflows/ci.yml`. Only in the snapshot,
it was resolved by retaining develop's adapter-plus-check dependency installation
and D's component, interface and Docker evidence jobs. The original inputs,
initial conflict hash, resolution and final hashes are recorded in
`source-manifest.json`. No actual Git branch was switched or merged. No commit
or push was made for this check; develop's existing merge was performed by the
team before this fetch.

The Dockerfile is unchanged from the previous tested build. The local image is
pinned by ID:
`sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.
Docker reports 29.8.0. Python 3.11.7 from `.venv-team` supplies dependencies;
the snapshot's source and repository paths take priority over the old editable
installation through `PYTHONPATH`.

## Executed evidence

| Check | Outcome | Evidence under the root above |
| --- | --- | --- |
| Implemented real Docker cases through D's recorder | 12 passed, zero failures/skips/errors; recorder 27.18 seconds | `sandbox-evidence/sandbox-c65e40fbdc894775be2a75a5ced14e34/` |
| Team interfaces, C broker/boundaries/executor and combined README/CI tests | 118 passed, 2 skipped; 6.38 seconds | `compatibility.txt`, XML and exit record |
| Full combined offline suite | 1201 passed, 11 skipped, 12 deselected; 226.67 seconds; exit 0 | `full-suite.txt`, XML and exit record |
| Actual broker artifact to A/D observation | Docker succeeds; A/D rejects the artifact identifier | `trusted-boundary-probe.json` |
| Normal sleep versus untrusted status-file write | Normal job times out; modified job is incorrectly reported successful | `trusted-boundary-probe.json` |

The full suite's 12 deselections are the Docker cases run separately above. Its
11 skips comprise eight symlink-privilege cases, two unavailable Windows device
stat cases and one POSIX-only FIFO case. The targeted suite's two skips are a
subset of those cases. They are not passed isolation evidence. Combined-source
Ruff and artifact checks passed (538 baseline records, 573 English text files).
No sandbox containers remained
after the Docker recorder or the targeted probes. Native localized diagnostics
are preserved in reversible encoded form when needed for English-only artifacts.

## Remaining C correctness findings

### P1: payload code can forge its completion status

`src/macp/sandbox/docker.py` runs the payload and gate with the same unprivileged
identity, which owns the writable `/run` control mount. `_await_completion()`
waits for `/run/.macp.status`, and `_exit_code()` trusts the integer stored there.
The payload can create this file while it is still running.

The retained real-Docker comparison is reproducible with
`probe_trusted_boundary.py` in the evidence root:

- Control: sleep for 30 seconds with a 2-second limit. Result: `ok=False`,
  `timed_out=True`, `SANDBOX_TIMEOUT`, duration 2525 ms.
- Probe: write `0` to `/run/.macp.status`, then sleep for 30 seconds with a
  10-second limit. Result: `ok=True`, `exit_code=0`, `timed_out=False`, duration
  1412 ms, followed by container cleanup.

The executor therefore reports success before the program actually completes.
This is not host access or data exfiltration; it violates the trusted result
boundary inside the intended sandbox. Moving the control file to a separate
quota does not make it inaccessible to the payload. C needs a completion/exit
channel controlled by the runtime, with a regression that rejects this false
success. The 12 existing sandbox tests do not cover this condition.

### P2: exported artifact identifiers still violate A's frozen contract

The actual `python.run` tool, through the real broker and Docker executor,
writes `out.txt` containing `artifact` and reports
`artifact_41f5cef383e2eef8b2f731828f30f766`. A requires an `artifact_` identifier
whose suffix is a lowercase UUID4. D's strict observation adapter rejects this
value, preserving the boundary. The artifact bytes and stdout were successfully
returned, so this is no longer merely a fake-executor compatibility probe.

A/C must agree on trusted durable artifact registration and identity mapping.
Changing a hash prefix into UUID-shaped text alone would not establish ownership,
immutability or persisted content. Do not weaken D's validator to accept it.

## Next acceptance work

1. C fixes the runtime-owned completion signal and agrees artifact registration
   with A; rerun these probes and the actual Docker suite.
2. A supplies authenticated workspace commands, atomic intake/claims, scheduling,
   event/cursor DTOs, durable publication, recovery and cancellation.
3. B supplies Reviewer/rework, corrections and notes, and resolves the existing
   tool-output context finding.
4. D connects the real RFT-05 backend, implements the required small view, then
   verifies UI/CLI equivalence and the fixed single/Coder-Reviewer pilot.

The latest checks support further component integration, not full RFT-05 or
Week 2/3 completion. No live provider call, remote CI rerun, branch merge,
remote review or publication was performed as part of this check.
