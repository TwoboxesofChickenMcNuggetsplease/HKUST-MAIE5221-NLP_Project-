# Team Execution and Acceptance Cards

English translation of the additional section 19.3 supplied with the team's
Chinese duty plan. The shared architecture, constraints, dates, and weekly
allocation remain in [implementation plan v1.1](multi_agent_collaborative_platform_implementation_plan_v1.1.md#19-three-week-mvp-execution-and-team-ownership).
The duplicate Chinese plan is excluded from the English-only repository; its
pre-cleanup copy remains in the private local backup.

These are future implementation contracts, not completed work. Paths and test
module names may be aligned with the final layout without weakening acceptance
behavior. Commands assume Python 3.11, installed development dependencies, and
the repository root. Each card requires its deliverables, passing checks, and
evidence. Existing starter packaging and CI configuration should be reused and
verified rather than implemented again.

## Week 1: Contracts and Risk Checks (2026-11-02 to 2026-11-08)

### Member A: Runtime and Integration

- Deliver an ADR recording the repository root, baseline commit, and MVP scope;
  Task, Attempt, AgentSession, Grant, Message, Artifact, and TurnDecision contracts
  in `src/macp/contracts/`; and minimal SQLite initialization with a schema version.
- Test illegal state transitions, unknown fields, invalid IDs, and duplicate
  `client_request_id` values. Duplicate submissions return the same run/task
  identity. Tasks and their events can be stored and read back. Both packages
  import and CLI help works.
- Verify: `python -m pytest -q tests/macp/unit/test_contracts.py tests/macp/unit/test_store.py tests/macp/unit/test_idempotency.py`; `python -m macp --help`.
- Record the ADR link, schema version, baseline commit, exit codes, and CI link
  in `docs/acceptance/week-01.md`.

### Member B: EvoAgentX and Model Adapter

- Deliver a deterministic fake provider, pinned Agent/Action/BaseLLM integration
  check, strict TurnDecision parser, and adapter contract tests.
- Accept valid decisions; reject missing fields, unknown fields, invalid
  recipients, and incorrect enum values. One Action issues one logical model
  request. Tests need no credentials and make no network requests.
- Verify: `python -m pytest -q tests/macp/unit/test_provider_adapter.py tests/macp/unit/test_turn_action.py`.
- Retain test output, fixed fake responses, and pinned-interface checks. For any
  incompatibility, include an ADR and its impact.

### Member C: Tools and Isolation

- Deliver a Docker feasibility record, tool allowlist, workspace boundaries,
  CPU/memory/timeout/output limits, short threat model, path policy, and negative tests.
- Record `docker version` and target-runtime availability. Authorized workspace
  paths pass; traversal and unauthorized paths fail. If Docker is unavailable,
  mark isolation unverified; local subprocess tests cannot replace sandbox acceptance.
- Verify: `docker version`; `python -m pytest -q tests/macp/unit/test_path_policy.py`.
- Record the environment, threat model, allowlist, test results, image-build
  feasibility, and unresolved risks in the Week 1 acceptance record.

### Member D: Evaluation, Observability, and CI

- Deliver at least two fixed Python repair fixtures, each with an objective,
  initial files, public tests, and independent expected outcome; contract/package/CLI
  CI checks; and metric definitions.
- Fixtures are repeatable: correct solutions pass and intentionally incorrect
  solutions fail. CI uses Python 3.11. Metrics cover outcome, elapsed time,
  attempts, tool exit status, and provider usage only when actually supplied.
- Verify: `python -m pytest -q tests/macp/unit/test_fixture_registry.py tests/macp/unit/test_packaging.py`.
- Retain fixture manifests/hashes, scoring rules, a CI link, metric definitions,
  and at least one intentionally incorrect solution's failure output.

## Week 2: End-to-End Vertical Slice (2026-11-09 to 2026-11-15)

### Member A: Runtime and Integration

- Deliver durable intake, dispatch, parent-child delegation bounded at depth one,
  message/artifact handoff, and idempotent command handling.
- A fake-worker run produces one root and one child. Replaying intake creates
  no duplicates. The parent reads the child's terminal status and artifact
  references. Delegation beyond the depth limit is denied with a recorded reason.
- Verify: `python -m pytest -q tests/macp/integration/test_parent_child_flow.py tests/macp/unit/test_idempotency.py`.
- Retain CI output, root/child IDs, the trace, SQLite checks, and depth-denial events.

### Member B: EvoAgentX and Model Adapter

- Deliver the single-turn runner, authorized context projection, model-output to
  TurnDecision mapping, child completion handoff, and available timing/usage attribution.
- The fake provider drives a fixture through the CLI. Every decision is validated.
  Children receive only authorized context. Missing provider usage is not replaced
  with fabricated token or cost fields.
- Verify: `python -m pytest -q tests/macp/integration/test_fake_provider_run.py tests/macp/unit/test_context_projection.py`.
- Retain CLI output, model-request counts, context-denial tests, traces, and handoffs.

### Member C: Tools and Isolation

- Deliver private workspaces, file read/write brokering, isolated Python/test
  execution, timeout/output limits, cleanup, and typed tool results.
- Authorized operations pass; out-of-scope paths and unauthorized commands fail.
  Timeout terminates execution and cleans temporary workspaces as specified.
  Results record exit code, elapsed time, and timeout status.
- Verify: `python -m pytest -q tests/macp/integration/test_tool_broker.py tests/macp/integration/test_workspace_isolation.py`.
- Retain the image digest, configuration, allow/deny results, timeout and cleanup
  logs. If Docker checks do not pass, mark isolation not run; fake tools are not a substitute.

### Member D: Evaluation, Observability, and CI

- Deliver end-to-end tests for success, model failure, tool failure, denied
  access, and missing credentials, plus structured run summaries.
- Each scenario is repeatable. Summaries include outcome, time, attempts, tool
  exit code, and actual provider usage. At least one trace links a fixture to its
  final Markdown handoff. Failures also produce records.
- Verify: `python -m pytest -q tests/macp/integration`.
- Retain CI results, JSON summaries, Markdown handoffs, and failure traces,
  each attributable to a run ID.

## Week 3: Recovery and Release Evidence (2026-11-16 to 2026-11-22)

### Member A: Runtime and Integration

- Deliver restart reconciliation, cancellation generation fencing,
  `status`/`resume`/`report` CLI commands, architecture notes, and known limitations.
- After durable submission and a host restart, work is explicitly recovered or
  failed. Old-generation results are rejected; late results cannot complete
  cancelled work. Repeated resume requests are idempotent.
- Verify: `python -m pytest -q tests/macp/integration/test_restart_recovery.py tests/macp/integration/test_cancel_fencing.py`.
- Retain before/after run IDs and generations, stale-result denials, CLI output,
  and an explicit list of unsupported recovery situations.

### Member B: EvoAgentX and Model Adapter

- Deliver bounded retry/error mapping, an evidence-citing coordinator acceptance
  turn, and an optional live DeepSeek/HKGAI smoke record.
- Retry only configured retryable errors within the limit. Exhaustion is a traced
  failure. Summaries cite real test commands/results. With credentials, verify a
  live request/tool-result round trip; otherwise mark live verification not run.
- Verify: `python -m pytest -q tests/macp/unit/test_retry_policy.py tests/macp/integration/test_handoff_review.py`. Run any authorized live smoke separately.
- Retain retry/failure traces, evidence citations, and explicitly fake/live run
  labels. Never describe fake-provider results as real-service verification.

### Member C: Tools and Isolation

- Deliver hardening checks for timeout, malformed input, workspace escape,
  cancellation cleanup, and process-tree/container termination.
- No execution process remains after timeout/cancellation. Tools cannot access
  unauthorized paths. Malformed input yields typed errors without leaking host
  contents. Document actual container configuration and isolation boundaries.
- Verify: `python -m pytest -q tests/macp/integration/test_tool_timeout.py tests/macp/integration/test_tool_cancellation.py tests/macp/integration/test_workspace_escape.py`.
- Retain cleanup records, denials, malformed-input results, and isolation limitations.

### Member D: Evaluation, Observability, and CI

- Deliver the descriptive single-agent versus parent-child fixed-fixture pilot,
  clean-environment reproduction steps, and final acceptance report.
- Record outcome and budget for each fixture/mode. Failures count in the
  denominator. Report every run ID, provider/model, configuration, budget, failure,
  and not-run check. Do not claim statistical significance from a small sample.
  Reproduce the CLI demonstration from a clean environment.
- Verify: `python -m pytest -q tests/macp`, then follow the clean-environment
  fake-provider demonstration steps recorded in `docs/acceptance/`.
- Retain all run records, raw traces, pass/fail/not-run checklist, reproduction
  commands, and final Markdown handoff. Separate live and deterministic evidence.

## Evidence Archive

Record weekly card outcomes, exit codes, demonstration run IDs, and unresolved
issues in `docs/acceptance/week-01.md`, `week-02.md`, and `week-03.md` when those
artifacts are implemented. Store raw runs in `.macp/runs/<run-id>/` or the agreed
equivalent. Do not commit credentials or private transcripts. Planned tests and
commands can be marked passing only after they actually run successfully.
