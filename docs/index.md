# MACP documentation

MACP is the HKUST MAIE5221 Multi-Agent Collaborative Platform project. The current
repository contains the imported EvoAgentX backend and a project package with
help/version CLI output. The platform runtime and its acceptance evidence remain
future work.

## Project documents

- [Implementation plan v1.1 with Hermes addendum](multi_agent_collaborative_platform_implementation_plan_v1.1.md)
- [Team execution and acceptance v1.2](team_execution_and_acceptance.md)
- [Hermes Agent reuse research](research/hermes_agent_reuse_en.md)
- [Repository baseline and ownership](repository_baseline.md)
- [Starter review and plan alignment](starter_plan_alignment.md)
- [Upstream sources and attribution](upstream_sources.md)

The implementation plan specifies intended behavior and future acceptance gates.
It does not establish that those capabilities have been implemented or tested.
The repository baseline records the narrower scope of the current cleanup.
The Hermes report is a static design review pinned to a specific upstream commit;
it does not claim Hermes execution, provider compatibility, or MACP runtime support.

## Imported EvoAgentX references

The following pages describe the imported library. Their provider, tool, and
document examples require review against project constraints before use.

- [Upstream installation](installation.md) and [quickstart](quickstart.md)
- [Agent interfaces](modules/agent.md) and [custom agents](modules/customize_agent.md)
- [Workflow graphs](modules/workflow_graph.md) and [action graphs](modules/action_graph.md)
- [Storage](modules/storages.md) and [retrieval architecture](modules/rag.md)
- [Evaluation](modules/evaluator.md) and [benchmarks](modules/benchmark.md)
- [Tool tutorial](tutorial/tools.md) and [human-in-the-loop tutorial](tutorial/hitl.md)
- [Workflow optimization](tutorial/aflow_optimizer.md)
- [Agent API](api/agents.md), [workflow API](api/workflow.md), and [memory API](api/memory.md)

These references and the original source namespace retain their upstream
attribution. Relevant comments and descriptions have been translated into English;
duplicate language copies, promotional assets, and isolated nonessential demos
are excluded. Project documentation uses a minimal local MkDocs configuration.
The adaptation ledger records replaced configuration and retired workflows;
their originals remain in the private pre-cleanup backup.
