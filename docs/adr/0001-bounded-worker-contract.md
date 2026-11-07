# ADR 0001: Offline One-Turn Worker

Date: 2026-11-07. Owner: B. Status: implemented; A must review/freeze the shared
schema. Starting checkout: `e7e0c91`. The November 4 freeze is not claimed complete.

## Problem

Importing BaseLLM failed with `ModuleNotFoundError: No module named 'docker'`:
eager model exports imported prompts and all tools. Agent and AgentManager also
imported optional RAG storage. This blocked the planned credential-free check.

## Decisions

- Make model/tool/agent exports lazy; retain public names, provider aliases and
  configuration-based registry loading. Validate optional StorageHandler types
  only when supplied, including serialized instances. Reconfigure the real
  console without replacing pytest capture streams. Keep upstream CRLF bytes.
- Use one shared, strict schema in `contracts/decisions.py`, version
  `turn-decision/0.1-draft`. B imports it; A owns review and versioning.
- FakeProvider preserves BaseLLM's generation/parser API. DurableTurnAction makes
  one logical request and returns a shared decision or typed error. Plain
  Pydantic decisions bypass ActionOutput's automatic repair. Extra fields,
  duplicate JSON, coercions, nonfinite numbers and unknown references fail.
- Pass typed context and identity through explicit `action_input_data`, avoiding
  hidden context extraction. Support Agent's `(decision, prompt)` return contract.
- Bind each Action to its assignment. Create fresh Agent/Action/memory per session,
  reject overlapping turns, and use a distinct fake provider per session. Project
  only authorized artifacts and bounded host-approved observations.

## Integration boundary

A authenticates host IDs, grants and root-budget reservations, serializes admission,
then persists decisions/failures. B's in-memory duplicate guard is not recovery.
C supplies closed object tool schemas; the schema registry cannot fetch URLs.
A/C still enforce grants, generation, paths, deadlines, budgets and sandboxing.
D consumes request IDs, observed attempts, elapsed time, versions and typed errors.
Cancel before provider entry records zero attempts; cancel after entry retains one.
Unknown tokens/cost remain null. Model claims never establish trusted acceptance.

## Consequences

The minimal imports are listed in `requirements-adapter.txt`. Shared schema review
remains pending A. [Week 1 evidence](../acceptance/week-01.md) records commands and
results. Week 2 adds runner/tool-result/handoff integration; Week 3 adds separately
persisted, charged corrections and bounded transport handling. Live providers,
Docker, durable scheduling and scoring remain outside this offline check.
Original source hashes and licenses are preserved; no Hermes code is ported.
