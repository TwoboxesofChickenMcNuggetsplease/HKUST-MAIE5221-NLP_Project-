# Contributing to MACP

Read [AGENTS.md](AGENTS.md), the
[implementation plan](docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md),
and [source attribution](docs/upstream_sources.md) before changing interfaces.

This snapshot separates project maintenance and configuration from imported
EvoAgentX source. The minimal MACP package, CLI, and project checks follow in
the next starter commit. No platform application behavior is claimed here.

## Boundaries

- Preserve the imported `evoagentx` namespace and complete license notices.
- Write newly authored project code, comments, tests, and documentation in English.
- Use only explicitly configured DeepSeek or HKGAI endpoints for model requests.
- Keep human-facing document artifacts in Markdown or plain text.
- Do not install every upstream optional integration merely to read its code.
- Keep credentials, private memory, runtime files, and local agent settings out
  of version control.

Use small reviewable changes and English Conventional Commit messages. Record
actual commands, results, and limitations. Do not treat source import as evidence
of functioning provider access, Docker isolation, or application acceptance.
Publishing and remote writes require separate authorization.
