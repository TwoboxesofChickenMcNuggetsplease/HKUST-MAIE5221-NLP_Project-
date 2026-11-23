# Member A host handoff to D

Use a local checkout with the repository's Python 3.11 / Pydantic 2 adapter environment (see the development setup in the README). Run these commands from the repository root in PowerShell. No model credentials are required. Mid Test, the note lifecycle, and each of the four pilot trials use **separate state**. Never distribute member-token files, the control database, scratch trees, or an entire state directory.

For a local checkout, the branch is `codex/rft-12-pilot-host`. If transferring the accompanying incremental Git bundle to another clone, first make sure it has `c3660de` and its ancestors, then run:

```powershell
git bundle verify .\a-host.bundle
git fetch .\a-host.bundle refs/heads/codex/rft-12-pilot-host
git switch --detach FETCH_HEAD
```

This is a local file transfer, not a push. Use a clean checkout for reproduction. `ceff805` preserves the initial in-progress pilot; `200e19e` merges cached `3690309` and `c3660de` without rewriting them.

## Recorded local verification (2026-11-23)

All four trials below ran sequentially from host source `4a2a66e896271c4169297a609deeb76e56f8ee20`, repetition 0, on the existing local Docker image `sha256:2e46f2e0f1e74d8bf85b1dbb11b55ba00a0656556f8ed736ca281eccd98583f5`. The model was `fake`, all requests had empty `included_notes`, and every independent root check was `accepted`. This is a host acceptance result, not a comparison of live models or a human delivery approval.

| Fixture | Mode | Raw tasks | Physical requests | Retained run ID |
| --- | --- | ---: | ---: | --- |
| `inclusive-sum` | `single` | 1 | 5 | `run_44cbedf5464c435f8dcde99a7c98af10` |
| `inclusive-sum` | `coder_reviewer` | 3 | 7 | `run_6917ed6e0fce4ccebaf9b85caa9eb065` |
| `display-name` | `single` | 1 | 5 | `run_1200716fa41940979cdfb362f966100f` |
| `display-name` | `coder_reviewer` | 3 | 7 | `run_060e5ad6b3744879a62c426f7dd4d27a` |

D's validated four-trial `report.json` SHA-256 is `51349c1636159ce2b970a419216cd1a0670794b63cc2449e23be3cd81719d9cb`; the common configuration fingerprint is `7c2603ece9af4e70cdbf6e11c2b860c77ef7c4333ce10afa904ff5ff3cfb89d5`. An earlier four-run batch from `b19d50b` predates the cold-start CLI fix; it was retained separately, not mixed into this repetition. A fresh reproduction generates new run IDs and report bytes. Compare the frozen configuration and outcomes, not a new file's SHA to the previous report. HKGAI and DeepSeek: `not_run`.

To check the transferred evidence without starting Docker or a model, put `d-evidence.zip` beside the current shell, then run these commands from the repository root. The archive includes four sealed run directories, `report.json` and three redacted JUnit files (`midtest.xml`, `notes.xml`, `accounting.xml`). It contains no state databases or credential files.

```powershell
New-Item -ItemType Directory -Path .macp -Force | Out-Null
$ev = Join-Path .macp ('d-evidence-' + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath .\d-evidence.zip -DestinationPath $ev
$record = Get-Content -Raw -LiteralPath "$ev/report.json" | ConvertFrom-Json
$runs = @($record.trials | ForEach-Object { Join-Path $ev $_.trial_id })
python -m macp.workspace.pilot_evidence --matrix --output "$ev/rechecked.json" @runs
if ($LASTEXITCODE -ne 0 -or (Get-FileHash "$ev/rechecked.json").Hash -ne '51349c1636159ce2b970a419216cd1a0670794b63cc2449e23be3cd81719d9cb') { throw 'Handoff evidence did not verify.' }
```

## Mid Test: software group, first question and follow-up

In terminal 1 start the independent software-group host. Its state is local, private, and reusable across restarts. CLI calls below use the default state and IPv4 loopback port 8766; if changing them, supply matching `--state` and `--url` in terminal 2. No Week 3 role, grant or database is used here.

```powershell
python -m macp.workspace.midtest serve --state .macp/midtest --provider fake
```

In terminal 2, as the local test operator. These are **example questions**, not an official exam prompt. Exact replays of the same key do not invoke the adapter again. Pick fresh keys to start a second independent group.

```powershell
$group = (python -m macp.workspace.midtest create-group --user owner --name Software --invite member --key g1 | ConvertFrom-Json).data
$gid = $group.group_id
$first = (python -m macp.workspace.midtest ask --user owner --group $gid --role lead --text 'Define the release checks.' --key q1 | ConvertFrom-Json).data
$replyId = $first.reply.message_id
$artifactId = $first.artifacts[0].artifact_id
```

`$group.roles` maps `lead / dev / qa / release` to the four stable identities in this group. The first reply's `author_id` must equal `$group.roles.lead`; another first-question role returns 409. To exercise persistence, stop terminal 1 with Ctrl-C and rerun exactly the same `serve` command before continuing in terminal 2:

```powershell
python -m macp.workspace.midtest answer --user member --group $gid --reply-to $replyId --text 'Require reviewed tests.' --key a1
python -m macp.workspace.midtest ask --user member --group $gid --role qa --text 'Which tests cover the release?' --key q2
python -m macp.workspace.midtest history --user member --group $gid
python -m macp.workspace.midtest artifact --user member --group $gid --artifact-id $artifactId
python -m macp.workspace.midtest history --user outsider --group $gid
python -m macp.workspace.midtest artifact --user outsider --group $gid --artifact-id $artifactId
```

Expected: six messages in group sequence order, including the original question and lead reply; the answer links to the original reply and question, and question 2 routes to QA. The original artifact's digest still matches its text. The last two calls return `group_scope_denied` (HTTP 403, CLI exit 1) without revealing whether a foreign ID exists. `--user` selects a local credential; it is not an acting-identity field in an HTTP request. A member client can use `--user member --token-file <private-member-file>` with only its own credential. Do not distribute the operator's multi-user token file.

The corresponding authenticated API is `POST /v1/midtest/{groups,questions,answers}` and `GET /v1/midtest/{group,history,artifact}`. The host scopes all reads to the authenticated group before constructing `AuthorizedTurn`; B can implement `GroupAdapter.reply(turn) -> AdapterReply`. The fixture uses a scripted fake. HKGAI transport, response quality and billing are **not_run**.

```powershell
New-Item -ItemType Directory -Path .macp -Force | Out-Null
python -m pytest -q tests/macp/integration/test_midtest_host.py -o junit_family=legacy --junitxml .macp/midtest-check.xml
```

The `midtest_receipt` JUnit property records the post-restart sequence, role IDs, first reply, follow-up target and artifact digest, not the text or credentials.

## Week 3: one controlled four-cell repetition

`single` runs one non-delegating `coder_v1` root (no child task, Reviewer or child budget). `coder_reviewer` uses the fixed coordinator, Coder and Reviewer graph. Merely selecting `--review-mode off` on the old host is **not** the single-agent control. The examples use `accept` for the scripted review in both team cells. Root validation is separate from a human decision to accept delivery.

Use a single pre-existing image on a local Docker engine. The preflight resolves the tag to an immutable image ID; it does not pull, build or fall back to host execution. Each command below gets a fresh work item, database, empty-note condition and the same root limits: 14 model requests, 65,536 tokens, 600 seconds. Reuse the same `$image` for all four. A new batch directory makes the entire recipe repeatable without removing anything.

```powershell
$image = python -c "from macp.workspace.fixture_host import local_docker_executor; print(local_docker_executor().image)"
if ($LASTEXITCODE -ne 0 -or $image -notmatch '^sha256:[a-f0-9]{64}$') { throw 'Local fixture image unavailable: Docker trials not_run.' }
New-Item -ItemType Directory -Path .macp -Force | Out-Null
$batch = Join-Path .macp ('week3-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $batch -ErrorAction Stop | Out-Null

python -m macp.workspace demo --provider fake --fixture inclusive-sum --pilot-mode single --repetition 0 --image $image --retain-state "$batch/sum-single"
python -m macp.workspace demo --provider fake --fixture inclusive-sum --pilot-mode coder_reviewer --review-mode accept --repetition 0 --image $image --retain-state "$batch/sum-team"
python -m macp.workspace demo --provider fake --fixture display-name --pilot-mode single --repetition 0 --image $image --retain-state "$batch/name-single"
python -m macp.workspace demo --provider fake --fixture display-name --pilot-mode coder_reviewer --review-mode accept --repetition 0 --image $image --retain-state "$batch/name-team"
```

Keep failures; do not replace or silently omit a cell. For a complete repetition, verify the file seals, run bundles, configuration fingerprint and both pairs, then render D's report:

```powershell
$dirs = foreach ($cell in 'sum-single','sum-team','name-single','name-team') {
    $runs = @(Get-ChildItem -Directory -LiteralPath "$batch/$cell/pilot" -ErrorAction Stop)
    if ($runs.Count -ne 1) { throw "Missing or ambiguous run: $cell" }
    $runs[0].FullName
}
python -m macp.workspace.pilot_evidence --matrix --output "$batch/report.json" @dirs
if ($LASTEXITCODE -eq 0) { python -m macp.evaluation.pilot "$batch/report.json" }
```

An executed but incomplete run retains its `raw.json` and `incomplete.json`; it is not an accepted result. Share **only** the four `pilot/<run_id>` directories (including their `bundle/` subdirectories) and the verified report. A full matrix validates host topology and the frozen fixtures, **not** model quality. HKGAI and DeepSeek are `not_run`.

## RFT-08: private notes on the normal authenticated host

Run the acceptance test below to create an independent temporary database, capture the actual outgoing fake requests, close and reopen the host on the same database, and write redacted evidence. The `rft08_receipts` property in the JUnit output records session and request IDs, `notes_version`, `notes_sha256` and the IDs/versions in `included_notes`, **not** the prompt, credentials or note text.

```powershell
New-Item -ItemType Directory -Path .macp -Force | Out-Null
python -m pytest -q tests/macp/integration/test_workspace_host_notes.py tests/macp/integration/test_workspace_note_artifact_privacy.py -o junit_family=legacy --junitxml .macp/notes-check.xml
```

For manual integration, launch the ordinary host on its own database (terminal 1). Do not add `--pilot-mode`. Requests to this API use the usual `Authorization: Bearer ...` and, for POST, `X-MACP-CSRF: workspace-v1` headers; the `macp.workspace request` client handles both. The owner must explicitly confirm the exact text through the private API, **not** the shared thread. The host derives actor/workspace from the token and issues the confirmation source ID itself; neither is writable in the body.

```powershell
python -m macp.workspace serve --provider fake --port 8765 --database .macp/notes-demo/host.sqlite3 --token-file .macp/notes-demo/control/member-tokens.json --execution-root .macp/notes-demo/scratch
```

| Authenticated endpoint | Example payload or query |
| --- | --- |
| `POST /v1/notes/confirm` | `{"teammate_id":"teammate_coder","note_id":"format","expected_version":0,"idempotency_key":"n1","text":"Use a short summary."}` |
| `POST /v1/notes/edit` | `{"teammate_id":"teammate_coder","note_id":"format","expected_version":1,"idempotency_key":"n2","text":"Use a short bulleted summary."}` |
| `POST /v1/notes/withdraw` | `{"teammate_id":"teammate_coder","note_id":"format","expected_version":2,"idempotency_key":"n3"}` |
| `GET /v1/notes?teammate_id=teammate_coder` | Private owner management view of the current version; do not publish its output. |
| `GET /v1/note-receipts?work_item_id=...` | Owner/claimant view of what each recorded request included; no text. A peer is denied. |

Checked sequence: v1 sent; edit to v2; reopen; fresh Coder session sends only v2; neither the other member's API access, their own Coder request, nor the Reviewer can read that Coder note. Withdrawal is v3; the next **sent** owner request contains no withdrawn note and its receipt has `included_notes: []`. Earlier receipts still identify their original versions. The Reviewer also receives its **own** authorized notes. Shared threads, events, status and exports do not contain note bodies. Pilot hosts refuse note changes and freeze the empty projection.

The negative tests make the fake worker quote its private input. After a private turn, shared events expose a notice or tool metadata, not the worker's free text; withdrawing the note does not release an old event. A Reviewer that saw private input sends only a generic revision notice to the rework Coder. For the scripted fixture, both grant and read check that a note-bearing Coder's patch matches the public script for that fixture and round before it can reach the Reviewer, even with a previously issued grant.

## Accounting after interruption, including old databases

`GET /v1/export` separates the exact `observed_model_requests` from the completed start/resume command's `reported_model_requests`. The authenticated claimant can see accounting; peers cannot. The export does not retry a request or change the old ledger.

| Evidence after reopening | Observed count |
| --- | --- |
| No model-request hold in a clean run, or a matching explicit zero-attempt receipt without contrary send evidence | `0` |
| Matching positive Coder/Reviewer receipt, or independently witnessed sends (e.g. a completed successful usage row even if the receipt was never saved) | Count each physical send once. Do not add the command count or count a matching usage row twice. |
| Only the old index-0 `unavailable` / `provider_error` row; hold only; conflicting or incomplete observations | JSON `null`, Markdown `unknown`. One unresolved request makes the exact run-wide total unknown, even if six other sends are confirmed. |

The regression interrupts the host before `remember_coder_receipt` or `remember_review_turn` and reopens the same database. It exercises a pre-send failure and a post-send failure with indistinguishable persisted rows, plus a genuine completed send without a receipt, measured Reviewer failure, two hold-only crash points and cross-identity/non-duplicating receipts. Unknown tokens and cost are not zero.

```powershell
New-Item -ItemType Directory -Path .macp -Force | Out-Null
python -m pytest -q tests/macp/integration/test_workspace_export_accounting.py tests/macp/unit/test_workspace_request_accounting.py tests/macp/integration/test_workspace_review_pipeline.py tests/macp/integration/test_workspace_control_api.py -o junit_family=legacy --junitxml .macp/accounting-check.xml
```

The `legacy_request_count` JUnit properties retain the exported count (including JSON `null`) for the compared cases.
