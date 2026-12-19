# Week 3 Member A: workspace controls

The local host is the only writer. The new commands reuse the authenticated
`macp.workspace` HTTP service; the frozen `macp` CLI, v1 contracts, and
policy are unchanged. Normal posts and all reads are model-free. The original
Coder-only service is still the default.

For the independent Mid Test host, authenticated private-note endpoints and the
four-command pilot reproduction, see [Member A host handoff](member-a-host-handoff.md).

| Action | Authenticated endpoint | Semantics |
| --- | --- | --- |
| Inspect | `GET /v1/status?work_item_id=…` | Visible work item, current root state, input hash and acknowledgement, ACL-filtered candidate/checks and advisory review, current human-review target and last decision. Unknown or inaccessible evidence is absent. |
| Clarify | `POST /v1/clarifications` | `work_item_id`, `expected_revision`, `idempotency_key`, `body` (1–512 characters, nonblank). Writes an immutable message in its current thread. At most eight unacknowledged clarifications may be pending. This does not grant a tool, dispatch work, or reopen a terminal Run. |
| Resume | `POST /v1/resume` | `work_item_id`, `expected_revision`, `idempotency_key`. The claimant may resume a verified safe boundary, on the same Run/budget/deadline. An uncertain external effect is not retry permission. |
| Human decision | `POST /v1/delivery-reviews` | See below. Requires current thread **and** candidate/check access. No client-supplied worker report, verdict, user ID or grant is accepted. |
| Export | `GET /v1/export?work_item_id=…` | Allowlisted report facts (`workspace-report/1`) plus Markdown. Excludes token material, prompts, chats, file contents, worker summaries, raw tool output and private histories. |
| New requirements after termination | `POST /v1/items` with optional `predecessor_id` | New work in the same thread, once root execution is terminal and cleanup settled. The new item is unclaimed; a new explicit claim authorizes its independent budget. |

Successful reads/writes use the existing `{"api_version":"workspace-api/1","data":…}`
envelope. Mutations require the same Bearer, same-origin/Host and
`X-MACP-CSRF: workspace-v1` checks as start/cancel. Authentication failures
are 401, unauthorized or hidden items 403, invalid DTOs 400, stale revisions or
unsafe/unavailable outcomes 409. Replaying an identical authorized key does
not repeat the action; changing its contents is a conflict. A revoked reader
does not regain evidence access through a previously successful key.

## Read, resume, export

Use the actual `work_item_id` or its bound v1 `run_id`, and the authenticated
`user_id` from the running workspace. For status/export the query must
contain exactly one of `work_item_id` and `run_id`; resume accepts exactly one
of those keys in its body. Run aliases are resolved only through a current,
visible source thread, never by opening arbitrary runtime records. Item and
Run aliases resolve to the same command receipt. The local default is
`http://127.0.0.1:8765`; use `--url` and
`--token-file` if different. Do not put bearer tokens in commands or reports.

```powershell
python -m macp.workspace status $itemId --user-id $userId
python -m macp.workspace resume $runId --user-id $userId --expected-revision $revision --idempotency-key answer-1
python -m macp.workspace export $runId --user-id $userId --output .\report.md
python -m macp.workspace export $itemId --user-id $userId --format json
```

`export` defaults to Markdown on stdout. `--output` requires a new local
filename under an existing non-linked directory; errors never replace an
existing report. A non-claimant's authorized summary omits root accounting.
Budget caps are distinct from actual usage. The report counts persisted model
request attempts once for the bound Run, even after a restart leaves a start or
resume receipt uncertain. A legacy error row with a matching zero-attempt receipt
does not prove a send. Without a receipt or independent dispatch evidence such a
row leaves the exact count unknown; a durable successful response still counts
once. An unresolved model-request hold also leaves the total unknown. The report separately counts recorded tool
dispatches. These counts do not prove every external effect completed. Pending
or uncertain dispatches keep the total request count unknown; missing token or
cost measurements stay `null` (Markdown: `unknown`).

## Deliver exactly what was checked

Read `status` immediately before review. If `data.delivery_target` is null,
there is nothing this reader may accept. For a non-null target, submit a typed
decision (not just a board label). In PowerShell, using the same authenticated
service:

```powershell
$status = (python -m macp.workspace status $itemId --user-id $userId | ConvertFrom-Json).data
$target = $status.delivery_target
if (-not $target) { throw "No current reviewed delivery is available." }
$decision = @{
    work_item_id = $itemId; expected_revision = $status.item.revision
    input_revision = $status.input_revision; input_sha256 = $status.input_sha256
    candidate_sha256 = $target.candidate_sha256; snapshot_sha256 = $target.snapshot_sha256
    check_operation_ids = @($target.coder_check_operation_ids) + @($target.root_check_operation_ids)
    decision = "accept"; idempotency_key = "human-review-1"
}
# Supply the JSON object above as the body of POST /v1/delivery-reviews.
```

Only independently checked root success on the current reviewed candidate
allows a separately authenticated acceptance to set `done`. Reviewer's
`claimed_outcome` is advisory. `reject` preserves execution history and does
not start new work. A revision change during a worker call leaves the earlier
observation attributable only to its actual input revision; new requirements
cannot be silently counted as already consumed. Historical Week 2 claims
without an observed input receipt are not retroactively marked acknowledged.

After posting a clarification, read `status` again: the post returns its stable
message receipt, not permission to run another worker. Coder and Reviewer retain
at most eight corrections in their prompts. An older correction can leave that
window only after the host records its acknowledgement; the thread keeps the
complete history. Use the current `item.waiting_reason` to choose the next action:

| Status after a correction | What the claimant can do |
| --- | --- |
| `input_superseded_resume_fresh_pair` | The old Coder has finished, its evidence is historical, and the host found enough headroom for one fresh pair. Send `resume` using the latest item revision. It uses the original Run, deadline and budget; a GET, restart or duplicate command does not create a pair. |
| `input_superseded_budget_insufficient_cancel_then_linked_item` or `input_superseded_revision_limit_cancel_then_linked_item` | The old candidate cannot be accepted, and another pair is not authorized. To continue, cancel and confirm closure, then create a linked item from the new request. |
| `input_superseded_outcome_unresolved_cancel_then_linked_item` or `superseded_tool_requires_reconciliation` | Do not replay the request or create replacement work. Request cancellation; wait for confirmed cleanup. An unobserved external outcome can keep the item blocked after restart. |
| `corrected_workflow_requires_new_item` with a terminal root and settled cleanup | The fixed Coder workflow no longer has a current prerequisite. Create a linked item from the correction in the same thread. The old Run and its evidence stay unchanged. |

For the pinned local Docker fixture, the **host** may opt into
`--fixture inclusive-sum --review-mode accept` (six Coder requests and one
Reviewer request) or `--review-mode request_changes` (one fresh pair, fourteen
requests total). `demo` authorizes the corresponding 7/14-call cap at the
initial claim; a `serve` client must authorize a sufficient budget in its own
claim. `accept` names a fake *model* scenario, not a human decision. The demo
does not fabricate delivery acceptance. No Docker image is pulled, no host
fallback is used and a test-double root check cannot enable human acceptance.
