# Week 1 results

Date: 2026-11-08. Branch: `B`. Integrated baseline: `93564b0`, containing
`develop` at `07f858ba84e4d85f7504be81b6067365711ddb28`.

## Delivered components

| Owner | Component | Coverage |
| --- | --- | --- |
| A | Contracts and SQLite storage | Strict proposals and host records, operation policy, atomic persistence, recovery, fencing, idempotency, and usage reconciliation |
| B | EvoAgentX worker adapter | Fake BaseLLM, one-turn Agent/Action execution, host decision validation, context isolation, request accounting, and offline demo |
| D | Evaluation and telemetry | Two hash-verified repair fixtures, trusted-check scoring, database-error handling, nullable usage, and tool-observation export |

The shared contracts, storage, scoring, and telemetry match the integrated
develop implementation. B uses the version 1 shared parser, typed tool models,
UUID4 identities, and host authorization. Private existence registries stay
out of model prompts.

## Verification

Environment: Windows, Python 3.11.15, Pydantic 2.14.3, pytest 9.2.0,
pytest-asyncio 1.4.1.post1, and Ruff 0.17.4.

The integrated implementation passed the following checks before the
subsequent documentation cleanup:

| Command | Exit | Result |
| --- | --- | --- |
| `python -m pytest -q` | 0 | 589 passed in 275.67 seconds; no skips or warnings |
| `python -m ruff check src/macp tests/macp scripts` | 0 | Passed |
| `python scripts/check_upstream_baseline.py` | 0 | 538 adaptation records verified |
| `python scripts/check_project_artifacts.py` | 0 | 538 baseline records and 504 English text files verified |
| `python -m macp.agents.demo` | 0 | One validated result claim, one fake request, zero tool dispatches |
| `python -m macp.agents.demo --invalid` | 2 (expected) | Forged authority rejected after one fake request; zero tool dispatches |

The suite includes wheel/source-archive completeness, isolated installed-wheel
checks, storage rollback/recovery, budget reconciliation, contextual tool
copies, invalid model output, cancellation, duplicate requests, and sibling
context isolation.

Documentation and repository checks after cleanup:

| Check | Result |
| --- | --- |
| Baseline, configuration, README, and distribution regression tests | 20 passed in 87.76 seconds |
| English and source-record checks | 499 text files and 538 source records verified |
| Arrow fixtures | 3 files, 9 decoded rows, no Han characters |
| Project Markdown links and fences | 70 local links verified across 11 documents |
| Project Ruff checks | Passed |

## Repair fixtures

| Fixture | Objective | Positive and negative checks |
| --- | --- | --- |
| `inclusive-sum` | Include every input number | Correct candidate passes; incorrect candidate fails the final-number assertion |
| `display-name` | Trim whitespace and preserve title case | Correct candidate passes; incorrect candidate fails title-case checks |

Handoff scoring compares submitted evidence with durable host observations
and the candidate snapshot. Failed checks take precedence over incomplete
checks. Missing or unreadable evidence remains inconclusive. Provider usage
is exported only when observed.

## Remaining integration

The complete scheduler-to-worker-to-tool repair workflow, live DeepSeek/HKGAI
calls, and Docker execution were not exercised by these offline checks. Host
admission, durable dispatch, and current-scope verification still need their
end-to-end acceptance runs. A worker completion claim alone cannot accept a task.

See [runtime contracts](../contracts_v1.md),
[worker integration](../adr/0001-bounded-worker-contract.md), and
[team responsibilities](../team_execution_and_acceptance.md).
