# Upstream EvoAgentX FAQ (English Translation)

Translated from the imported FAQ dated 2025-06-27. These answers record
historical upstream guidance, not verified current behavior or MACP provider
policy. MACP allows only configured DeepSeek/HKGAI endpoints; references to
other integrations below explain the upstream source and are not setup advice.

## 1. How does WorkFlowGenerator generate a workflow? Can rules or a knowledge base guide it?

The original explanation separates two stages:

1. Generate subtasks by decomposing the user's objective and identifying each
   subtask's inputs, outputs, and goal.
2. Generate or configure an agent for each subtask, including execution logic
   and required parameters.

Each stage has its own prompt. The `suggestion` argument to `WorkFlowGenerator`
can guide generation. Subtasks are arranged as a workflow graph before agent
parameters are filled in.

## 2. Is MCPTool called manually, or can agents call it automatically?

The historical answer said the tools module was still on a dedicated tools
branch rather than main. Supplying `tool_names` and `tool_dict` allowed agents
to call tools automatically. It referred readers to the custom-agent and
tool-calling modules and an upstream workflow-jobs notebook on that branch.
That branch-status claim is historical and has not been revalidated here.

## 3. Does the upstream project support local models?

The upstream answer said yes and referred to the local-LLM section of the
[model documentation](modules/llm.md). This does not authorize a local-model
backend for MACP.

## 4. How can a Qwen-style compatible API be integrated upstream?

The historical answer referred to the Ollama/local-LLM configuration examples
in the same upstream model documentation. Endpoint and model compatibility
must be checked independently; MACP's provider restriction still applies.

## 5. Does the upstream project support Perplexity Sonar?

The original answer described LiteLLM support, a `perplexity_key` setting in
`LiteLLMConfig`, and model selection according to the provider documentation.
This is a description of upstream integration, not an approved MACP endpoint.

## 6. Can benchmark trajectories, such as LiveCodeBench runs, be inspected?

The original answer said a `WorkFlow` object's internal `environment` records
execution steps and intermediate results. Such a trajectory is not a substitute
for MACP's future durable state, authorization, or evidence checks.

## 7. Was a simple frontend planned upstream?

The FAQ said the EvoAgentX team had scheduled frontend work and welcomed
community contributions. It is a historical roadmap statement, not a claim
that a frontend exists in this starter.

## 8. How can the complete custom-agent prompt be inspected?

The original answer referred to `evoagentx/agents/customize_agent.py` and
`prepare_action_prompt`, which combines prompt templates and inputs. Inspect
the current source rather than relying on the historical line number. A local
debugger breakpoint can be used to inspect the composed prompt.

## 9. Which other upstream model integrations were described?

The FAQ mentioned OpenRouter, LiteLLM, and SiliconFlow as ways to configure
self-hosted or third-party models and referred to the upstream model guide.
Their presence in imported source does not enable or approve those providers
for MACP. No model service was called while translating this document.
