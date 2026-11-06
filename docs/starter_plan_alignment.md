# Starter Review Against Plan v1.1

Starter review: 2026-11-03. Documentation alignment: 2026-11-06.
The supplied duty plan contains the same architecture
as [the retained English v1.1 plan](multi_agent_collaborative_platform_implementation_plan_v1.1.md)
plus the [per-person acceptance cards, now v1.2](team_execution_and_acceptance.md).
The starter deliverable is an initial development repository. The later Hermes
review refines planned implementation; it does not complete the three-week MVP
or the full platform.

## Scope and current evidence

| Plan requirement | Starter treatment and evidence |
| --- | --- |
| Sections 1, 3, 4: one EvoAgentX base and pinned provenance | Retained backend namespace and full original LICENSE; source pins and adaptation reasons in `upstream_sources.md` and the baseline manifest. |
| M0: project package, CLI, imports, and source checks | `macp` help/version shell, dual-package discovery, CLI tests, and `check_project_artifacts.py`. No task commands are advertised as implemented. |
| M0: safe optional reference bootstrap | `bootstrap_references.ps1` pins the original seven references, supports read-only `-VerifyOnly`, rejects inconsistent existing clones, and never fetches/resets them. Local test doubles cover success and rejection paths without network access. Hermes is a separate research reference outside this helper. |
| Section 15.1: preserve packages and package data | Wheel/sdist tests compare every retained Python module and stock-symbol data byte-for-byte; an isolated installed wheel resolves nested module specs and runs the CLI outside the checkout. |
| Sections 2.1, 15.3: English and approved-provider configuration | English/source-ledger checks and empty-credential, DeepSeek/HKGAI-only template checks. The shell loads no provider SDK or local credentials. Runtime endpoint validation remains future work. |
| Sections 15.1, 17: deterministic test defaults | Default discovery selects `tests/macp` and excludes `sandbox`/`live`. Explicit marker selection and upstream test paths remain available. |
| Section 19: preserve member ownership and acceptance | English v1.2 cards assign seven Hermes patterns to A-D, shared contracts, weekly gates, and post-MVP memory/skills. Existing packaging/CI scaffolding is reused, not counted as completed runtime, adapter, sandbox, or fixture work. |
| Section 4.7: Hermes design references | The pinned English research report, implementation plan, source ledger, and navigation agree on modules and adoption boundaries. No Hermes runtime or copied implementation is added. |

## Necessary correction to the plan's packaging example

Section 15.1 originally showed `namespaces = false`. The actual retained backend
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
modules. The November 6 documentation revision synchronizes section 15.1 with
this verified configuration; the adaptation ledger retains the original plan's
hash and records the update.

The plan's earlier 567-file import and its statement that all MACP files were
pending describe the planning-time state. The current local adaptation ledger
accounts for 538 source records plus the supplementary duty-plan translation.
These counts measure different snapshots and must not be presented as an exact
unmodified upstream checkout.

## Hermes alignment and delivery boundaries

The [research report](research/hermes_agent_reuse_en.md) was based on static
inspection on November 4. Its November 6 documentation alignment uses the plan's
`storage/`, `messaging/outbox.py`, `telemetry/`, `evaluation/scoring.py`, and
`memory/experience.py` paths. The v1.2 cards supply detailed module ownership and
acceptance without expanding the November 2-22 delivery window.

R01-R05 refine MVP contracts. R06 reinforces the existing sandbox requirement;
R07 starts with deterministic context projection and defers model compression
until measured need. R08/R09 belong to M7 after Week 3, and R10 promotion and
evaluation remain later work. The seven original bootstrap pins and runtime
dependencies are unchanged.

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
