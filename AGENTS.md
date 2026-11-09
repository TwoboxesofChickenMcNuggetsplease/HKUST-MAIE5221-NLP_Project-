# Repository instructions for coding agents

Read this file before working in this repository. Preserve it as the automatic
entrypoint for coding agents; the [contribution guide](CONTRIBUTING.md) provides
the fuller development and review workflow.

## Language and commands

- Reply to developers in Chinese unless they request another language.
- Keep all repository source, comments, prompts, configuration, documentation,
  logs, error messages, tests, and commit messages in English. Translate incoming
  requirements before writing artifacts; do not retain Han characters in files.
- Prefer Windows CMD-compatible examples and use `python` for Python commands.
  Use Python 3.11 for the supported development and verification environment.

## Mandatory project boundaries

- Build the Multi-Agent Collaborative Platform around the imported EvoAgentX
  source through explicit adapters. Put project code in `src/macp/` and its tests
  in `tests/macp/`; preserve upstream namespaces, headers, licenses, and attribution.
- Live model requests may use only explicitly configured DeepSeek or HKGAI
  endpoints and environment-provided credentials. An OpenAI-compatible SDK is a
  protocol client, not permission to use another provider. Use deterministic fakes
  for offline work; do not make live requests without authorization.
- Human-facing document artifacts must be Markdown or plain text. Do not add
  Office/PDF parsing or generation dependencies. Python and internal JSON/SQL
  configuration, contracts, and traces remain permitted implementation data.
- Deliver the CLI and backend orchestration first. Do not introduce elaborate
  frontend work or expand a weekly acceptance gate into later platform features.
- Keep each agent's context, memory, permissions, budget, and workspace isolated.
  Enforce path restrictions, bounded timeouts, and resource limits for execution;
  do not treat a local subprocess as proof of sandbox isolation.

## Contracts, reliability, and evidence

- Read the [runtime contracts](docs/contracts_v1.md),
  [implementation plan](docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md),
  and [team acceptance cards](docs/team_execution_and_acceptance.md) before
  changing shared interfaces. Member A owns shared contracts; breaking changes
  require an ADR, migration notes, and updated contract tests.
- Validate model proposals against the shared contracts. The host owns identity,
  authorization, generation, cancellation, budget reservations, persistence,
  dispatch, and task acceptance. Each worker Action makes one logical model
  request; do not hide tool loops or output-repair calls inside it.
- Keep storage transactions free of provider, tool, network, and heavy IO effects.
  Persist accepted proposals before effects and recheck current authority at
  dispatch. A worker completion claim cannot establish trusted task acceptance.
- Use strict type annotations, structured logging, and bounded error handling.
  Worker or tool failures must not terminate the orchestrator. Keep complete
  execution history in host storage; follow the plan for later reflection,
  experience-memory, and evaluation features.
- Record observed task outcomes, latency, attempts, failures, and usage. Unknown
  usage remains null. Retain each owner's original acceptance records, including
  versions, commands, environments, counts, run IDs, raw-evidence references,
  failures, and limitations. Append follow-ups instead of replacing history with
  aggregate passing counts.
- Record source adaptations in `docs/upstream/baseline_manifest.json`, preserving
  original hashes and attribution while updating retained hashes and reasons.

## Working tree and review

- Preserve unrelated local changes and repository history. Keep commits small,
  testable, and described with English Conventional Commit messages.
- Obtain explicit authorization before destructive actions, pushing branches,
  or external network mutations. Routine local inspection, edits, and offline
  verification are part of the assigned implementation task.
- Keep credentials, local environments, reference clones, runtime data, private
  transcripts, and local tool settings out of version control and distributions.
  Preserve ignores for actual tool paths such as `.codex/`, `.agents/`, `.claude/`,
  and root `CLAUDE.md` alongside `.local-settings/`.
- Verify relevant changes with the commands below. Run affected imported tests
  explicitly; report live-provider and Docker checks separately from offline
  checks. Report what changed, observed results, and remaining limitations.

```cmd
python -m pytest -q
python -m ruff check src/macp tests/macp scripts
python scripts/check_english.py
python scripts/check_project_artifacts.py
```
