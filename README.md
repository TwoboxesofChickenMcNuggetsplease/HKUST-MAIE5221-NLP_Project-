# Multi-Agent Collaborative Platform

MACP is the HKUST MAIE5221 NLP project. It combines an EvoAgentX worker adapter
with shared runtime contracts, SQLite persistence, deterministic repair-task
scoring, and telemetry.

## Implementation status

| Component | Available |
| --- | --- |
| Contracts | Strict task, decision, message, budget, and evidence models |
| Storage | SQLite transactions, idempotency, recovery, and usage accounting |
| Worker | One EvoAgentX turn with a fake provider and host decision validation |
| Evaluation | Two repair fixtures and scoring against recorded check evidence |
| Telemetry | Tool observations and nullable provider usage |
| CLI | Package help/version and a separate offline worker demo |
| Tools | Declarative registry, authorising broker, bounded results, path policy |

The scheduler, Docker executor, and live-provider integration are still in
development. The tool registry, broker, and workspace path policy are
implemented and unit-tested, but no container is started: `ToolResult.timed_out`
is always false and sandbox checks are not run. The demo returns a decision to
the host; it does not execute tools or accept a repair task.

## Development setup

Use Python 3.11. Run these commands in Windows CMD from the repository root:

```cmd
python --version
python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install -r requirements-adapter.txt "setuptools>=64" wheel pytest pytest-asyncio ruff "pydantic>=2.9,<3"
python -m pip install --no-deps --no-build-isolation -e .
python -m macp --help
python -m macp --version
```

`requirements-adapter.txt` contains the imports needed by the offline worker.
The full upstream `requirements.txt` and optional `all`, `tools`, and `rag`
extras are reference configurations and are unnecessary for these checks.

The help/version CLI also works with just the build tools and a `--no-deps`
installation. Keep API keys in local configuration; `.env.example` lists the
supported DeepSeek/HKGAI settings.

## Offline worker

```cmd
python -m macp.agents.demo
python -m macp.agents.demo --invalid
```

The valid demo returns one version 1 result claim. The invalid demo supplies a
forged authority field and exits with code 2. Both make one fake request,
dispatch zero tools, and leave task acceptance unevaluated. Unknown token usage
and cost remain null.

## Tools and sandbox

`src/macp/tools/` holds the contract the worker calls and the evaluator scores:

- `registry.py` separates JSON Schema definitions from handlers; handlers are
  never projected into a prompt.
- `broker.py` checks tool authority and resource scope against the current grant
  before execution, and returns a typed `ToolResult` on refusal instead of
  raising.
- `result.py` truncates `stdout` and `stderr` at 4000 characters per stream and
  `safe_summary` at 1000.

`src/macp/sandbox/policy.py` admits only canonical workspace-relative paths that
resolve to a proper descendant of the workspace root. Traversal, absolute paths,
symlink escapes, and a root workspace raise `SandboxSecurityError`; there is no
host fallback.

The Docker image, `tmpfs` workspace, read-only root filesystem, and resource
limits are planned but not executed this week. See the
[threat model](docs/acceptance/sandbox_threat_model.md) and the
[interface examples](docs/acceptance/tool_layer_interfaces.md).

```cmd
python -m pytest -q tests/macp/unit/test_path_policy.py tests/macp/unit/test_tool_registry.py
```

## Verification

```cmd
python -m pytest -q
python -m ruff check src/macp tests/macp scripts
python scripts/check_english.py
python scripts/check_project_artifacts.py
```

Default discovery selects `tests/macp` and excludes the `sandbox` and `live`
markers. Distribution checks build a wheel and source archive offline and test
an installed wheel outside the checkout. Run imported tests through explicit
paths when changing the backend.

[Week 1 results](docs/acceptance/week-01.md) and the
[Member C record](docs/acceptance/week-01-member-c.md) record the integrated
offline checks. Live-provider, Docker, and complete task execution have
separate acceptance gates.

## Repository layout

| Path | Purpose |
| --- | --- |
| `src/macp/contracts/` | Shared host records and model proposals |
| `src/macp/storage/` | SQLite persistence and migrations |
| `src/macp/agents/`, `src/macp/adapters/` | Worker integration and fake provider |
| `src/macp/messaging/` | Bounded context projection |
| `src/macp/tools/` | Tool registry, authorising broker, bounded results |
| `src/macp/sandbox/` | Workspace path policy and resource envelope |
| `src/macp/evaluation/`, `src/macp/telemetry/` | Scoring and observed execution data |
| `tests/macp/` | Project tests |
| `evoagentx/` | Imported backend |
| Other `tests/` and `examples/` | Imported tests, fixtures, and examples |
| `docs/` | Architecture, team plan, contracts, results, and library references |
| `scripts/` | Source, language, configuration, and reference checks |

## Documentation

- [Runtime contracts](docs/contracts_v1.md)
- [Implementation plan](docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md)
- [Team responsibilities and acceptance](docs/team_execution_and_acceptance.md)
- [Repository structure and packaging](docs/repository_baseline.md)
- [Worker integration decision](docs/adr/0001-bounded-worker-contract.md)
- [Hermes design references](docs/research/hermes_agent_reuse_en.md)
- [Contribution guide](CONTRIBUTING.md)

`AGENTS.md` is optional local agent configuration, ignored by Git and excluded
from new checkouts. Shared project requirements remain in the contribution guide
and implementation plan.

## Optional source references

The reference helper manages seven pinned repositories for source reading.
To verify existing clones, use this **PowerShell command**:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap_references.ps1 -VerifyOnly
```

Running the helper without `-VerifyOnly` downloads missing references under
`.local-upstreams/`. It validates existing clones before creating new ones and
leaves inconsistent clones unchanged. Hermes is a separate research reference.

## License and sources

The imported EvoAgentX baseline is associated with commit
`e3df900662443e94dd92141be5633b040a69a70a`. The starting local snapshot includes
project edits, so it is an adapted source tree. The
[source ledger](docs/upstream/baseline_manifest.json) records original hashes,
current hashes, and intentional removals.

[LICENSE](LICENSE) includes the EvoAgentX, AFlow, and LiveCodeBench notices.
See [upstream sources](docs/upstream_sources.md) for pins and adaptations.
