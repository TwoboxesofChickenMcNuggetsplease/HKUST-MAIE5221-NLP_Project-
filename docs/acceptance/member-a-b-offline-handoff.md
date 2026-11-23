# Member A handoff to D for B's offline host adapter (2026-11-24)

This handoff continues from clean commit `2779040` on `codex/rft-12-pilot-host`. The test sends a turn through A's authenticated host, B's request builder and parser, an HTTPX MockTransport and A's persistent store. All inputs are local and synthetic. B's ZIP, course materials, environment variables and network access are unnecessary for the replay. Live HKGAI, Docker and the four-cell matrix were `not_run` in this batch. Mock HTTP status, send flags, usage and replies describe the simulator only.

The verification command below ran on clean implementation commit `a0ee2c97edc3f80e089645afff2b9885a30655f8`. It reported **124 passed, 3 deselected**. The suites covered 43 adapter and CLI tests, 18 Mid Test host tests (14 new and four existing fake tests), one new Reviewer lifecycle test, 23 existing note tests and 39 accounting and host control tests. The baseline check covered 676 entry files, including 663 protected files and 62 of 62 frozen B files. A separate two-terminal restart recorded six ordered messages, three receipts, a matching first-question brief digest and three access denials for an outsider.

The [redacted evidence](member-a-b-offline-evidence.json) contains 12 Mid Test cases, run/session/request IDs for three sends by the same Reviewer, snapshot digests, selected note references and historical accounting cases. Its SHA-256 is `723ec9e08ec6f78de8ed618872f8620c659c3f82abd8b5f78b5ceea55cf08fd9`. All 18 Coder requests excluded the Reviewer's notes. A different group member received HTTP 403 when reading the note, reading its receipts or attempting withdrawal.

## Code and environment

In the same repository, check out the local branch. To import `a-b-offline.bundle` into another clean clone, the clone needs `c3660de` and its ancestors. The delivered A branch includes this history. The following fetch reads the local bundle.

```powershell
git bundle verify .\a-b-offline.bundle
git fetch .\a-b-offline.bundle refs/heads/codex/rft-12-pilot-host
git switch --detach FETCH_HEAD
```

Use the repository's Python 3.11 / Pydantic 2 development environment with HTTPX, pytest and pytest-asyncio, as documented in the README. B's package is unnecessary. Run the following in each terminal at the repository root.

```powershell
$py = if (Test-Path .macp/pr24-venv/Scripts/python.exe) { (Resolve-Path .macp/pr24-venv/Scripts/python.exe).Path } else { (Get-Command python).Source }
$env:PYTHONPATH = (Resolve-Path src).Path
$state = '.macp/d-b-midtest'
```

## Run the offline suite

```powershell
& $py scripts/verify_b_host_offline.py
```

The script checks the frozen baseline, then runs the selected B unit tests, authenticated mock host, existing fake host, new and existing note tests, and historical accounting and control regressions. Pytest uses separate temporary state and excludes the `sandbox` and `live` markers. Each invocation creates a fresh `.macp/d-b-offline-*` directory. Share only the printed `evidence.json` from a successful run. Databases, credentials, state directories, raw requests, replies, logs and JUnit reports stay local.

To isolate a failure, run the relevant suite below.

```powershell
& $py -m pytest -q tests/macp/integration/test_midtest_b_host.py
& $py -m pytest -q tests/macp/integration/test_workspace_reviewer_note_lifecycle.py
& $py -m pytest -q tests/macp/integration/test_workspace_export_accounting.py tests/macp/unit/test_workspace_request_accounting.py
```

## Start the host, create a group and resume after a restart

In terminal 1, select `b-mock` to exercise B's adapter. Omitting `--provider` selects `fake`.

```powershell
& $py -m macp.workspace.midtest serve --provider b-mock --state $state --port 8766
```

In terminal 2, use the same repository and environment settings. The following examples use synthetic questions.

```powershell
$client = @('--state', $state, '--url', 'http://127.0.0.1:8766')
$group = (& $py -m macp.workspace.midtest create-group @client --user owner --name Software --invite member --key software-1 | ConvertFrom-Json).data
$gid = $group.group_id
$first = (& $py -m macp.workspace.midtest ask @client --user owner --group $gid --role lead --text 'Which release checks do we need?' --key question-1 | ConvertFrom-Json).data
$reply = $first.reply.message_id
$artifact = $first.artifacts[0].artifact_id
$first.receipt | Select-Object outcome,transport,target_role,history_count,artifact_ref_count
```

The first receipt should show `publishable_text / httpx_mock / lead / 0 / 0`. To test exact text handling, supply `--text-file .\synthetic-question.txt` in place of `--text`. Use an explicitly selected regular UTF-8 file without a BOM. Both inputs preserve surrounding whitespace and CRLF/LF and reject whitespace-only text. A question is limited to 2,048 characters and 8,192 UTF-8 bytes. A reply at exactly 16,384 UTF-8 bytes can be published. A larger reply is rejected in full. Keep credentials and private material out of question files.

Stop terminal 1 with Ctrl-C and restart it with the same command and `$state`. Keep the variables in terminal 2.

```powershell
& $py -m macp.workspace.midtest answer @client --user member --group $gid --reply-to $reply --text 'Require reviewed tests.' --key answer-1
& $py -m macp.workspace.midtest ask @client --user member --group $gid --role qa --text 'What is the second check?' --key question-2
& $py -m macp.workspace.midtest history @client --user member --group $gid
& $py -m macp.workspace.midtest artifact @client --user member --group $gid --artifact-id $artifact
& $py -m macp.workspace.midtest receipts @client --user member --group $gid
& $py -m macp.workspace.midtest history @client --user outsider --group $gid
& $py -m macp.workspace.midtest artifact @client --user outsider --group $gid --artifact-id $artifact
& $py -m macp.workspace.midtest receipts @client --user outsider --group $gid
```

The first five commands should succeed. Each of the final three returns HTTP 403 and CLI exit code 1. The first author is the group's stable `$group.roles.lead`. The follow-up remains bound to that question, and question two routes to QA. An identical completed command and key from the same member replays the stored result without a new adapter call. Use a fresh state directory in both terminals for a separate experiment and retain the original state. `--user` chooses local credentials. The server authenticates every request.

## Host and adapter evidence

- The software group uses `lead/dev/qa/release`. Week 3 uses `coder/reviewer`. The host authorizes the group, member and target message before constructing an ordered window of up to 16 messages. Cross-window follow-ups retain their original question and target. It excludes the current message by ID, preserving other messages with identical text. Human questions and answers map to `user`. Replies carry their actual role. Artifact context contains at most 32 opaque IDs from selected same-group messages, without reading bodies or resolving paths.
- B returns candidate text and allowlisted diagnostics. The host commits the receipt, validated reply and host-created artifact in one transaction. A successful question creates a predictably named brief containing its original text. An answer creates no additional brief. References to role transfer, file publication or permission changes in model text cannot trigger actions. Empty, truncated, failed and oversized replies are withheld. Authenticated `GET /v1/midtest/receipts?group_id=...` returns group-scoped receipt metadata. It accepts `after` (input message sequence) and `limit`.

| Host observation | Persistence and replay |
|---|---|
| `preflight_not_sent`, zero attempts, sent=false | No role reply or artifact. The same key replays the unsent result. |
| `send_unknown`, one attempt, sent=null, no response headers | The unknown receipt remains readable. Replaying the same key or trying another key for an unresolved turn in that group returns 409. |
| `http_response`, mock response headers received without publishable text | The host records status, errors and available usage. An HTTP 200 alone does not publish a reply. |
| `publishable_text`, 2xx, stop, complete text within bounds | The host publishes the original text to the authorized group. Same-key replay and readback after restart make no additional request. |
| Dispatch recorded, interrupted before committing the result | `no_adapter_receipt`, receipt=null. Even if the test observed a mock response, the host has insufficient evidence to report zero or one send. Uncommitted replies and briefs roll back. No automatic retry occurs. |

The authenticated Reviewer test confirms v1, edits it to v2, closes and reopens the same database, then inspects the new session's actual fake-provider request. After withdrawal it inspects the next send. Each stage checks the run, session and request IDs, version, authorized snapshot digest and selected references. Coder requests exclude Reviewer notes, and other group members cannot read them. Earlier receipts retain their original facts after withdrawal. The test uses state separate from the four-cell matrix.

Historical accounting is independent of the new Mid Test receipts. Proof of no send yields zero. Durable send evidence counts each physical request once. An ambiguous legacy row alone yields JSON `null`, rendered as `unknown`. The script reruns interruption and deduplication regressions.

## Source and inherited coverage

The verified `B-to-A-Week3-2026-11-23.zip` SHA-256 is `ed5ef5084798c17549bb95cb0e16025d9796a7964c05c327eb5762821e899583`. Implementation and tests came from `02-mid-test-hkgai-adapter.patch` (`0241d7cfa9956c32693bb92bea35e4c362080593e1221cee296e185d8702bf8e`). The original Git LF blobs had SHA-256 `68015319f0b1f3d7c600fe67c1a4a78d9c348c9439492495dab7c2cc5f1a2301` for `hkgai.py` and `a825c80c0b1da07daf50c379abc10a3701de3c305370ece9a712fa3b2a525ade` for its tests. B's request builder, parser and classification logic run inside `macp.workspace` using synthetic role prompts, explicit mock settings and a required MockTransport. The offline port retained 28 adapter scenarios and added offline and CLI boundary tests. It omitted B's live entry point and its two live-smoke CLI cases.

The handoff did not apply `01-week3-note-readback.patch`. It retained existing note authorization, frozen files, matrix and historical accounting behavior. The four-cell evidence in the [previous host handoff](member-a-host-handoff.md) came from the 2026-11-23 Docker runs with the fake model and empty notes. The earlier report SHA-256 is `51349c1636159ce2b970a419216cd1a0670794b63cc2449e23be3cd81719d9cb`.
