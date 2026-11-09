# Upstream sources and attribution

MACP is built on imported EvoAgentX source. The recorded upstream commit is
`e3df900662443e94dd92141be5633b040a69a70a`; the initial local snapshot also
contains project edits.

## Source records

The [adaptation ledger](upstream/baseline_manifest.json) retains 538 original
source paths and SHA-256 hashes, plus a supplementary team-plan translation.
Each record identifies a retained, translated, replaced, removed, or local-only file.
Changes to retained files require a current hash and a reason. Original hashes
remain unchanged.

```cmd
python scripts/check_upstream_baseline.py
```

Local-only records preserve source provenance without requiring a file to exist
or match a published hash. `AGENTS.md` is local-only: it may remain as ignored
agent configuration, but is not distributed in new checkouts. Removed records
still require the original path to be absent.

## Pinned references

Only EvoAgentX implementation code is included as the base. The other
repositories below are design references.

| ID | Repository | Snapshot | Commit | License | Current use |
| --- | --- | --- | --- | --- | --- |
| EAX | [EvoAgentX/EvoAgentX](https://github.com/EvoAgentX/EvoAgentX) | main | `e3df900662443e94dd92141be5633b040a69a70a` | MIT | Imported base; offline worker adapter |
| DSH | [deepseek-ai/dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype) | main | `6337fc823ce20251c8de8085948165c81aaa701e` | MIT | Durable-control-plane reference |
| MINI | [SWE-agent/mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) | main | `04d809ceab9df28f9adaed044884180159172930` | MIT | Turn-loop and trace reference |
| OWL | [camel-ai/owl](https://github.com/camel-ai/owl) | main | `4e5e6e2c427eca82ce1f4db2c77dee1fa546e1fc` | Apache-2.0 | Role and coordination reference |
| CD2 | [OpenBMB/ChatDev](https://github.com/OpenBMB/ChatDev) | main, ChatDev 2.0 | `464a681ba7bda869db97a50c5fa707c9a0fb57a0` | Apache-2.0 | Dynamic collaboration reference |
| CD1 | [OpenBMB/ChatDev](https://github.com/OpenBMB/ChatDev) | chatdev1.0 | `31fd994416a251ecdeb1f0a73c329271743bfb56` | Apache-2.0 | Fixed-team handoff reference |
| AF | [FoundationAgents/AFlow](https://github.com/FoundationAgents/AFlow) | main | `3f457218fc716093fe53f6df8a5d5e6379d66346` | MIT | Offline policy-search reference |
| HERMES | [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent) | main, inspected 2026-11-04 | `71736c9f32597bbca9d89cede5aa136e55946b2f` | MIT | Static reference for tools, child isolation, validated output, completion delivery, skills, and memory |

The optional bootstrap helper manages the original seven references. Hermes
is documented separately in the [design review](research/hermes_agent_reuse_en.md).
Reference clones are not runtime dependencies.

## EvoAgentX integration

The offline worker uses Agent, Action, and BaseLLM behind MACP adapters.
The remaining rows describe planned integration boundaries.

| Imported path | Symbols | MACP destination or planned use |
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

Six imported files were adapted for the offline worker:

- `agents/__init__.py`, `models/__init__.py`, and `tools/__init__.py` load exports
  on demand to avoid optional Docker, browser, and RAG dependencies.
- `agents/agent.py` validates storage only when it is supplied.
- `core/registry.py` preserves provider aliases and loads providers on demand.
- `core/logging.py` configures the console without replacing test capture streams.

The ledger records these changes and their source hashes.
[ADR 0001](adr/0001-bounded-worker-contract.md) records the integration decision.

Further source-to-symbol mappings are in
[implementation plan section 4](multi_agent_collaborative_platform_implementation_plan_v1.1.md#4-exact-reuse-and-adaptation-map).
For a new port, record the source path, symbol, commit, changes, and license in
this document and the adapted module.

## Retained notices

[LICENSE](../LICENSE) includes the EvoAgentX MIT notice and the AFlow / Chenglin Wu
and LiveCodeBench MIT notices that accompanied the source. Preserve source
headers, namespaces, and references identifying code origin.

Hermes is MIT, Copyright (c) 2025 Nous Research, at the inspected commit.
No Hermes implementation is included. Future ports must retain applicable
notices and check file-specific and third-party licenses. OWL and ChatDev
ports also require their applicable Apache-2.0 license and NOTICE material.
