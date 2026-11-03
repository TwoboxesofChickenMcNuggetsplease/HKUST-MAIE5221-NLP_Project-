# Multi-Agent Collaborative Platform

This is the HKUST MAIE5221 NLP project, based on an adapted English EvoAgentX
snapshot. Project-facing maintenance information is now separated from the
upstream library's identity. A MACP package and CLI shell are not yet included
in this snapshot; they are introduced by the following starter commit.

## Project documents

- [Implementation plan v1.1](docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md)
- [Repository baseline](docs/repository_baseline.md)
- [Upstream sources](docs/upstream_sources.md)
- [Contribution guide](CONTRIBUTING.md)

## Scope

Keep the imported `evoagentx/` namespace, source, examples, and technical
references. New platform work belongs in `src/macp/` when its package shell
lands. The scheduler, provider adapters, tool broker, and collaboration
runtime remain future work.

New project artifacts use English, approved DeepSeek/HKGAI providers, and
Markdown or plain-text human-facing output. Imported integrations require
review before use. The environment template describes intended configuration;
it does not establish an implemented provider adapter.

The complete [LICENSE](LICENSE) retains EvoAgentX, AFlow, and LiveCodeBench
notices. Original project-facing configuration remains in
the private pre-commit backup. Old deployment workflows are no longer active.
