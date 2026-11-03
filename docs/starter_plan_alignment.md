# Starter Review Against Plan v1.1

Review date: 2026-11-03. The supplied Chinese plan contains the same architecture
as [the retained English v1.1 plan](multi_agent_collaborative_platform_implementation_plan_v1.1.md)
plus the [per-person acceptance cards](team_execution_and_acceptance.md).
The requested deliverable is an initial development repository, not the
three-week MVP or the complete platform.

## Scope and current evidence

| Plan requirement | Starter treatment and evidence |
| --- | --- |
| Sections 1, 3, 4: one EvoAgentX base and pinned provenance | Retained backend namespace and full original LICENSE; source pins and adaptation reasons in `upstream_sources.md` and the baseline manifest. |
| M0: project package, CLI, imports, and source checks | `macp` help/version shell, dual-package discovery, CLI tests, and `check_project_artifacts.py`. No task commands are advertised as implemented. |
| M0: safe optional reference bootstrap | `bootstrap_references.ps1` pins all seven references, supports read-only `-VerifyOnly`, rejects inconsistent existing clones, and never fetches/resets them. Local test doubles cover success and rejection paths without network access. |
| Section 15.1: preserve packages and package data | Wheel/sdist tests compare every retained Python module and stock-symbol data byte-for-byte; an isolated installed wheel resolves nested module specs and runs the CLI outside the checkout. |
| Sections 2.1, 15.3: English and approved-provider configuration | English/source-ledger checks and empty-credential, DeepSeek/HKGAI-only template checks. The shell loads no provider SDK or local credentials. Runtime endpoint validation remains future work. |
| Sections 15.1, 17: deterministic test defaults | Default discovery selects `tests/macp` and excludes `sandbox`/`live`. Explicit marker selection and upstream test paths remain available. |
| Section 19: preserve member ownership and acceptance | Added weekly cards are retained in English. Existing packaging/CI scaffolding is reused, not counted as completing members' runtime, adapter, sandbox, or fixture work. |

## Necessary correction to the plan's packaging example

Section 15.1 originally shows `namespaces = false`. The actual retained backend
has importable subdirectories without `__init__.py`. That setting omitted 37
Python modules from a built wheel, even though editable top-level imports passed.
The verified correction in `pyproject.toml` is:

```toml
[tool.setuptools]
include-package-data = false

[tool.setuptools.packages.find]
where = [".", "src"]
include = ["evoagentx", "evoagentx.*", "macp", "macp.*"]
namespaces = true

[tool.setuptools.package-data]
"evoagentx.tools" = ["financial_materials/stock_symbols.json"]
```

This repairs distribution completeness without renaming or changing backend
modules. The original plan is retained as a historical design document; this
note records the evidence-based adjustment rather than silently changing it.

The plan's earlier 567-file import and its statement that all MACP files were
pending describe the planning-time state. The current local adaptation ledger
accounts for 538 source records plus the supplementary duty-plan translation.
These counts measure different snapshots and must not be presented as an exact
unmodified upstream checkout.

## Acceptance boundaries

Passing starter tests proves packaging, provenance, CLI behavior, configuration
templates, and local bootstrap safety. Module-spec checks deliberately do not
execute backend initializers or optional tools. They are not Agent/Action
integration tests, provider compatibility tests, or sandbox evidence.
Reference verification also rejects Git partial/promisor configurations before
status checks and disables lazy fetching; offline tests prove these rejection
paths, not a live clone of upstreams.

A fully dependency-resolved backend environment, working provider adapters,
SQLite contracts/state, repair fixtures, Docker images/isolation, orchestration,
recovery, memory, and evaluation remain assigned future work. A dependency
lockfile and image digest must be recorded after that environment is actually
resolved; an unrelated workstation environment is not a valid project lock.
Live upstream-clone and hosted-CI results must be reported separately if run.

See [repository baseline](repository_baseline.md#starter-verification-2026-11-03)
for the actual local verification record. No commit or push is part of this fix.
