# Week 1: Member B Evidence

Date: 2026-11-07. Baseline: `e7e0c91`. This accepts B's offline implementation;
A's shared-contract freeze and the whole team's gate remain pending.

## Delivered

- Fixed fake BaseLLM responses with sync/async/batch API and request snapshots.
- Real Agent/Action integration returning the validated decision in Message.content.
- Strict shared decisions, typed failures, one logical request and no hidden repair.
- Authorized, bounded context; fresh sibling memory; duplicate/overlapping turn denial.
- Actual attempt/timing/version records; unavailable tokens/cost remain null.
- Cold-import checks without optional runtimes or network; missing validators fail closed.

## Reproduce

Use Windows CMD from the repository root with Python 3.11 activated. Local checks
use the ignored `.venv-b` environment (Python 3.11.15), separate from Anaconda base.

```cmd
python -m pip install -r requirements-adapter.txt "setuptools>=64" wheel pytest pytest-asyncio ruff
python -m pip install --no-deps --no-build-isolation -e .
python -m pytest -q
python -m macp.agents.demo
python -m macp.agents.demo --invalid
python -m ruff check src/macp tests/macp scripts
python scripts/check_project_artifacts.py
```

The valid demo exits 0 after one request. The invalid demo rejects a forged
permission field, exits 2 after one request and does not retry. Both dispatch
zero tools and report `task_acceptance="not_evaluated"`. They are adapter checks.
Windows socket guards allow asyncio's internal socketpair only; ordinary network
connections are denied. Cancellation before provider entry records zero attempts.

## Verification

The post-cleanup offline suite passed 124 tests in 161.63 seconds, including
72 focused B unit cases and two demo integration cases, without skips or warnings.
Ruff, source/English checks (538 baseline records and 471 English text files),
and `git diff --check` passed. Wheel/sdist checks retain every module after
removing four redundant package initializers; the installed CLI also passes
outside the checkout.

Tested runtime: Python 3.11.15, Pydantic 2.14.3, jsonschema 4.26.0, compatible SDK
2.54.0, pytest 9.2.0, pytest-asyncio 1.4.1.post1. No live client is constructed.

## Handoff and limitations

[ADR 0001](../adr/0001-bounded-worker-contract.md) records the observed import
failure, adaptations and draft schema. A confirms contracts/admission/persistence;
C supplies schemas and real tool evidence; D independently determines acceptance.
Fixed responses and host fixtures are retained in the unit tests.

Live calls, Docker, durable state, authenticated grants/reservations, repair-task
execution and hosted CI were not verified. Week 2's runner/tool-result/handoff and
Week 3's correction/retry/live smoke remain separate deliverables. Required tests
and source/attribution records are retained for later review.
