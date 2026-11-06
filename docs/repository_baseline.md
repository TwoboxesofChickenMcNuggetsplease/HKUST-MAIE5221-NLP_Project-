# Repository baseline and ownership

## Current scope

This cleanup establishes a project-facing base for the Multi-Agent Collaborative
Platform. It replaces inherited maintenance and branding entry points while
preserving backend functionality and attribution. Chinese comments, descriptions,
and relevant explanations are translated into English. Duplicate translations,
promotional media, and unrelated isolated demos are excluded.

The runnable project surface is a package and CLI shell with `--help` and
`--version`. This is part of the foundation described by milestone M0, not a
claim that M0 or the platform is complete. The full implementation contract is
[plan v1.1](multi_agent_collaborative_platform_implementation_plan_v1.1.md).

The November 6 technical addendum incorporates the pinned
[Hermes reuse review](research/hermes_agent_reuse_en.md) and
[team execution and acceptance v1.2](team_execution_and_acceptance.md).
It specifies tool registration, bounded children, strict output contracts,
durable completions, and evidence-linked handoffs. Progressive skills and
layered memory remain M7 work after the three-week MVP. These are implementation
assignments; the current runnable surface remains the CLI shell.

| Available in the base | Deferred implementation |
| --- | --- |
| `macp-platform` distribution and `macp` Python namespace | Runtime contracts, SQLite state, and scheduler |
| Imported `evoagentx` package | Validated one-turn worker and approved-provider adapters |
| Help/version CLI and packaging checks | Task execution, delegation, messages, and handoffs |
| Source provenance and preservation checks | Tool broker, Docker isolation, and permission enforcement |
| Project setup and contribution documentation | Recovery, cancellation, memory, and evaluation |

The starter follow-up adds the safe optional M0 reference-bootstrap helper,
distribution-completeness tests, and offline test defaults. See the
[starter plan-alignment record](starter_plan_alignment.md) for the correction
to the plan's package-discovery example and the remaining environment gates.

No runtime, isolation, model-provider, or task-completion result follows from the
shell checks. Model credentials and Docker are unnecessary for the current shell;
they become prerequisites for the corresponding future acceptance checks.

## Source and platform boundaries

| Location | Ownership and intended use |
| --- | --- |
| `src/macp/` | Project-owned code, starting with the CLI shell |
| `tests/macp/` | Project-owned deterministic checks |
| `evoagentx/` | Imported EvoAgentX implementation; retain imports and attribution |
| Other `tests/` and selected `examples/` | Imported tests and fixtures; runtime dependencies retained |
| `docs/api/`, `docs/modules/`, `docs/tutorial/` | Upstream library reference documentation |
| `docs/upstream/baseline_manifest.json` | Original hashes and exact adaptation/removal records |
| `docs/team_execution_and_acceptance.md` | Current v1.2 team assignments, module ownership, and weekly evidence gates |
| `docs/research/hermes_agent_reuse_en.md` | Pinned static Hermes design review with proposed adaptations and limitations |

The platform owns its eventual task, message, permission, persistence, and budget
contracts. EvoAgentX supplies selected agent/action/model interfaces behind
adapters. Its workflow executor is not already a durable platform scheduler.
Do not install additional orchestrators as nested runtimes to satisfy the plan.

## Branding and provenance

Project entry points use MACP: the README, contribution guide, issue templates,
environment template, distribution metadata, and documentation site settings.
The imported `evoagentx` namespace and version remain unchanged because code
depends on them. Source references and upstream names remain where they identify
the origin of code, interfaces, or documentation.

The complete root `LICENSE` is retained, including the EvoAgentX, AFlow, and
LiveCodeBench notices. Replacing a logo, maintenance email, promotional banner,
or community link does not remove the obligation to preserve these notices.
See [upstream sources](upstream_sources.md) for pinned references and reuse status.

The working baseline was copied from the existing project directory rather than
downloaded anew. It includes earlier local project edits and dependency changes.
The recorded upstream EvoAgentX commit is therefore provenance, not proof that
every copied file matches that upstream checkout. The adaptation check uses
the local snapshot records and hashes of retained or translated files:

```powershell
python scripts/check_upstream_baseline.py
```

Original copies remain in the verified private pre-commit ZIP, including
replaced configuration, untranslated material, and excluded optional artifacts.
The public ledger records source hashes and reasons; it does not bundle the
non-English originals. No commit claims to be the complete unmodified import.

## Dependencies and configuration

The help/version shell uses the Python standard library and can run after an
editable installation with dependency resolution disabled. Package building still
requires the declared `setuptools` and `wheel` build tools.

The root packaging configuration retains upstream base dependencies and extras,
and adds a small `platform` extra for planned Docker/HTTP/text-retrieval adapters.
The broader `platform,dev` environment is for adapter work. The complete
`requirements.txt` and the upstream `all`, `tools`, `rag`, and other optional extras
are retained reference configurations, not required shell dependencies. Some
contain integrations outside the project's document and provider constraints.

Package discovery includes the backend's implicit namespace directories. Only
the two public Python namespaces and explicitly listed runtime data enter the
wheel. The stock-symbol JSON is retained because the imported finance tool
loads it from its installed package, even though that tool is not a MACP feature.

The project configuration template names only DeepSeek and HKGAI. Obtain HKGAI's
endpoint and model from the institution. The shell neither loads `.env` nor
performs model calls; endpoint validation and credential handling belong to the
future provider adapter. Keep real secrets in ignored local configuration.

## Automation and verification

The previous upstream workflows are excluded from `.github/workflows/`.
In particular, the inherited documentation workflow could force-publish a site
on main/master pushes. The project base has no documentation deployment action.
The active checks target project packaging and CLI behavior instead of installing
the full upstream requirements and running all imported integrations.

Use `python -m pytest -q` for the project unit checks and run affected upstream
tests separately when adapters change. Default collection selects only
`tests/macp` and excludes `sandbox` and `live`; either marker can be selected
explicitly when its future test prerequisites are met. Report fake-provider,
live-provider, and Docker checks separately when they are implemented.

`scripts/check_project_artifacts.py` combines English/source-ledger checks with
starter configuration-template checks. The active workflow runs these gates
and packaging regressions on Python 3.11 for Linux and Windows; hosted runs still
require a future push. `scripts/bootstrap_references.ps1` is an optional source
reading helper, not an automatic test or runtime dependency. Its `-VerifyOnly`
mode creates nothing; normal mode clones only missing references after all
existing entries pass verification. Interrupted new clones require manual
inspection and are not automatically reset or deleted.

Verification rejects shallow and partial/promisor Git repositories before
checking their working tree, and disables lazy fetching for each Git invocation.
The tests use local repositories and fake Git only; they do not contact pinned
upstreams.

That bootstrap contract covers the original seven references. The separate
Hermes reading clone is outside the MACP checkout and is not managed by the
helper. Adding a research citation does not add an installation or clone step.

This cleanup preserves the original repository identity and the source project
directory. It does not push commits or publish a package or documentation site.
Next work should freeze the Week 1 domain contracts and prove the one-turn
EvoAgentX adapter against a deterministic fake provider.

## Starter verification (2026-11-03)

Verified locally with Python 3.11.5:

- All 538 source-snapshot entries are accounted for as retained, translated,
  replaced, or intentionally removed; current-file hashes are verified.
- The dependency-free editable shell passes the focused project tests, including
  packaging/CLI, adaptation-ledger, test-selection, configuration-template,
  and reference-bootstrap safety cases. The local test tools include
  `pytest-asyncio` and Ruff; they are separate from backend dependencies.
- A built wheel installs into a separate clean virtual environment without
  runtime dependencies. Both package imports and CLI help/version work outside
  the checkout with Python's isolated import mode.
- Wheel contents include only `macp`, `evoagentx`, and distribution metadata,
  including the complete unchanged original license.
- Regression checks compare every retained backend/MACP Python file byte-for-byte
  in wheel/sdist artifacts, include stock-symbol runtime data, reject synthetic
  credential/local-cache sentinels, and rebuild a complete wheel from the sdist.
  The earlier namespace-discovery configuration fails the new completeness test
  with the 37 omitted modules; the corrected configuration passes it.
- Installed-wheel module specs and resources resolve inside the clean environment
  without executing backend initializers. This is distribution evidence, not
  a test of optional tool imports or Agent behavior.
- Windows PowerShell 5.1 reference-bootstrap tests use fake Git for the pinned
  success paths and real temporary local Git repositories for rejection paths.
  They verify failure on incorrect pins/remotes, dirty, shallow, or partial/promisor
  clones, non-independent roots, missing branches, linked paths, and Git command
  errors, while protecting existing files, indexes, refs, and the project remote.
- The complete local starter suite passes: 50 tests passed in a clean Python 3.11
  environment with build and test tools installed, but without MACP runtime
  dependencies. Wheel checks separately create a clean no-dependency install.
- Project-document local links and English artifacts pass focused checks.
  Source translations preserve executable structure and schema identifiers;
  only comments, docstrings, and display/error messages are translated.

No dependency-resolved backend installation, live reference clone, hosted CI run,
model request, Docker execution, or platform acceptance test is claimed here.

## Documentation alignment (2026-11-06)

The technical plan, research report, team cards, entry points, and source ledger
now use the same planned modules: `storage/`, `messaging/outbox.py`, `telemetry/`,
`evaluation/scoring.py`, and `memory/experience.py`. References to future runtime
tests remain acceptance contracts, not passing test results. The November 3
starter verification above is a historical record, not a new runtime test run.

The English artifact check scans retained source, comments, strings, prompts,
configuration, documentation, and decoded JSON text. Private backups and the
earlier Chinese research note stay outside the repository. Re-run the current
source and language checks from the checkout root:

```cmd
python scripts/check_english.py
python scripts/check_project_artifacts.py
```

The November 6 documentation audit used Anaconda Python 3.13.5, not the
project's selected Python 3.11 runtime. It checked all 457 tracked/new files:
454 UTF-8 text files and three decoded Arrow fixtures containing nine rows.
Filenames, escaped JSON strings, and Arrow string fields/metadata contained no
Han characters. `AGENTS.md` was normalized from GB18030/CRLF to UTF-8/LF with
its decoded instructions unchanged, so it is now covered by the standard check.
Git history and ignored local runtime/cache directories were outside this audit.

The nine project Markdown documents passed 71 local link/anchor checks and
balanced-fence checks; all seven navigation entries resolve. All 32 unique
MACP/Hermes pinned source links used by the review, cards, and plan resolve to
local Git objects and valid line anchors. These are source/document checks,
not new model, Docker, or benchmark results.

`check_project_artifacts.py` passed with 538 baseline records and 454 English
text files. The existing `test_baseline.py` and `test_starter_contract.py` checks
passed all 13 cases after installing the local CLI without dependencies or
network access in a temporary environment using the available Python 3.13.5.
That environment emitted two unknown-asyncio-configuration warnings; no async
runtime, full Python 3.11 suite, live provider, or Docker acceptance was tested.
All original provenance hashes and the decoded AGENTS instructions were compared
against Git and preserved. `git diff --check` passed.
