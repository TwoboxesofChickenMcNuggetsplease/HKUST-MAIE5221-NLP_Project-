# Week 2-3 Continuation Check: 2026-11-21

Publication note: the user subsequently authorized publishing these D components
and records to branch D, without merging into develop. Local-only descriptions
below refer to the time of verification. Raw `.macp/` evidence stays local.
Publication does not close the incomplete runtime or sandbox gates.

## Decision and source

Further component integration is possible and was exercised locally. Full Week
2/3 acceptance is incomplete. C now supplies a Docker executor and file/Python
tools, but real Docker execution failed. A's workspace/runtime host and B's
Reviewer/rework remain unavailable. RFT-05 has not passed, so the dependent D
view and paired runtime pilot cannot yet be accepted.

| Fetched reference | Commit | Relevant state |
| --- | --- | --- |
| A | `3009ff3ffae03082943ced82399959a54ee6b201` | Unchanged contracts/storage; no workspace host or scheduler |
| B | `1b458e4b1a9b03c98d9a8162f63e2919caf5d7b2` | Unchanged Coder adapter; runner still raises `reviewer_execution_deferred` |
| C | `bd64dfec9e916898b5c9d0f74765fdb16470870c` | New private workspace, file/Python tools and Docker executor |
| develop | `d5a4bfdecc157647a81b85f473c7e6da80c970e9` | Includes B and broker/result follow-ups; C's two Week 2 commits are newer |
| Local D | `af5e3ef` plus preserved local work | Evaluation, telemetry, tests, reports and CI preparation |

Evidence root relative to the repository:
`.macp/continuation-20261121-b9b37f6446bd43e5a1bec21f5f24d1e0/`.
Its `source/` is a git archive of pinned C plus the 16 explicit D files and
SHA-256 values in `source-manifest.json`. The original archive is retained;
`final-verification.json` records archive/overlay integrity and evidence hashes.
No branch was switched, merged, committed or pushed. Owner source was not
patched. Existing local D work was preserved, and PyCharm was not operated.

## Executed checks

The existing `.venv-team` supplied Python dependencies. `PYTHONPATH` placed this
snapshot's `source/src` and `source` first, ahead of its old editable installation.
Docker Desktop was available; client and server reported 29.8.0.

| Check | Actual outcome | Evidence under the root above |
| --- | --- | --- |
| Team interfaces plus C broker, Docker unit and Week 2 boundary tests | 65 passed, 1 failed, 1 skipped; 9.51 seconds | `compatibility.txt`, XML and exit record |
| D component recorder against the new combined source | 166 passed; 19.86 seconds; zero failures/skips | `d-components/d-components-d5675dd88be646849abf800fe6aa25f4/` |
| Build C's sandbox Dockerfile under a separate local tag | Exit 0 | `docker-build.txt`, exit record |
| C's unmodified real sandbox suite | 7 failed, 1 passed; 4.59 seconds | `sandbox.txt`, XML and exit record |
| Targeted lifecycle and contract probes | Reproduced the blockers below | `diagnose_sandbox.py`, `diagnostics.json`, `diagnostics.txt` |

The offline failure is `test_symlink_read_is_refused`: Windows denied symlink
creation with WinError 1314 before the security assertion ran. The skip is the
POSIX-only FIFO case. Neither is passed isolation evidence. Native diagnostic
text is retained in reversible encoded form where necessary to keep authored
files English-only; the final verification record describes the encoding.

The separate image `macp-sandbox:codex-check-20261121` resolves locally to
`sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.
This identifies the tested build, not an upstream digest-pinning implementation.
No image was published. Diagnostics found no remaining `macp.sandbox=1`
containers. The image remains locally available for reproduction.

## Reproduced C blockers

1. **Startup fails.** In `src/macp/sandbox/docker.py`, the `local` logging driver
   with `max-file=1` and compression left enabled produces the daemon error
   `compression cannot be enabled when max file count is 1`. Seven original
   sandbox cases fail at startup. The one pass checks cleanup only.
2. **The input/output lifecycle fails.** A diagnostic subclass appends only
   `--log-opt=compress=false`, preserving all other isolation flags. Copying
   `input.txt` before startup fails with `container rootfs is marked read-only`.
   With no input, a program printing to both streams exits 0 but returns empty
   streams. A program writing `/workspace/out.txt` exits 0 but exports nothing
   and reports that artifact missing. The implementation copies input before
   the running workspace is mounted and reads tmpfs files after `docker wait`,
   when the container has stopped. Repair this lifecycle without removing
   isolation or falling back to host execution.
3. **Artifact references fail A/D validation.** A fixture executor returning
   `out.txt` containing `artifact`, through the real Python tool and broker,
   produces `artifact_41f5cef383e2eef8b2f731828f30f766`. A's strict `ArtifactId`
   requires a UUID4-shaped identifier; D correctly rejects the observation.
   This is an offline contract probe, not successful Docker export. A/C need a
   durable artifact registration/identity contract. D must not relabel a hash
   prefix as a registered artifact or relax authority validation.

Unmodified failure results also contain `stderr` as `bytes` despite its declared
`str` contract. The diagnostic records its type and decodes bytes only for
display. C should normalize daemon errors at its boundary.

The logging override is diagnostic only; it neither edits production source nor
replaces the original suite. Its results are not passed sandbox acceptance.

## Required follow-up

- A: supply the authenticated API, atomic intake/claim/binding, scheduler,
  event/cursor DTOs, publication and recovery/cancellation paths.
- B: implement Reviewer/rework and notes/revision behavior; resolve the earlier
  tool-output-preview review finding. B's unchanged source retains that issue.
- C: repair startup, running-workspace input/output, typed errors and artifact
  registration. Add real tests with nonempty inputs and returned artifacts
  consumed through A/D contracts, then rerun the full isolation gate.
- D: after RFT-05 passes, implement the view over A's actual API and verify
  persisted UI/CLI equivalence, reconnect, correction and cancellation. Run the
  fixed single-agent/Coder-Reviewer pilot with full evidence. Any live-provider
  phase still requires approved configuration.

No live model call, remote CI execution or PR approval is claimed. Component
passes do not imply runtime, browser, complete isolation or pilot acceptance.
Earlier 638/972-test results remain historical and were not relabelled as this
source combination.

## Reproduction

From the evidence root's `source/` directory in PowerShell:

```powershell
$python = 'E:/HKUST-MAIE5221-NLP_Project-/.venv-team/Scripts/python.exe'
$env:PYTHONPATH = (Join-Path (Get-Location) 'src') + [IO.Path]::PathSeparator + (Get-Location).Path
$env:MACP_SANDBOX_IMAGE = 'macp-sandbox:codex-check-20261121'
& $python -m pytest -q -m sandbox tests/macp/integration/test_workspace_isolation.py
& $python ../diagnose_sandbox.py
& $python scripts/check_evaluation.py --output ../d-components
```

The sandbox suite intentionally remains failing on the inspected source.

## D follow-up: record Docker failures in CI

The same remote hashes were confirmed again before this follow-up. An independent
D gap remained: the ordinary CI command excludes `sandbox`, so green component
checks do not detect the actual Docker startup failure.

`scripts/check_sandbox.py` now records the implemented sandbox integration cases
separately. It resolves the configured image to its immutable local image ID,
selects `sandbox and not live`, records source hashes, command, JUnit, streams,
counts and remaining new containers, and returns failure unless all eight pinned
Week 2 isolation cases ran and every selected case passed. Missing implementation
or image is not run, with a nonzero command exit. Skipped, missing, failed and
cleanup-error cases cannot pass. This records implemented cases, not all RFT
requirements: missing broader cancellation/recovery/workspace gates remain open.

The local workflow has an independent Linux Docker job. Once C is integrated it
builds C's Dockerfile, invokes this recorder, writes the summary and archives
build/test evidence even on failure. Before C is integrated it records NOT RUN;
that conditional job's green status is not sandbox acceptance. No remote CI or
Linux runner execution has yet verified the workflow. Local YAML parsing passed.

Nine recorder regressions used actual pytest outcomes, including a skipped case,
missing required cases, wrong module, zero cases, setup/teardown failures and
missing owner implementation; all passed in 9.52 seconds. These are recorder
tests, not nine successful Docker runs. The expanded D recorder then passed
**175 component tests in 25.69 seconds**, with no failures or skips:
`.macp/d-evidence/d-components-452b01a89d9447a5adfd5d52389693b4/`.
The recorder hashes its new script/test dependencies as well.

The new Docker recorder was also run against unchanged C plus a 19-file explicit
D/CI overlay at:
`.macp/sandbox-ci-20261121-7f7d7010cc8647ea92d07be8b6cc58f2/`.
Its source manifest pins C `bd64dfe` and every overlay hash. The retained result
under `sandbox-evidence/sandbox-ab0d9a5c7632426997b17af796b40168/` correctly records
8 selected, 7 failed, 1 passed, zero skips/errors/missing required cases, no new
remaining containers, unchanged source, and recorder exit 1. It used the same
resolved image ID as the original check. It does not claim the C defects fixed.

Files changed for this follow-up: `.github/workflows/ci.yml`,
`scripts/check_sandbox.py`, `scripts/check_evaluation.py`,
`tests/macp/unit/test_sandbox_evidence_command.py`, and the English acceptance
records. No A/B/C production code changed. Everything remains local.
