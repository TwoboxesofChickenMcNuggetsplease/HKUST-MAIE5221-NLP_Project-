# Multi-Agent Collaborative Platform

MACP is the HKUST MAIE5221 NLP project, built on an imported EvoAgentX backend.
This repository provides the adapted backend, shared runtime contracts, durable
SQLite persistence, deterministic evaluation and telemetry, a minimal CLI shell,
and an offline one-turn EvoAgentX worker. The full scheduler and tool-execution
runtime remain to be implemented.

## Start here

- [Implementation plan v1.1 with Hermes addendum](docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md)
- [Team execution and acceptance v1.2](docs/team_execution_and_acceptance.md)
- [Hermes Agent reuse research](docs/research/hermes_agent_reuse_en.md)
- [Repository baseline and ownership](docs/repository_baseline.md)
- [Starter review and plan alignment](docs/starter_plan_alignment.md)
- [Upstream sources and attribution](docs/upstream_sources.md)
- [Technical documentation](docs/index.md)
- [Team contribution guide](CONTRIBUTING.md)
- [Team Week 1 evidence](docs/acceptance/week-01.md)
- [Shared runtime contracts](docs/contracts_v1.md)
- [Offline worker integration ADR](docs/adr/0001-bounded-worker-contract.md)

The November 6 documentation revision maps Hermes designs to the existing
MACP modules and team assignments. Tool registration, bounded children, strict
decision correction, completion delivery, and evidence-linked handoffs refine
the MVP. Skills and layered memory remain later M7 work. The source review adds
no runtime dependency or completed implementation claim.

## Try the shell

Use Python 3.11 and run these Windows CMD commands from your checkout root.
Check the Python version before creating the environment:

```cmd
python --version
python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install "setuptools>=64" wheel
python -m pip install --no-deps --no-build-isolation -e .
python -m macp --help
python -m macp --version
python scripts/check_upstream_baseline.py
```

Keep the environment activated for subsequent Python commands. The shell has no
runtime dependencies. This installation skips dependency resolution and build
isolation. The build-tool installation above needs package-index access unless
`setuptools>=64` and `wheel` are already available locally. This lightweight setup does
not prepare the optional EvoAgentX integrations or validate live providers.

For adapter development, the broader environment described by the plan is:

```cmd
python -m pip install -e ".[platform,dev]"
python -m pytest tests/macp/unit -q
```

This second installation resolves the retained upstream base dependencies plus
the platform and development extras. Do not install the full `requirements.txt`
or the upstream `all`, `tools`, or `rag` extras for the shell. Those reference
integrations include capabilities outside the project's current scope.

The main CLI still exposes only help and version. An independent offline worker
demo is available below. Shared contracts, SQLite storage, deterministic scoring,
and telemetry have offline component checks. Scheduler integration, live provider
adapters, delegation, sandboxing, and memory remain future work.
The shell does not read credentials or make model requests. The settings in
[.env.example](.env.example) document the planned DeepSeek/HKGAI configuration.

## Try the offline worker

With a Python 3.11 environment activated, run these Windows CMD commands from
the repository root. The small dependency file enables the real Agent/Action/
BaseLLM interfaces without installing Docker, RAG or LiteLLM integrations:

```cmd
python -m pip install -r requirements-adapter.txt "setuptools>=64" wheel
python -m pip install --no-deps --no-build-isolation -e .
python -m macp.agents.demo
python -m macp.agents.demo --invalid
```

The valid example makes one fixed fake request and returns a strictly validated
decision. The invalid example deliberately supplies an authority field and
returns exit 2 after one request. Neither example dispatches tools or establishes
task acceptance. Unknown provider usage and cost remain null. No credentials or
live model client are used. B uses the shared version 1 decision contracts and
host-supplied policy, typed tool registries, and authorization. The demo permits
only a result claim with empty evidence; see the ADR and Week 1 record above.

## Verify the offline implementation

For the complete offline suite, install the minimal adapter imports alongside
the build and test tools, including Pydantic 2 for shared contract validation.
The earlier `--no-deps` shell installation does not install these dependencies;
optional backend integrations remain unnecessary:

```cmd
python -m pip install -r requirements-adapter.txt "setuptools>=64" wheel pytest pytest-asyncio ruff "pydantic>=2.9,<3"
python -m pytest -q
python scripts/check_english.py
python scripts/check_project_artifacts.py
python -m ruff check src/macp tests/macp scripts
```

The tests build a wheel and source archive offline, compare their backend source
and runtime data with the checkout, and install the wheel without dependencies
in an isolated environment. They check nested module discovery and CLI behavior
outside the source tree, not just top-level imports. Separate adapter tests
exercise real Agent execution with fake responses. Default pytest discovery is limited
to `tests/macp` and excludes `sandbox` and `live`; upstream tests remain available
through explicit paths. Windows CI also exercises the PowerShell reference
bootstrap with local test doubles, without downloading reference repositories.

## Optional pinned references

The M0 source-reading helper is available separately from runtime installation.
These are **PowerShell commands**:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap_references.ps1 -VerifyOnly
# Explicitly download missing reference clones when needed:
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap_references.ps1
```

The first command fails read-only if a reference is missing or inconsistent.
The second needs network access and creates full-history clones under the ignored
`.local-upstreams/` directory. Existing clones must already have the pinned
commit, official `upstream` remote, and clean state; they are never fetched,
reset, or overwritten automatically. These clones are reading material, not
extra orchestrators installed into the MACP environment.

The helper covers the original seven references. Hermes is a separate pinned
research reference documented in the source ledger and is not cloned by this
helper or installed into the project environment.

## Repository layout

| Path | Role |
| --- | --- |
| `src/macp/` | CLI shell, shared decision proposal, fake adapter and bounded one-turn worker |
| `evoagentx/` | Imported backend; preserve its namespace and provenance |
| `tests/macp/` | Offline packaging, provenance, adapter, context and safety tests |
| Other `tests/` and `examples/` | Retained upstream tests, fixtures, and selected examples |
| `docs/` | Project plan, baseline notes, and retained technical references |
| `docs/upstream/baseline_manifest.json` | Source hashes, English adaptations, and intentional removals |
| `scripts/check_upstream_baseline.py` | Verify the recorded baseline adaptations |
| `scripts/check_project_artifacts.py` | Check provenance, English artifacts, and starter configuration |
| `scripts/bootstrap_references.ps1` | Safely prepare or verify optional pinned reference clones |

## Development boundaries

Repository text, including retained source comments and documentation, is English.
Duplicate language copies and unrelated demos/assets have been excluded. Live model requests must use configured
DeepSeek or HKGAI endpoints. Human-facing document artifacts are Markdown or
plain text. Follow [AGENTS.md](AGENTS.md) and the implementation plan when adding
runtime behavior. Imported tutorials and provider integrations are reference
material; their presence does not establish approved project behavior.

## Attribution and license

The imported EvoAgentX baseline is associated with upstream commit
`e3df900662443e94dd92141be5633b040a69a70a`. The copied local snapshot also contains
prior project changes; it is not claimed to be an exact checkout of that commit.
The adaptation ledger records original hashes, translated or replaced files,
and deliberate exclusions. The complete pre-cleanup snapshot is backed up privately;
it is not included in Git history as an unmodified import.

The original [LICENSE](LICENSE), including EvoAgentX, AFlow, and LiveCodeBench
notices, remains intact. See [upstream sources](docs/upstream_sources.md) for
source pins and reuse boundaries. The platform distribution is `macp-platform`;
the imported Python package keeps the name `evoagentx`.
