# Contributing to MACP

This repository is the HKUST MAIE5221 Multi-Agent Collaborative Platform project.
Read [AGENTS.md](AGENTS.md), the [repository baseline](docs/repository_baseline.md),
and [implementation plan v1.1](docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md)
before changing shared interfaces.

## Scope and ownership

Write project functionality in `src/macp/` and its tests in `tests/macp/`.
Use EvoAgentX through explicit adapters. Keep the imported `evoagentx` namespace,
source attribution, and complete license notices. Record required upstream
changes in [upstream sources](docs/upstream_sources.md).

The current CLI exposes help and version information. Keep implementation status
explicit in documentation; a package import or CLI check is not evidence of
working delegation, model calls, recovery, or isolated code execution.

## Development environment

Use Python 3.11. Follow the shell setup in [README.md](README.md) for dependency-free
CLI work. For backend adapters, install the retained base dependencies and the
`platform,dev` extras:

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[platform,dev]'
```

The full upstream `requirements.txt` and `all`, `tools`, and `rag` extras are
reference configurations. Do not add them to the default development or CI path.
Use fakes for deterministic tests. Keep credentials, runtime workspaces, traces,
and private memory out of version control.

## Implementation rules

- Write new code, comments, prompts, tests, and documentation in English.
- Use only DeepSeek or HKGAI for live model requests, with explicit configuration.
- Keep human-facing document artifacts in Markdown or plain text.
- Use typed interfaces and validate model decisions before executing tools.
- Keep permission checks, resource limits, and execution evidence in host code.
- Keep changes small and describe shared-contract changes before integration.

Preserve relevant technical documents as reference material and keep their
English translations accurate. Record source translations and intentional
exclusions in `docs/upstream/baseline_manifest.json`; do not claim the adapted
tree is an unmodified upstream checkout. Private original archives are recovery
material and must not be copied back into the public repository by default.

## Verification

Run the focused project checks from the checkout root:

```powershell
.\.venv\Scripts\python.exe -m macp --help
.\.venv\Scripts\python.exe -m macp --version
.\.venv\Scripts\python.exe -m pytest tests/macp/unit -q
.\.venv\Scripts\python.exe scripts/check_project_artifacts.py
.\.venv\Scripts\python.exe -m ruff check src/macp tests/macp scripts
```

The default `python -m pytest` selects only project tests and excludes `sandbox`
and `live`. Distribution tests build both archives offline and test the installed
wheel outside the source checkout. Build/test tools must already be installed;
the tests do not download runtime dependencies. The reference-bootstrap tests
exercise missing, inconsistent, and clean clones with local test doubles, not
live network clones.

Run affected upstream tests separately when changing an adapter or imported
module. Do not use `pytest tests/` as the default project gate: the retained
upstream suite includes optional integrations and different environment needs.
Real-provider and Docker-dependent checks must report their own prerequisites
and results; unavailable prerequisites mean those checks were not run.

## Review and integration

Use a branch such as `codex/describe-the-change` or the team's agreed naming scheme.
Use short English Conventional Commit messages. In each review, state the problem,
resulting behavior, commands run, actual results, and material limitations.
Keep project questions and issues in this repository. Link upstream issues only
when they concern the imported library itself.

Repository setup does not require publishing, pushing, or deploying changes.
Follow the team's explicit authorization and review process for external writes.
