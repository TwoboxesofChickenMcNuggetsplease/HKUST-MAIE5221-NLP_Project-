# Repository baseline and ownership

The baseline import adapts the recorded local EvoAgentX snapshot, including
earlier project edits. Necessary source comments and explanations are translated
into English; duplicate and unrelated artifacts are omitted. It is not an
unmodified checkout of the upstream commit named by the implementation plan.

This cleanup changes project-facing identity, maintenance instructions,
environment settings, ignore rules, and documentation configuration. The
distribution metadata identifies MACP rather than an upstream release; the
imported Python package keeps the name `evoagentx` and its original version.

The complete license, backend, tests, required fixtures, and relevant English
references remain. Original copies are in the verified private pre-commit ZIP.
The following commit adds an adaptation ledger accounting for all 538 source
entries as retained, translated, replaced, or removed, plus its verification script.

The previous deployment and upstream-wide test/style workflows are retired.
There is no active CI workflow in this intermediate snapshot. The following
starter commit adds the project package, CLI shell, focused tests, and base CI.
Neither stage implements task orchestration, models, tools, or sandboxing.
