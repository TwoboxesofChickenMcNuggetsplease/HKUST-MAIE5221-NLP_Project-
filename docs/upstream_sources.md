# Upstream Sources and Attribution

MACP is an HKUST MAIE5221 course project maintained separately from EvoAgentX.
The implementation plan associates the imported source with upstream commit
`e3df900662443e94dd92141be5633b040a69a70a`. The actual retained baseline is the
local pre-cleanup snapshot, which already contained project edits.

The import commit is reconstructed now from retained files with necessary
English translations and optional exclusions. It is not a historical unmodified
import. A complete verified private ZIP preserves the pre-commit files. The
following starter commit adds a ledger accounting for the 538 original entries,
current hashes, translations, and removal reasons, plus a verification script.

The complete [LICENSE](../LICENSE) retains the MIT notices for EvoAgentX,
AFlow / Chenglin Wu, and LiveCodeBench. Imported source and package identity
remain intact. Preserve applicable licenses and NOTICE material if other
source is copied later.

The [implementation plan](multi_agent_collaborative_platform_implementation_plan_v1.1.md)
records pinned DeepSeek SuperAgent, mini-SWE-agent, OWL, ChatDev, and AFlow
references and the planned symbol mappings. These are references, not installed
additional runtimes or completed ports.

This cleanup replaces project-facing branding and configuration, preserves
originals in the private backup, and removes the three old workflows
from the active workflow directory. The following starter commit adds the MACP
package shell, CLI, project tests, and CI. No model requests or remote writes
are performed while organizing this local history.
