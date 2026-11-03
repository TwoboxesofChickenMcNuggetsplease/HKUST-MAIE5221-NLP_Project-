# Upstream Sources and Attribution

MACP is an HKUST MAIE5221 course project built on imported EvoAgentX source.
It is maintained separately from the upstream projects named here. Their
names identify dependencies and design references, not the MACP maintainers.

## Imported baseline

The implementation plan records EvoAgentX commit
`e3df900662443e94dd92141be5633b040a69a70a` as the original source baseline.
The local starting repository already contains project edits, reduced assets,
and an optional-provider regression test. The cleanup preserves that local
snapshot; it does not claim every file matches the original upstream commit.

The initial cleanup copied and SHA256-verified 538 existing local files.
A complete private ZIP was verified before organizing commits. The later
English-only cleanup translates necessary comments and explanations and
excludes unrelated or duplicate material. See
[the adaptation manifest](upstream/baseline_manifest.json) and run:

```powershell
python scripts/check_upstream_baseline.py
```

The version 2 manifest records each source path and original hash, its retained,
translated, replaced, or removed status, current hash where applicable, and
the reason for changes. Original non-English archives are private recovery
material and are not committed. `.gitattributes` preserves source bytes across
Windows and Linux checkouts. A passing check proves consistency with the
declared adaptations, not upstream authenticity or runtime integration.
Intentional later source changes must update the ledger with an explanation.

The first preparation commit is an adapted English source import reconstructed
now from retained records. It does not pretend that an unmodified import or
the subsequent cleanup was committed at the original time. No commit dates
or authors are fabricated, and the existing initial Git commit is retained.

## Pinned references

These pins are from the version 1.1 implementation plan. Only EvoAgentX source
is included as the project base. Other repositories are planned references;
their appearance here does not mean their code has been copied, installed,
ported, or tested in MACP.

| ID | Repository | Snapshot | Commit | License | Current use |
| --- | --- | --- | --- | --- | --- |
| EAX | [EvoAgentX/EvoAgentX](https://github.com/EvoAgentX/EvoAgentX) | main | `e3df900662443e94dd92141be5633b040a69a70a` | MIT | Imported base; worker adaptation planned |
| DSH | [deepseek-ai/dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype) | main | `6337fc823ce20251c8de8085948165c81aaa701e` | MIT | Durable-control-plane reference |
| MINI | [SWE-agent/mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) | main | `04d809ceab9df28f9adaed044884180159172930` | MIT | Turn-loop and trace reference |
| OWL | [camel-ai/owl](https://github.com/camel-ai/owl) | main | `4e5e6e2c427eca82ce1f4db2c77dee1fa546e1fc` | Apache-2.0 | Role and coordination reference |
| CD2 | [OpenBMB/ChatDev](https://github.com/OpenBMB/ChatDev) | main, ChatDev 2.0 | `464a681ba7bda869db97a50c5fa707c9a0fb57a0` | Apache-2.0 | Dynamic collaboration reference |
| CD1 | [OpenBMB/ChatDev](https://github.com/OpenBMB/ChatDev) | chatdev1.0 | `31fd994416a251ecdeb1f0a73c329271743bfb56` | Apache-2.0 | Fixed-team handoff reference |
| AF | [FoundationAgents/AFlow](https://github.com/FoundationAgents/AFlow) | main | `3f457218fc716093fe53f6df8a5d5e6379d66346` | MIT | Offline policy-search reference |

## Reuse ledger

The imported EvoAgentX tree contains these interfaces. The MACP shell does
not yet invoke them. The following are planned adapter boundaries from the
implementation plan, not completed integration claims.

| Imported path | Symbols | Planned MACP destination |
| --- | --- | --- |
| `evoagentx/agents/agent.py` | `Agent.async_execute` | `agents/evo_backend.py` |
| `evoagentx/actions/action.py` | `Action`, `ActionInput`, `ActionOutput` | `agents/turn_action.py` |
| `evoagentx/models/base_model.py`, `models/model_configs.py` | `BaseLLM`, `LLMOutputParser`, `LLMConfig` | `adapters/providers.py` |
| `evoagentx/agents/agent_manager.py` | `AgentManager.add_agent`, `get_agent`, `remove_agent` | `agents/registry.py` |
| `evoagentx/agents/task_planner.py`, `actions/task_planning.py` | `TaskPlanner`, `TaskPlanningOutput.sub_tasks` | `planning/planner.py` |
| `evoagentx/tools/tool.py` | `Tool.get_tool_schema`, `Toolkit.get_tool_schemas` | `tools/registry.py` |
| `evoagentx/memory/context_manager.py`, `memory/memory.py` | `add_llm_response`, `add_tool_results`, `ShortTermMemory` | `messaging/context.py` |
| `evoagentx/memory/long_term_memory.py`, `memory/memory_manager.py` | `LongTermMemory.search_async`, `MemoryManager.handle_memory` | Optional future memory adapter |
| `evoagentx/evaluators/evaluator.py`, `benchmark/benchmark.py` | `Evaluator.evaluate`, `Benchmark` | Future evaluation baseline |
| `evoagentx/optimizers/aflow_optimizer.py` | `AFlowOptimizer.optimize`, `_optimize_graph` | Future evolution baseline |

The complete source-to-symbol mapping for planned ports from DSH, MINI,
OWL, ChatDev, and AFlow remains in
[implementation plan section 4](multi_agent_collaborative_platform_implementation_plan_v1.1.md#4-exact-reuse-and-adaptation-map).
For every future port, record the exact source path, symbol, pinned commit,
modification, and license/notice location here and in the new module.

## Notices retained

[LICENSE](../LICENSE) is preserved in full. It contains the EvoAgentX MIT
notice and additional MIT notices for AFlow / Chenglin Wu and LiveCodeBench.
Those additional notices already accompanied the imported source. They are
retained even though those projects are not direct MACP runtime dependencies.

Keep imported source headers, attribution, package names, and references that
explain code origin. Preserve the applicable Apache-2.0 license and NOTICE
material if OWL or ChatDev source is copied later. No additional Apache source
copy is claimed by this cleanup.

## Cleanup modifications

- Replaced project-facing README, contribution instructions, issue-template
  wording, environment template, package metadata, and documentation settings.
  Original copies remain in the verified private backup; hashes remain public.
- Removed the three previous CI/deployment workflows. The new workflow checks
  packaging, the CLI shell, English artifacts, and adaptation records. It does
  not deploy documentation.
- Added the `macp` package and CLI entry point beside `evoagentx`; the imported
  `evoagentx` namespace and version remain intact. The distribution is called
  `macp-platform` so it does not identify this project as an upstream release.
- Kept the backend modules and runtime/test fixtures. Translated Chinese comments,
  docstrings, status/error text, the relevant FAQ, and added team acceptance cards.
  Executable structure, identifiers, serialized keys, and licenses stay intact.
- Excluded duplicate language docs/notebooks, marketing diagrams, obsolete site
  overrides, unrelated workflow corpus, financial demo clusters, PDF-resume demos,
  and an isolated teaching demo. The manifest records each omitted source file.
- The shared implementation plan remains in English; the added per-person weekly
  cards are translated in [team execution and acceptance](team_execution_and_acceptance.md).
- Added local runtime, credential, and reference-clone exclusions. No source
  repository was fetched, no reference code was installed, and no remote write
  was performed for this cleanup.

## Starter-review corrections (2026-11-03)

- Corrected package discovery to include implicit EvoAgentX namespace packages
  and explicitly package the retained stock-symbol runtime data. No upstream
  Python module or license was rewritten for this packaging fix.
- Added offline wheel/sdist completeness and isolated installed-wheel checks;
  root imports alone cannot prove backend packaging completeness.
- Added the M0 pinned-reference bootstrap with read-only verification, and local
  test-double coverage of its safety contract. The helper is not run against
  live upstreams as part of these offline checks.
- Scoped default tests to MACP with live/sandbox opt-in, and added the documented
  project-artifact check command. Original source hashes remain unchanged;
  current metadata/document hashes and reasons are updated in the ledger.
