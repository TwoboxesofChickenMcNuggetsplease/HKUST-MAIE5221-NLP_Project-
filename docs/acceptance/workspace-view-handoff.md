# D workspace view handoff for RFT-05 and RFT-11

The page at `56ec25a` is based on develop merge `bcdec7b9a781cab0bb7d800e72b9a18ceb1172d5`,
which includes A PR #19. The board lists authorized items. Selecting a task
reads its state from `/v1/item`, polls `/v1/events` with a sequence cursor and
reads protected checks and patch references from `/v1/evidence`. The local
browser comparison used D's retained run. A then passed the same-run browser
check on its original state. [Accepted fields and masked views](week-02-d-verification.md#owner-host-browser-receipt)

API contract: [authenticated endpoints, line 115](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/blob/bcdec7b9a781cab0bb7d800e72b9a18ceb1172d5/docs/acceptance/week-02-member-a-api.md#L115).
Original evidence: [same-run handoff, line 83](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/blob/bcdec7b9a781cab0bb7d800e72b9a18ceb1172d5/docs/acceptance/week-02-member-a.md#L83).

## Open A's original run

Use A's existing state directory and original pinned image. Close its existing
workspace server before opening the retained database in the workbench.
From the root of A's checkout, fetch branch D and open the verified page
commit in a separate worktree. The original state stays in A's checkout.

```powershell
$ownerRoot = (Resolve-Path .).Path
$rftPython = (Resolve-Path '.\.macp\verification\week02-a\venv\Scripts\python.exe').Path
git fetch origin D
git worktree add --detach ../d-rft05-view 56ec25a0f67cacf7495f080eecefbdc872b9e0c6
Set-Location ../d-rft05-view
$env:PYTHONPATH = (Resolve-Path ./src).Path
$rftState = Join-Path $ownerRoot '.macp/rft05-state-20261122T064303660757Z'
$rftImage = 'sha256:2e46f2e0f1e74d8bf85b1dbb11b55ba00a0656556f8ed736ca281eccd98583f5'
& $rftPython -m macp.workspace.views --state $rftState --image $rftImage --port 8765
```

For an offline handoff, place `D-week2-rft05.bundle` next to A's checkout
and replace the fetch command with
`git fetch ../D-week2-rft05.bundle refs/heads/handoff/d-week2-rft05`.

Open `http://127.0.0.1:8765/`. Use the assigned member's local token in the
password field. The fixture owner can select **View evidence** and expand both
**Captured output** sections. Read the other member's view in a separate browser
session. Keep the token file on the owning machine.

Compare the page with A's [original acceptance card](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-/blob/a9d5f1f71dacb67d59d8f13f9bf95a5ae9c9602f/docs/acceptance/week-02-member-a.md).
The original work item is
`workitem_214c1c72ab6149dfae5bb940e6f670dc` and the original run is
`run_7032ef0e7d2a43938dc77f255ad312a8`. Match the candidate, patch hash and
two distinct check operation IDs. The execution should show `succeeded`,
delivery `in_progress` and human delivery acceptance `No`. The second member
can see the shared task and receives a private-evidence denial.

For automated verification, stop the interactive server and run the command below
in the view worktree. It requires Python 3.11 with A's dependencies, pytest,
Playwright for Python and installed Chrome. If the verification environment lacks
the browser driver, install it with `& $rftPython -m pip install playwright`.
The check pins A's run, work item, candidate, patch and independent operation IDs
before opening the retained state. It records exact displayed field values,
per-role masked screenshots, a host trace, JUnit and a verdict in a fresh directory.
It sends only GET requests to the retained run. Preserve `result.md` for any
outcome and share the screenshots and `fields.md` after an executed comparison.

```powershell
& $rftPython scripts/check_rft05_browser.py --owner-root $ownerRoot
```

## D's observed result

D used an isolated checkout combining A `a9d5f1f`, B `1b458e4`, C
`964fc54` and D `9d98570` plus local D changes. The fixed six-decision
provider transcript invoked three real Coder tools. Both checks used the
locally cached Docker image
`sha256:f72aa41caef0d837e98cd95092d8ab23bfcb0fa80bb7c414d2c7f1905d514449`.
A's `verified_demo` validator returned true. The following IDs belong to D's
local reproduction. A's original DB and vault are private to A's host.

| Field | Local observation |
| --- | --- |
| Work item | `workitem_e3d436519fce4068853bf1a83a094017` |
| Run | `run_00aa2d4eda0b4a42b6cb53bf23887eef` |
| Candidate | `snapshot_e0c826a4bbe44f108c69957549978a3f` |
| Candidate SHA-256 | `eedb8c5e07b077cb0efbd7f6d224c7afdd4af71dbf20cf53d3cf86142288fdbf` |
| Patch | `artifact_23f90d16b851439a81e74d03ed4ddfaf` |
| Patch SHA-256 | `46cb3b3694110ce2a2c6c8b8eade0b33f6e51d2eea29df45f97a1fb7cf2b02ff` |
| Coder check | `operation_fa0b3c39547cdcba3a0217fc7e85de934e986aebc07150a7269fa5d4c0b5d33a`, exit 0 |
| Independent root check | `operation_1a6f5094ba465032521a6f3a03a5b9eeacfa7977c999413abcf7f125b34f03d5`, exit 0 |
| Shared thread | 22 persisted events. Both members saw the same item. |
| Human acceptance | False. The board displayed `in_progress` and execution `succeeded`. |

The view tests cover inert text rendering, incomplete check provenance, a shared thread before any
Run, pagination past 100 events, disconnected/backfilled messages without
duplicates, deadline failure and confirmed cancellation, and same-run evidence
and denial for two members. A further 82 tests passed across the bridge,
claim race, evidence API, workflow and D pilot reporting. The fixed
Coder-Reviewer paired pilot still needs B's Reviewer runtime and A's review
and input-revision commands.

Raw local evidence is in `.macp/w23-host-mwriwqfo/`: `fixture-demo.txt`,
`owner-view.png`, `member-view.png`, `browser-tests.txt`, `browser-tests.xml`,
`integration-tests.txt`, `integration-tests.xml` and `sources.txt`.
The state DB, vault and credentials are outside that evidence directory.
The post-merge browser readback is in `.macp/w23-release-mwrjs2v2/final/`
on D's machine. It includes masked screenshots, the expected and observed
fields, and the event and failure traces. The [Week 2 verification](week-02-d-verification.md)
records A's completed owner-host check and the scope of D's integration run.
