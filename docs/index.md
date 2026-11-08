# MACP documentation

MACP combines an EvoAgentX worker adapter with strict runtime contracts,
SQLite storage, deterministic repair-task scoring, and telemetry.

## Project documents

- [Runtime contracts](contracts_v1.md)
- [Implementation plan](multi_agent_collaborative_platform_implementation_plan_v1.1.md)
- [Team responsibilities and acceptance](team_execution_and_acceptance.md)
- [Week 1 results](acceptance/week-01.md)
- [Repository structure and packaging](repository_baseline.md)
- [Worker integration decision](adr/0001-bounded-worker-contract.md)
- [Hermes design references](research/hermes_agent_reuse_en.md)
- [Upstream sources and attribution](upstream_sources.md)

The current CLI exposes help and version; a separate offline demo exercises
one worker turn. Scheduler, broker, Docker, and live-provider integration have
separate acceptance gates.

## Imported library references

- [Installation](installation.md) and [quickstart](quickstart.md)
- [Agents](modules/agent.md) and [custom agents](modules/customize_agent.md)
- [Workflow graphs](modules/workflow_graph.md) and [action graphs](modules/action_graph.md)
- [Storage](modules/storages.md) and [retrieval](modules/rag.md)
- [Evaluation](modules/evaluator.md) and [benchmarks](modules/benchmark.md)
- [Tools](tutorial/tools.md) and [human interaction](tutorial/hitl.md)
- [Workflow optimization](tutorial/aflow_optimizer.md)
- [Agent API](api/agents.md), [workflow API](api/workflow.md), and [memory API](api/memory.md)

These pages document the imported library. Apply MACP's provider, artifact,
and execution constraints when adapting their examples.
