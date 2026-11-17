# Contributing to MACP

Read the [runtime contracts](docs/contracts_v1.md),
[implementation plan](docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md),
and [team responsibilities](docs/team_execution_and_acceptance.md) before
changing shared interfaces.

`AGENTS.md` is optional local agent configuration and is ignored by Git. Keep
shared contribution rules in this guide and the project documentation.

## Development

Use Python 3.11 and the minimal offline environment described in
[README.md](README.md). Keep project code in `src/macp/` and its tests in
`tests/macp/`. Access EvoAgentX through explicit adapters.

All source code, comments, prompts, configuration, documentation, and commit
messages must be in English. Use strict type annotations, structured logging,
and bounded error handling. A worker or tool failure must not terminate the
orchestrator.

## Project constraints

- Live model requests use only explicitly configured DeepSeek or HKGAI endpoints.
  An OpenAI-compatible SDK is a protocol client, not an additional provider.
- Human-facing artifacts use Markdown or plain text. Do not add Office/PDF
  parsing or generation dependencies.
- Keep the interface focused on the CLI and backend orchestration.
- Validate model proposals against the shared contracts. The host owns identity,
  authorization, generation, cancellation, budgets, and task acceptance.
- Keep per-session context and workspaces isolated. Code execution requires path
  restrictions, timeouts, and resource limits.
- Record observed timing, task outcomes, failures, and usage. Unknown usage
  remains null; model completion claims are separate from acceptance.
- Keep complete execution history in host storage. Follow the implementation
  plan for later experience-memory and evaluation work.

## Shared interfaces and source reuse

Keep storage transactions free of provider, tool, and network effects. Persist
accepted proposals before dispatch and recheck current authority at dispatch.
Use deterministic fakes for offline tests.

Preserve imported namespaces, source headers, attribution, and full license
notices. Record source adaptations and intentional removals in
`docs/upstream/baseline_manifest.json`; retain original hashes. Document future
ports with their source path, symbol, commit, modifications, and license.

Credentials, local environments, reference clones, runtime workspaces, traces,
and private memory do not belong in version control.

## Verification

Run checks from the repository root:

```cmd
python -m pytest -q
python -m ruff check src/macp tests/macp scripts
python scripts/check_english.py
python scripts/check_project_artifacts.py
```

Default test discovery selects `tests/macp` and excludes `sandbox` and `live`.
Distribution checks run offline. Run affected imported tests by explicit path;
the full imported suite has optional integrations and different prerequisites.
Report live-provider and Docker checks separately when those checks are run.

## Review and integration

Use member branches `A`, `B`, `C`, and `D`, or a descriptive topic name such as
`docs/update-contracts`. Keep commits small and use English Conventional Commit
messages. Describe the behavior change, verification results, and remaining
integration work in each review.

Preserve unrelated working-tree changes. Destructive operations and external
writes require the team's authorization for that operation. Publishing, pushing,
and deployment are separate from local implementation and tests.
