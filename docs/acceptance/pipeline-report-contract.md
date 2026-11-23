# Fixed Coder-Reviewer Pilot Evidence Contract

Owner: Member D. Scope: the user-approved v1.3 Week 3 comparison. This interface
validates and renders host evidence; it does not run agents, authenticate evidence,
approve a delivery, or establish that a pilot has been executed.

## Frozen comparison

Use `PilotConfig` from `macp.evaluation.pilot` with a `FixedPipelineConfig` in its
`pipeline` field. Common conditions include provider/model, tool/fixture/evaluator/
sandbox hashes and the original root request/token budget. The pipeline extension
adds profile and required-check hashes, root wall deadline, fixed/empty note hash,
and a maximum of one rework pair. Empty notes use SHA-256 of the bytes `[]`.

Only `single` and `coder_reviewer` are valid modes with this extension. Both modes
must appear once per fixture/hash/repetition, including explicit `not_run` trials.
Every trial carries the complete configuration fingerprint. The same workspace
work item cannot be reused to create an independent trial or reset the budget.

The Markdown section **Matched fixture repetitions** groups both arms by
fixture ID, fixture hash and repetition. Its completion rates use only pairs
where both arms executed. A failed, rejected, inconclusive or cancelled arm
keeps its observed outcome. A planned arm marked `not_run` leaves its pair
out of that denominator. Rates are `null` when no pair executed. The existing
per-mode metrics continue to include all executions in that mode.

Legacy configurations without `pipeline` retain their original fingerprint and
`single`/`parent_child` comparison. Existing evidence is not silently converted
into a fixed-team experiment.

## Host inputs for an executed trial

- `RunSummary` contains the actual root and every child/retry attempt, measured
  wall time, worker outcomes, trusted acceptance, handoffs and all A `Usage` rows.
  Fake and live provenance must agree with the frozen provider.
- `PipelineEvidence.workspace` supplies workspace/work-item/thread IDs and final
  claim/input revisions. Each stage also records the input revision it consumed.
- `PipelineStage` maps every recorded task to exactly one role/cycle and note
  snapshot. A single-agent run has one `single` root. A fixed-team run has a
  `coordinator` root, `coder`/`reviewer` cycle 0 and optionally cycle 1. All children
  have depth one. Retries remain attempts of their actual stage task.
- Coding stages identify their output candidate. Reviewer stages identify the
  exact candidate they received and cannot produce a replacement candidate.
  Rework starts from the previous candidate. The final coding/review/root stages
  must consume the final work-item input revision. Older stage receipts survive
  a revision instead of being rewritten.
- `AttributedOperation` contains task/attempt/generation and the captured
  `OperationObservation`. Every operation is counted once, even when several
  handoffs cite the same check. Complete tool coverage must include every check
  referenced by the recorded handoffs with matching observed fields.
- `raw_evidence_refs` contains immutable artifact IDs and hashes for the host's
  complete raw run evidence. The host resolves and authorizes these references;
  the report does not fetch them or treat a hash alone as authentication.
- The existing trial fields retain the root attempt, fixture/hash, outcome,
  reason and human interventions. A not-run trial has no fabricated run, stage
  record or root attempt.

## Acceptance and incomplete execution

An accepted trial needs the latest accepted root, complete physical-request
accounting, observed requests for executed agent stages, complete tool evidence,
raw evidence references and completed evidence-linked stages. The final root and
coding checks must inspect the exact final candidate. Review is advisory; its
prose cannot replace the independent root verdict. Proven request/token/wall
budget exhaustion prevents acceptance, including usage from failed attempts.

The final Coder must have a trusted accepted verdict. Its completing attempt
and the completing root attempt must each cite a candidate check attributed to
that attempt. Both handoffs may also cite the same supporting observation.
The report counts that operation once. Rejected and inconclusive trials retain
the observed check outcomes in the report.

Failures can stop at a prefix of the planned pipeline, including the coordinator
before any child runs. Such executions stay in the denominator without invented
children or successful reviews. Missing usage or raw evidence does not turn a
failed/inconclusive execution into a successful one. Unknown tokens, costs and
incomplete model/tool time remain unknown. Unexecuted trials are counted separately.

Each executed trial's Markdown includes root totals across all stages. The host
measures root elapsed time directly. The reporter counts each physical request
and each unique tool operation once across the root and its children, including
failed attempts. It sums measured model and tool durations independently.
Unobserved trials have no root totals. The completing attempt of each executed
agent stage must have its own request observation for the trial to be accepted.

Stage metrics retain coordinator, review, rework and retry overhead: attempt
counts, summed attempt time, observed model/tool calls, known model/tool time,
tokens, actual cost and currency. Summed work time is distinct from root wall
time. Complete zero-call coverage can establish zero call time; missing coverage
cannot. Estimates are never substituted for actual cost or tokens.

## Integration and rendering

A supplies persisted authority-checked root/stage/usage records and current input
revision. B supplies real Coder/Reviewer proposals and request observations. C
supplies candidate-bound captured tool evidence and actual container-control
results. D scores trusted evidence and renders the complete report. The current
B-only `WorkspaceTrace` has partial coverage and no wall timestamps; it cannot
be promoted into complete root usage merely by filling missing fields.

Build a validated `PilotReport`, retain its JSON next to the raw evidence and
verified run bundles, then render it with:

```text
python -m macp.evaluation.pilot .macp/pilot.json
```

The CLI validates before writing Markdown to stdout and returns nonzero for
unreadable or invalid input. Simulated reporting tests are labeled as simulated;
fake-provider trials establish mechanics only. Actual performance conclusions
require authorized real-provider runs, and real Docker results remain a separate
gate. This fixed comparison cannot isolate effects of dynamic collaboration,
memory or the workspace interface, and does not establish statistical significance.

## Remaining external prerequisites

A's workspace and the original inclusive-sum Docker repair passed the
[same-run browser comparison](week-02-d-verification.md#owner-host-browser-receipt).
The published D commit `010721e` also passed both CI Chrome cases. D later
verified all four generic repair controls and the registered text export with
[C's declared inputs and A's export bridge](week-02.md#d-verification-with-cs-declared-inputs).
On A commit `e1df252` D ran the root-plus-Coder, direct review and one-rework
scenarios for `inclusive-sum` under identical root claim limits. The same-image
run IDs and measurements are in the [workbench record](week-03-d-workbench.md#same-limits-through-the-claim-api).
The single-agent entry point and the second fixture in both modes are still
required for the paired pilot. Model-performance measurements require an approved live configuration.
[Current release results](week-03.md)
