# Repository structure and implementation status

MACP contains a project package beside the imported EvoAgentX backend.
The current implementation combines shared contracts, SQLite persistence,
a one-turn offline worker, deterministic scoring, and telemetry.

## Ownership

| Location | Purpose |
| --- | --- |
| `src/macp/contracts/` | Strict host records, proposals, messages, evidence, and ports |
| `src/macp/storage/` | Migrations, transactions, idempotency, recovery, and accounting |
| `src/macp/agents/`, `src/macp/adapters/` | EvoAgentX adapter and fake model provider |
| `src/macp/messaging/` | Authorized prompt context and bounded observations |
| `src/macp/evaluation/`, `src/macp/telemetry/` | Fixture scoring and observed execution data |
| `tests/macp/` | Deterministic project checks |
| `evoagentx/` | Imported library implementation |
| Other `tests/` and `examples/` | Imported tests, fixtures, and examples |

The main CLI exposes help and version. The offline worker demo returns a
validated decision; scheduler, broker, Docker, and live-provider integration
remain in development. See [Week 1 results](acceptance/week-01.md).

The [implementation plan](multi_agent_collaborative_platform_implementation_plan_v1.1.md)
and [team responsibilities](team_execution_and_acceptance.md) define the next
integration gates. Shared records are documented in [contracts](contracts_v1.md).

## Packaging

The distribution is `macp-platform`. Its public packages are `macp` and
`evoagentx`. Package discovery uses `where = [".", "src"]` and
`namespaces = true` because several imported directories have no initializer.
Disabling namespace discovery omitted 37 backend modules in the original
packaging check.

The installed backend also needs
`evoagentx/tools/financial_materials/stock_symbols.json`. Wheel and source-archive
checks compare retained modules and runtime data with the checkout, rebuild a
wheel from the source archive, and test installed imports outside the source
folder. Local credentials and caches are excluded.

## Environment and tests

Use Python 3.11 and `requirements-adapter.txt` for offline adapter work.
The help/version shell needs only an editable installation with build tools.
Upstream dependency extras remain reference configurations.

Default pytest discovery is `tests/macp`. The `live` and `sandbox` markers
require explicit selection and their corresponding prerequisites. The optional
reference-bootstrap tests use local doubles and repositories rather than
network clones.

## Source records

The local baseline has 538 original source records plus a supplementary
translated team plan. `docs/upstream/baseline_manifest.json` preserves original
hashes and records retained, translated, replaced, and removed files. Current
hashes must be updated when retained files change.

```cmd
python scripts/check_upstream_baseline.py
python scripts/check_project_artifacts.py
```

The first command verifies the adaptation records. The second also checks
English text, the empty-credential configuration template, and package settings.
`.gitattributes` preserves imported source bytes across platforms.

[LICENSE](../LICENSE) retains all imported notices. See
[upstream sources](upstream_sources.md) for pinned commits and reuse details.
