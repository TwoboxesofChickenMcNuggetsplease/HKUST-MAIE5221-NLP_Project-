# ADR 0001: One-turn worker integration

Date: 2026-11-08. Status: accepted.

## Problem

Importing the EvoAgentX worker interfaces loaded optional Docker and RAG
integrations. A deterministic worker test needs Agent, Action, and BaseLLM
without those dependencies. The worker must also return the host's shared
decision model rather than run a separate tool loop.

## Decision

Load model, tool, and agent exports on demand. Preserve public names, provider
aliases, configuration lookup, and validation of explicitly supplied storage.
Keep console configuration compatible with test capture streams.

Use the version 1 contracts in `macp.contracts.decisions`. The worker calls
`parse_decision` with an explicit host `DecisionContext`: pinned operation
policy, strict immutable tool models, reference validators, and current
authorization. Missing host validation rejects the turn.

`DurableTurnAction` makes one logical request and returns a shared decision or
a typed failure. Plain Pydantic decisions bypass automatic output repair.
Duplicate JSON keys, extra fields, coercions, nonfinite values, and invalid
references are rejected.

Create a fresh Agent, Action, and memory for each session. Bind the action to
its assignment, reject overlapping turns, and pass inputs explicitly through
`action_input_data`. Project only authorized previews and bounded observations.
Existence registries remain private; visible prompt hints are explicit host
subsets and do not grant execution rights.

## Integration

The host binds UUID4 identities, grants, and budget reservations, then persists
decisions before effects. Dispatch repeats authorization, generation, deadline,
resource, cancellation, and budget checks. The in-memory duplicate guard does
not replace durable recovery.

Tool schemas are strict, frozen `ModelProposal` subclasses with explicit
reference validators. Request records carry identity, versions, elapsed time,
observed attempts, and typed failures. Cancellation before provider entry
records zero attempts. Unknown tokens and cost remain null.

The fake-provider demo permits only a result claim. Live providers, tool
execution, and scheduling are separate integration work. See
[Week 1 results](../acceptance/week-01.md) and
[upstream sources](../upstream_sources.md) for verification and source changes.
