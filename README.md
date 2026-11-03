# Multi-Agent Collaborative Platform

MACP is the HKUST MAIE5221 NLP project, built on an imported EvoAgentX backend.
This repository currently provides the adapted backend, project documentation,
package discovery, and a minimal CLI shell. The collaborative platform runtime
is still to be implemented.

## Start here

- [Implementation plan v1.1](docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md)
- [Team execution and acceptance cards](docs/team_execution_and_acceptance.md)
- [Repository baseline and ownership](docs/repository_baseline.md)
- [Upstream sources and attribution](docs/upstream_sources.md)
- [Technical documentation](docs/index.md)
- [Team contribution guide](CONTRIBUTING.md)

## Try the shell

Use Python 3.11 and run these PowerShell commands from your checkout root:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install 'setuptools>=64' wheel
.\.venv\Scripts\python.exe -m pip install --no-deps --no-build-isolation -e .
.\.venv\Scripts\python.exe -m macp --help
.\.venv\Scripts\python.exe -m macp --version
.\.venv\Scripts\macp.exe --help
.\.venv\Scripts\python.exe scripts/check_upstream_baseline.py
```

If the Windows Python launcher is unavailable, use `python -m venv .venv`
after checking that `python --version` reports Python 3.11. The shell has no
runtime dependencies. This installation skips dependency resolution and build
isolation. The build-tool installation above needs package-index access unless
`setuptools>=64` and `wheel` are already available locally. This lightweight setup does
not prepare the optional EvoAgentX integrations or validate live providers.

For adapter development, the broader environment described by the plan is:

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[platform,dev]'
.\.venv\Scripts\python.exe -m pytest tests/macp/unit -q
```

This second installation resolves the retained upstream base dependencies plus
the platform and development extras. Do not install the full `requirements.txt`
or the upstream `all`, `tools`, or `rag` extras for the shell. Those reference
integrations include capabilities outside the project's current scope.

Only help and version output are available. Task execution, provider adapters,
delegation, durable state, sandboxing, memory, and evaluation are future work.
The shell does not read credentials or make model requests. The settings in
[.env.example](.env.example) document the planned DeepSeek/HKGAI configuration.

## Repository layout

| Path | Role |
| --- | --- |
| `src/macp/` | Project-owned package and CLI shell |
| `evoagentx/` | Imported backend; preserve its namespace and provenance |
| `tests/macp/` | Project-owned packaging tests |
| Other `tests/` and `examples/` | Retained upstream tests, fixtures, and selected examples |
| `docs/` | Project plan, baseline notes, and retained technical references |
| `docs/upstream/baseline_manifest.json` | Source hashes, English adaptations, and intentional removals |
| `scripts/check_upstream_baseline.py` | Verify the recorded baseline adaptations |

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
