# Multi-Agent Collaborative Platform: Implementation Plan

Architecture baseline: 1.1 | Documentation updated: 2026-11-06 (Asia/Shanghai) | Status: full-platform implementation specification plus a three-week MVP execution plan; not an implemented platform

Week 2/3 delivery amendment: 2026-11-12 (America/New_York). Sections 19 and 20.1
now follow the [Raft-inspired collaboration plan](raft_collaboration_weeks_02_03.md)
and team cards v1.3. Week 1 requirements, implementation, contracts, tests, and
acceptance history remain unchanged. Earlier sections retain the broader design;
the amendment determines only what is delivered in Weeks 2 and 3.

Research addendum: Hermes Agent was reviewed at commit
`71736c9f32597bbca9d89cede5aa136e55946b2f`. Its reusable mechanisms are mapped
below and in [the Hermes reuse report](research/hermes_agent_reuse_en.md); no
Hermes runtime or source code is installed or copied into this repository.
The original source review was dated November 2; the Hermes review was dated
November 4. This addendum aligns technical contracts with
[team execution and acceptance v1.2](team_execution_and_acceptance.md), updates
the starter status and packaging example, and preserves the existing document
path and November 2-22 MVP window.

Project repository: [HKUST MAIE5221 NLP Project](https://github.com/TwoboxesofChickenMcNuggetsplease/HKUST-MAIE5221-NLP_Project-).
Run project commands from the root of your local checkout; workstation-specific
paths from the original planning session are not prerequisites.

## 1. Decision and intended result

Use **EvoAgentX as the single starting repository**, which has already been imported into the project. Build a project-specific Python control plane around its Agent, Action, model, tool-schema, and evaluation interfaces. Borrow the durable work-management architecture from **DeepSeek SuperAgent**, the bounded delegation, tool registry, completion-delivery, context, skill, and memory mechanisms inspected in **Hermes Agent**, the small execution-loop discipline from **mini-SWE-agent**, the coordination patterns from **OWL and ChatDev**, and the offline optimization methodology from **AFlow**.

This is a single runtime with explicit adapters. Its task, message, permission, and budget contracts belong to this project; an upstream workflow schema must not determine those contracts. Reference projects supply selected mechanisms without becoming nested orchestrators.

EvoAgentX is the most practical starting repository for this project because the code is already present, its core is Python, and it provides usable Agent/Action/model interfaces together with planning and evaluation components. DeepSeek's prototype is the stronger reference for durable task operations, but its actual implementation is TypeScript, depends on DeepSeek Harness alpha packages, and contains deployment-specific GitHub/Feishu integration. Hermes is a complementary implementation reference for agent-local lifecycle details, not a second control plane or provider ecosystem. Port only the relevant mechanisms to Python rather than translating either application or changing this project to a second language/runtime.

The required result is a platform where:

1. A human can talk privately to an agent or address a group containing humans and agents.
2. A coordinator can decompose a request and create real child agents during execution.
3. A child can create a grandchild, request help from a sibling, negotiate a peer assignment, and wait for results.
4. Each agent has an independent identity, model context, mailbox, private execution workspace, permission scope, and attributable budget.
5. Agents collaborate through messages and versioned artifacts rather than unrestricted shared writable directories.
6. Tasks survive process restarts; retries, cancellation, approvals, and external effects have defined behavior.
7. The system performs web retrieval, text-file operations, isolated Python execution, and controlled Git operations.
8. Each agent records and retrieves verified experience; a later offline loop evaluates bounded changes to collaboration policies.
9. Every run exports task completion, timing, token usage, interventions, failures, and memory-use evidence.

The initial end-to-end workload is a small Python repository development or repair task, with code, actual test evidence, and a Markdown handoff. The final platform must also support text research/document tasks and the required communication modes; the initial workload is the first vertical slice, not a reduction of the final scope.

## 2. Scope, constraints, and current facts

### 2.1 Project constraints

- Use Python 3.11 for the main development environment. The course's minimum is Python 3.10; Python 3.11 is the chosen development baseline.
- All model requests go exclusively to configured **DeepSeek or HKGAI** endpoints. An OpenAI-compatible client SDK is a protocol client, not permission to call other providers.
- Human-facing document artifacts are Markdown or plain text. Python code and internal JSON/SQL/configuration records remain necessary implementation data. Do not add Office/PDF parsing or generation dependencies.
- All retained source text, comments, prompts, tests, configuration, and documentation are English. Preserve identifiers, executable behavior, licenses, and attribution when translating source text. Original hashes and private backups record provenance; non-English originals stay outside the repository.
- Deliver a CLI first. A small text interface can be added after the backend acceptance gates pass.
- Preserve repository history, imported source attribution, unrelated working-tree changes, and the root [AGENTS.md](../AGENTS.md) instruction entrypoint for coding agents. Follow [the contribution guide](../CONTRIBUTING.md) for engineering and review rules.

### 2.2 Current implementation status (2026-11-08)

- The target repository contains the imported EvoAgentX source, examples, tests, and original license.
- The imported upstream snapshot is EvoAgentX commit `e3df900662443e94dd92141be5633b040a69a70a`.
- The current adaptation ledger accounts for 538 original local-snapshot records plus the supplementary duty-plan translation, now maintained as the v1.2 acceptance cards. The original plan's 567-file count described an earlier snapshot; neither count proves an exact unmodified upstream import or runtime acceptance.
- The `macp` package includes version 1 runtime contracts, SQLite storage, a fake-provider worker adapter, repair fixtures, scoring, and telemetry. The [repository overview](repository_baseline.md) describes module ownership and packaging; [Week 1 results](acceptance/week-01.md) records the offline verification.
- Hermes was inspected in a separate source-reading clone outside MACP. Reference clones are reading material, not installed runtime dependencies; the [source ledger](upstream_sources.md) records their pins and roles.
- DeepSeek's source was inspected remotely at the pinned commit below. Its application has not been installed or deployed for this project.
- The main CLI exposes help and version. Task scheduling, durable tool dispatch, Docker execution, live-provider integration, and memory remain separate implementation and acceptance gates.

## 3. Pinned sources and reproducibility

Use the following versions for the first implementation and comparison. Update them only in a reviewed baseline change.
Hermes is an additional research pin. The existing M0 bootstrap manages only
EAX, DSH, MINI, OWL, CD2, CD1, and AF; this addendum does not extend its clone list.

| ID | Official repository | Branch / snapshot | Full commit | License |
| --- | --- | --- | --- | --- |
| EAX | [EvoAgentX/EvoAgentX](https://github.com/EvoAgentX/EvoAgentX) | `main` | `e3df900662443e94dd92141be5633b040a69a70a` | MIT |
| DSH | [deepseek-ai/dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype) | `main` | `6337fc823ce20251c8de8085948165c81aaa701e` | MIT |
| HERMES | [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent) | `main` | `71736c9f32597bbca9d89cede5aa136e55946b2f` | MIT |
| MINI | [SWE-agent/mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) | `main` | `04d809ceab9df28f9adaed044884180159172930` | MIT |
| OWL | [camel-ai/owl](https://github.com/camel-ai/owl) | `main` | `4e5e6e2c427eca82ce1f4db2c77dee1fa546e1fc` | Apache-2.0 |
| CD2 | [OpenBMB/ChatDev](https://github.com/OpenBMB/ChatDev) | `main`, ChatDev 2.0 | `464a681ba7bda869db97a50c5fa707c9a0fb57a0` | Apache-2.0 |
| CD1 | Same ChatDev repository | `chatdev1.0` | `31fd994416a251ecdeb1f0a73c329271743bfb56` | Apache-2.0 |
| AF | [FoundationAgents/AFlow](https://github.com/FoundationAgents/AFlow) | `main` | `3f457218fc716093fe53f6df8a5d5e6379d66346` | MIT |

All source paths in the reuse tables are relative to the named upstream repository. New implementation paths are relative to the target project. Source links are pinned to these commits.

Maintain the existing `docs/upstream_sources.md` with this table, the exact source symbols reused, modification notes, and retained copyright/license notices. Preserve Apache notices if a copied source requires them. New Python ports must identify the source file and commit in their module attribution. MIT and Apache source can be referenced or adapted; this does not remove their attribution requirements.

Keep optional complete reference clones under `.local-upstreams/`, ignored by the outer repository. Keep runtime dependencies separate from reference source. Do not install OWL, ChatDev, mini-SWE-agent, and AFlow into the main environment just to read their code.

## 4. Exact reuse and adaptation map

Reuse modes mean: **Direct** = import an existing Python component; **Adapt** = write a project adapter around it; **Port** = implement the relevant mechanism in project Python code with attribution; **Reference** = use as a comparison or design example, not a production dependency.

### 4.1 EvoAgentX: the starting repository and worker interfaces

| Verified source and symbols | Mode | Project destination and required adaptation |
| --- | --- | --- |
| [agents/agent.py][eax-agent]: `Agent`, `async_execute` | Direct + Adapt | `src/macp/agents/evo_backend.py`: create an independent `Agent` per logical agent session and inject the project model and one-turn Action. The actual method is `async_execute`, not `execute_async`. It returns an EvoAgentX `Message`. |
| [actions/action.py][eax-action]: `Action`, `ActionInput`, `ActionOutput` | Direct + Adapt | `src/macp/agents/turn_action.py`: implement `DurableTurnAction`. One call makes one model request and returns one validated decision; it never executes tools or loops until task completion. Respect `return_prompt=True` by returning `(output, prompt)`. |
| [models/base_model.py][eax-model]: `BaseLLM`, `LLMOutputParser`; `models/model_configs.py`: `LLMConfig` | Direct + Adapt | `src/macp/adapters/providers.py`: `PlatformLLM(BaseLLM)` with explicit provider URL, credential lookup, usage attribution, true async requests, and no implicit fallback to another provider. |
| [agents/agent_manager.py][eax-manager]: `AgentManager.add_agent`, `get_agent`, `remove_agent` | Direct, limited | `src/macp/agents/registry.py`: use it as an in-process object registry. SQLite owns identities, task status, and sessions. Rebuild registry entries after restart. Do not use its blocking `wait_for_agent_available` in the async scheduler. |
| [agents/task_planner.py][eax-planner]: `TaskPlanner`; `actions/task_planning.py`: `TaskPlanningOutput.sub_tasks` | Adapt | `src/macp/planning/planner.py`: reuse the task-planning schema/prompt as a candidate plan; convert nodes to `TaskSpec`, validate dependencies, scope, and budgets before accepting. Make model calls through the async project adapter. |
| [workflow/workflow_generator.py][eax-generator]: `generate_workflow`, `generate_agents` | Reference / optional adapter | `src/macp/planning/evo_graph_adapter.py`: turn generated graphs into validated plan proposals. Its `existing_agents` argument is not actually used to implement reliable worker reuse in `generate_agents`; worker selection belongs to the platform. |
| [tools/tool.py][eax-tool]: `Tool.get_tool_schema`, `Toolkit.get_tool_schemas` | Direct + Adapt | `src/macp/tools/registry.py`: reuse schema generation for permitted project tools. Broker execution and authenticated identity are project-owned. Never give an arbitrary host callable directly to model-generated code. |
| [memory/context_manager.py][eax-context]: `add_llm_response`, `add_tool_results`; `memory/memory.py`: `ShortTermMemory` | Adapt | `src/macp/messaging/context.py`: reuse context-building conventions, but rebuild from durable transcript and authorized artifacts. The short-term buffer is not an authoritative history store. |
| [memory/long_term_memory.py][eax-long-memory]: `LongTermMemory.search_async`; `memory/memory_manager.py`: `MemoryManager.handle_memory` | Optional adapter after M7 | `src/macp/memory/evo_adapter.py`: explicitly inject storage/RAG configuration and enforce project/owner/profile filters. First implementation uses the project's structured experience store. |
| [evaluators/evaluator.py][eax-evaluator]: `Evaluator.evaluate`; `benchmark/benchmark.py`: `Benchmark` | Adapt / baseline | `src/macp/evaluation/evo_baseline.py`: run the original workflow as a baseline. Its evaluator accepts upstream graphs, not the new durable platform; the platform needs its own runner with compatible task scoring. |
| [optimizers/aflow_optimizer.py][eax-aflow]: `AFlowOptimizer.optimize`, `_optimize_graph` | Reference / baseline | `src/macp/evolution/evo_baseline.py`: compare upstream optimization with the restricted policy search. Existing graph-code generation is not allowed to rewrite host scheduling or policy code. |

Do not call the entire [CustomizeAction.async_execute][eax-custom-action] loop as one durable turn. It can make many model calls, executes tools internally, and handles exceptions as tool results. It cannot reliably implement the platform's suspend-and-release semantics without adaptation. `CustomizeAgent` remains useful for an isolated baseline or a bounded leaf task with no delegation.

Do not use `WorkFlow.execute` as the platform's persistent scheduler. The current workflow resets graph/environment state at execution boundaries. Do not treat `AgentManager`'s `AVAILABLE/RUNNING` fields as durable task states; its bulk persistence methods are incomplete.

### 4.2 DeepSeek SuperAgent: the primary control-plane reference

| Verified source and symbols | Mode | Project destination and required adaptation |
| --- | --- | --- |
| [docs/001-domain.md][dsh-domain]; [src/core/model.ts][dsh-model]: `Trigger`, `Thread`, `Mandate`, `Ticket`, `Assignment`, `TicketInput` | Port | `src/macp/contracts/domain.py`: distinguish incoming events, conversation context, authorized work, and execution attempts. Add explicit parent/child agents, peer work, and artifact permissions required by this project. |
| [src/core/ports.ts][dsh-ports]: `Policy`, `Executor`, `Outbox`, `Repositories` | Port | `src/macp/contracts/ports.py`: Python Protocols for authorization, storage, execution, and delivery. Domain transitions call ports; ports queue work rather than perform slow effects within a database transaction. |
| [src/core/engine.ts][dsh-engine]: `Engine.receive`, `decide`, `report`, `stopTicket`, `assignmentInterrupted` | Port | `src/macp/runtime/engine.py`: deterministic domain commands, each applying state changes and events atomically. Model judgment proposes a command; the engine validates it. |
| [src/core/assignments.ts][dsh-assignments]: `Assignments.started`, `delivered`, `read`, `interrupted`, `report` | Port | `src/macp/runtime/attempts.py`: separate delivery/read receipts, execution attempts, progress, terminal reports, and restart reconciliation. Add generation fencing and descendant cancellation. |
| [src/app/store.ts][dsh-store]: `Store`, `atomic`; [src/app/effects.ts][dsh-effects]: `Effects.enqueue`, `handle`, `cancel` | Port | `src/macp/storage/sqlite_store.py`, `runtime/effects.py`: persist state and queued effects together; execute after commit; retry with deduplication and bounded backoff. Python uses `sqlite3`, not `node:sqlite`. |
| [src/app/outbox.ts][dsh-outbox]: `Outbox.send`, `status`, `withdraw` | Port | `src/macp/messaging/outbox.py`: durable message receipts and delivery retries; withdrawn/denied messages remain auditable. Extend to private, group, and agent-to-agent mailboxes. |
| [src/executor/dsh.ts][dsh-executor]: `DshExecutor.start`, `deliver`, `stop`, `resume`; `WorkerSlots` | Port selectively | `src/macp/runtime/scheduler.py`, `recovery.py`: bounded dispatch, restart handling, and lifecycle ownership. Use a turn-level slot policy: waiting parents release compute slots, while active tool jobs have a separate limit. This differs deliberately from the prototype's slot semantics. |
| [src/executor/background.ts][dsh-background]: `runningJobs`, `killJobs`, `stopSubagents`, `stopBackground` | Port | `src/macp/runtime/jobs.py`: durable job records, completion events, cancellation of process trees/containers, and cleanup of descendants. DSH session APIs themselves are not Python dependencies. |

Terminology mapping: a platform **Task** corresponds most closely to a DSH **Ticket**; **Attempt** to **Assignment**; **Grant** to the enforceable subset of **Mandate**. A **Run** groups the root task and all descendants. An **AgentSession** is a worker identity/context within the run. Do not map a platform Run to a single executor process.

The prototype's `src/core/memory.ts` is an in-memory implementation of repository ports for tests. It is **not** an agent experience-learning module. Its OS-user command wrappers and work directories also do not provide the platform's required sandbox isolation.

### 4.3 mini-SWE-agent: execution loop and trajectory

| Verified source and symbols | Mode | Project destination and required adaptation |
| --- | --- | --- |
| [src/minisweagent/agents/default.py][mini-agent]: `DefaultAgent.run`, `step`, `query`, `execute_actions`, `AgentConfig` | Port | `src/macp/agents/runner.py`: preserve the clear decision -> tool -> observation structure. Break execution into persisted single turns; budget all descendants centrally and check cancellation between turns. |
| Same file: `serialize`, `save` | Reference / Adapt | `src/macp/telemetry/trace.py`: retain model, observation, usage, timing, and exit-reason information. Use append-only events and transactional task state rather than relying on overwriting one trajectory file. |
| [src/minisweagent/environments/local.py][mini-local]: `LocalEnvironment.execute`, `_run` | Contract reference only | `src/macp/tools/result.py`: return separate stdout/stderr, exit code, duration, timeout, and typed error. Its host `shell=True` implementation and `cwd` setting must not be used as a security boundary. |

### 4.4 OWL: worker capabilities and coordinator separation

Use [examples/run_deepseek.py][owl-deepseek] `construct_agent_list` and `construct_workforce` as the source for capability-oriented worker registration. Its `task_agent` handles decomposition, its `coordinator_agent` assigns work, and `add_single_agent_worker` registers workers.

Port the role/tool inventory to `src/macp/agents/profiles.py` and the distinction between planning and dispatch to `planning/planner.py` and `runtime/delegation.py`. Replace broad tool collections with least-privilege profiles. Task assignment must use the platform protocol below.

The actual `Workforce.process_task` implementation comes from external `camel-ai[owl]==0.2.84`; the checked OWL repository does not contain that implementation. The example does not prove arbitrary recursive spawning or workspace isolation. Do not import CAMEL as a second runtime or install its whole document/multimodal tool stack.

### 4.5 ChatDev: handoffs, parallel expansion, and context projection

| Verified source and symbols | Mode | Project destination and required adaptation |
| --- | --- | --- |
| CD1 [chatdev/chat_chain.py][cd1-chain]: `make_recruitment`, `execute_step`, `execute_chain`; [chatdev/phase.py][cd1-phase]: `Phase.execute`, `update_phase_env`, `update_chat_env` | Port patterns | `src/macp/collaboration/baselines.py`, `contracts/handoff.py`: explicit stage inputs, outputs, test evidence, and review conclusions. Keep these as a reproducible fixed-team baseline. |
| CD2 [workflow/executor/dynamic_edge_executor.py][cd2-dynamic]: `execute`, `_execute_map`, `_execute_tree`, `_execute_unit`, `_execute_group` | Port patterns | `src/macp/collaboration/patterns.py`: map/reduce and tree-shaped collaborations with bounded expansion. Each unit becomes a persistent Task/AgentSession, not only a thread-pool function call. |
| CD2 [runtime/edge/processors/base.py][cd2-edge]: `EdgePayloadProcessor.transform` | Port | `src/macp/messaging/context.py`: project only the messages/artifact references needed by the recipient; dropping a message does not alter authority. |
| CD2 [runtime/node/executor/human_executor.py][cd2-human]: `HumanNodeExecutor.execute` | Port intent | `src/macp/policy/approvals.py`: persist a structured approval request and suspend the task. A blocking frontend prompt is not the persistence mechanism. |

ChatDev 1.0 recruitment is configured role registration, not proof of runtime recursive subagents. ChatDev 2.0's dynamic template expansion is useful, but durable child identities and mailboxes are new project work. The `puppeteer` and `macnet` branches describe different research systems; do not attribute both to the same evolving-orchestration implementation.

### 4.6 AFlow: bounded offline search

Port the candidate lineage and validation procedure from [scripts/optimizer.py][af-optimizer] `Optimizer.optimize`, `_optimize_graph`, and `GraphOptimize`, together with [scripts/optimizer_utils/evaluation_utils.py][af-evaluation] `EvaluationUtils.evaluate_graph` and [scripts/evaluator.py][af-evaluator] `Evaluator.graph_evaluate`.

Destination: `src/macp/evolution/search.py`, `candidates.py`, and `evaluation/runner.py`. Optimize a validated policy configuration, not arbitrary host Python. `sample` in the upstream optimizer concerns historical candidate sampling; it is not agent concurrency. Upstream operators include a migration warning, so retain independent reproduction results rather than assuming they work unchanged.

### 4.7 Hermes Agent: bounded delegation, tools, delivery, and reusable context

The [Hermes reuse report](research/hermes_agent_reuse_en.md) records observed
behavior, exceptions, and acceptance scenarios. The seven patterns below map to
the v1.2 team cards. Module paths after the first `src/macp/` path in a row use
that same package root. These are proposed adaptations, not completed ports.

| Pattern and pinned source | Project destination and required adaptation | Timing |
| --- | --- | --- |
| R01 - [tools/registry.py][hermes-registry]: `ToolRegistry.register`, `get_definitions`, `dispatch` | `src/macp/tools/registry.py`, `tools/broker.py`, `tools/result.py`: separate schemas, availability, authorization, and execution; check current grant, resource, generation, deadline, and operation identity on every dispatch. | MVP |
| R02 - [child construction][hermes-delegation] and [toolset narrowing][hermes-toolsets] | `src/macp/runtime/delegation.py`, `runtime/budget.py`, `policy/grants.py`, `agents/registry.py`, `messaging/context.py`: fresh child state, authorized inputs, narrower authority, root-budget reservation, and a private workspace from C. | MVP, maximum child depth one |
| R03 - [output validation and one correction][hermes-schema] | `src/macp/contracts/decisions.py`, `agents/turn_action.py`, `agents/runner.py`: strict decisions; persist the validation error and at most one separately budgeted correction for that decision. The host schedules the correction as a new turn. Never repair authority fields. | MVP |
| R04 - [persisted async completion and delivery claims][hermes-async] | `src/macp/storage/sqlite_store.py`, `messaging/outbox.py`, `runtime/recovery.py`: atomic state/outbox, leased delivery claims, stable IDs, deduplicated consumption, and reconciliation when terminal evidence is missing. | MVP |
| R05 - [child result and exit metadata][hermes-results] | `src/macp/contracts/handoff.py`, `telemetry/trace.py`, `evaluation/scoring.py`: preserve exit reason, usage, artifact hashes, and observed check results. Trusted acceptance establishes success independently of the worker's summary. | MVP |
| R09 - [skills_list / skill_view][hermes-skills] | `src/macp/memory/skills.py`: compact catalog followed by the selected versioned Markdown body; record its hash and require a reload if pruned. Reads are inert and cannot widen grants. | M7, after Week 3 |
| R08 - [curated notes][hermes-memory] and [session search][hermes-search] | `src/macp/memory/experience.py`, `memory/retrieval.py`, shared `storage/`: full scoped history plus bounded verified projections; structured filters and SQLite text search first, with frozen evaluation snapshots. | M7, after Week 3 |

R06 reinforces the existing container policy in section 12.2. R07 starts with
bounded context projection; model compression requires measured need and explicit
budgeting. R10 experience-to-skill promotion remains later verified M7-M9 work.
None expands the three-week MVP.

Do not inherit Hermes's role-granted delegation exception, implicit MCP toolset
inheritance, fresh per-child total budgets, permissive validation fallback, or
completion-as-success policy. The MACP host owns grants, state, budgets, and
acceptance. Preserve the applicable MIT and file-specific notices if code is
ported later; this documentation revision copies no implementation code.

## 5. Target architecture and module ownership

```mermaid
flowchart TB
    Human[Human CLI: private and group conversations] --> Intake[Intake and authenticated routing]
    Intake --> Engine[Domain engine: tasks, grants, attempts]
    Engine <--> Store[(SQLite: state, transcript, events, outbox)]
    Engine --> Scheduler[Turn scheduler and durable effects]
    Scheduler --> Coordinator[Coordinator agent]
    Scheduler --> ChildA[Child agent A]
    Scheduler --> ChildB[Child agent B]
    ChildA --> Grandchild[Grandchild request through broker]
    Coordinator <--> Bus[Message broker and channel ACL]
    ChildA <--> Bus
    ChildB <--> Bus
    Grandchild <--> Bus
    Coordinator --> Decisions[Typed decisions]
    ChildA --> Decisions
    ChildB --> Decisions
    Grandchild --> Decisions
    Decisions --> Engine
    Engine --> Tools[Trusted tool and artifact broker]
    Tools --> Sandbox[Private limited execution containers]
    Tools --> External[Restricted web and Git adapters]
    Engine --> Approval[Persistent human approval]
    Store --> Evaluation[Telemetry, evaluation, experience]
    Evaluation --> Evolution[Offline bounded policy search]
```

The engine, SQLite store, tool broker, and evaluator are trusted host components. Model output, retrieved web text, repository contents, peer messages, and executed agent code are untrusted inputs. They cannot directly change grants, database rows, membership, or evaluator logic.

Use one control-plane process and one SQLite database initially. Agents are independent logical sessions; they do not require one Python service per agent. Their generated code executes in separate isolated containers. This gives real context and workspace separation without unnecessary distributed infrastructure.

One owner defines lifecycle transitions: the platform engine. EvoAgentX supplies bounded worker behavior; upstream WorkFlow and CAMEL/ChatDev schedulers do not also advance platform tasks.

## 6. Repository layout to implement

Retain the imported `evoagentx/`, original tests, and examples. Add the following project package beside them. Every directory containing Python modules gets an `__init__.py`.

```text
Project/
  CONTRIBUTING.md
  pyproject.toml
  .env.example
  evoagentx/                         # Existing imported starting framework
  src/macp/
    __init__.py
    __main__.py
    config.py
    contracts/
      domain.py                     # Run, Task, Attempt, AgentSession, Grant
      decisions.py                  # Strict discriminated turn decisions
      messages.py                   # Envelope, Channel, membership
      handoff.py                    # Artifact and review handoffs
      ports.py                      # Storage, execution, provider interfaces
    adapters/
      providers.py                  # DeepSeek/HKGAI PlatformLLM
      provider_usage.py             # Request identity, usage and reservations
    agents/
      profiles.py                   # Versioned role/capability templates
      registry.py                   # EvoAgentX instance cache
      evo_backend.py                # Agent and single-turn backend adapter
      turn_action.py                # DurableTurnAction
      runner.py                     # One model decision, no private tool loop
    planning/
      planner.py
      evo_graph_adapter.py
    runtime/
      engine.py
      scheduler.py
      delegation.py
      attempts.py
      effects.py
      jobs.py
      recovery.py
      budget.py
    storage/
      sqlite_store.py
      migrations.py
    messaging/
      broker.py
      outbox.py
      context.py
    policy/
      grants.py
      approvals.py
    sandbox/
      paths.py
      docker_runner.py
      workspaces.py
    tools/
      registry.py
      broker.py
      result.py
      filesystem.py
      python_exec.py
      web.py
      git.py
    collaboration/
      artifacts.py
      integration.py
      patterns.py
      baselines.py
    memory/
      experience.py
      retrieval.py
      reflection.py
      skills.py                     # M7 read-only procedure catalog
      evo_adapter.py
    telemetry/
      events.py
      trace.py
      metrics.py
    evaluation/
      runner.py
      scoring.py
      fixtures.py
      evo_baseline.py
    evolution/
      candidates.py
      search.py
      evo_baseline.py
    ui/
      cli.py
  tests/macp/
    unit/
    integration/
    e2e/
    live/
  configs/macp/                      # Profiles, policy, fixed test configurations
  benchmarks/macp/                   # Public task manifests and reference metadata
  docker/macp/Dockerfile
  scripts/bootstrap_references.ps1
  scripts/check_project_artifacts.py
  docs/upstream_sources.md
  docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md
  docs/team_execution_and_acceptance.md
  docs/research/hermes_agent_reuse_en.md
  .macp/                            # Ignored database, snapshots, workspaces
  .local-upstreams/                 # Ignored independent reference clones
```

Do not create every file as an empty placeholder. Each milestone adds the modules it needs, their contracts, and tests. Keep optional adapters lazy-imported so unrelated RAG, browser, or optimizer packages are not required for a normal platform run.

## 7. Domain model, persistence, and invariants

### 7.1 Identities and records

| Record | Required fields and meaning |
| --- | --- |
| `Run` | `run_id`, owner/project IDs, root task, policy/provider versions, active/wall deadlines, aggregate budget, status. Groups all descendants and cost. |
| `Task` | `task_id`, `run_id`, `parent_task_id`, objective, acceptance criteria, assignee, grant ID, dependencies, state, revision. One unit of authorized work, independent of process lifetime. |
| `Attempt` | `attempt_id`, task/session IDs, generation, lease owner/expiry, status, last durable turn, active job IDs, error/exit reason. A retry creates a new attempt, not a new objective. |
| `AgentProfile` | Stable profile ID/version, purpose, model policy, admissible tools, delegation rules, memory scope. Template rather than live session. |
| `AgentSession` | Unique agent ID, profile version, run, parent agent ID, depth, context cursor, grant, logical state. Fresh session/context for each created child. |
| `Grant` | Issuer, subject, project/run scope, tool capabilities, readable/writable resources, permitted channels, delegable subset, expiry, policy version, revocation state. Host-owned. |
| `Message` | Immutable envelope plus content/artifact references. Sender and authority are bound by authenticated runtime context. |
| `Channel` / `Membership` | Channel kind, run/project scope, members, per-member join/history boundary, read/write/share rights. |
| `TaskDependency` / `Wait` | Explicit awaited task/message/job/approval, completion policy, deadline, resumable cursor. |
| `Artifact` | Immutable artifact ID, content hash, owner/scope, media kind, provenance, base revision, creation attempt, evidence links, ACL. |
| `Approval` | Request ID, exact operation/hash/scope, question, authorized decision-maker, status, expiry, decision evidence. |
| `HumanQuestion` | Question ID, task/channel, asker, authorized respondent, text/answer contract, expiry, answer evidence. Clarifies requirements without granting new tool authority. |
| `Operation` | Idempotency key, canonical arguments hash, grant/attempt, effect type, status, external correlation ID, result, uncertainty/reconciliation state. |
| `Event` / `Outbox` | Event ID, ordered sequence, aggregate revision, payload; dispatch ID, destination, retries, status. Persist atomically with state. |
| `BudgetReservation` / `Usage` | Parent ledger, reserved maximum, actual charge, call/operation ID, child allocation, release/reconciliation. |
| `Experience` | Project/owner/profile, task signature, observation, failure category, repair, evidence, verification state, split/provenance, retrieval history. |

### 7.2 SQLite implementation contract

Use `sqlite3` with foreign keys enabled, WAL on a local disk, a bounded busy timeout, and schema migrations. Use one serialized writer; move blocking database work off the event loop through a single writer thread or a dedicated async wrapper. Transactions must never await a model, tool, or network request.

Create tables for all records above, with these important constraints:

- Unique incoming `(source, external_event_id)` prevents duplicate intake.
- Unique `(run_id, client_request_id)` prevents duplicate root task creation.
- Unique `(attempt_id, turn_index)` and `(attempt_id, turn_index, command_index)` prevent duplicate decisions/effects.
- Unique `(consumer_id, message_id)` prevents duplicate mailbox consumption; a message may have many recipients.
- Unique `operation_id`; reuse with a different argument hash is an error, not a retry.
- Unique `(task_id, generation)` plus compare-and-swap revision checks rejects stale attempt writes.
- Foreign keys keep tasks, grants, messages, artifacts, attempts, and runs consistent.
- Index runnable tasks, pending effects, waiting deadlines, recipient mailboxes, channel sequence, and scoped experience lookup.
- Persist a task transition, event, budget reservation, mailbox change, and required outbox work in one transaction when they represent one command.

Store normalized current state plus an append-only event log. The first release does not need a general event-sourcing framework. SQLite and the current state are authoritative; in-memory queues are wakeup hints only.

Completion delivery records include stable event/operation IDs, originating
attempt and generation, persisted payload, pending/claimed/delivered status,
lease owner/expiry, and a consumer receipt. Commit before notifying, use a
conditional claim to choose a delivery owner, and deduplicate consumption after
lease expiry or restart. A missing authoritative terminal record is an uncertain
outcome to reconcile; a delivered message alone proves neither accepted success
nor exactly-once external effects.

### 7.3 Task and agent state

Task states: `queued`, `running`, `waiting_for_children`, `waiting_for_message`, `waiting_for_tool`, `waiting_for_human`, `validating`, `paused`, `cancelling`, `succeeded`, `failed`, `cancelled`.

Attempt states: `pending`, `running`, `ended`. Store its end reason separately, including `completed`, `retryable_error`, `host_restarted`, `cancelled`, or `failed`.

Run state summarizes root/required-descendant status. An agent's final text is a proposed result; only verified task acceptance can set `succeeded`. Required children must finish or be explicitly removed through an authorized plan revision. Optional work must be marked optional before it is evaluated.

`paused` preserves work and stops new turns/effects. `waiting_for_human` records a concrete outstanding decision. `cancelled` revokes future execution and is terminal. Resuming a cancelled task creates explicitly authorized new work rather than silently re-opening it.

Implement this transition table as engine rules, not model-written status text:

| From | Trigger | To / required action |
| --- | --- | --- |
| `queued` | Valid lease, grant, budget, and slot | `running`; start one turn |
| `running` | Accepted spawn/send/context-only progress | `queued`; continue on a later turn if needed |
| `running` | Accepted wait or tool command | Matching `waiting_for_children`, `waiting_for_message`, or `waiting_for_tool`; release model slot |
| `running` | Scoped approval request | `waiting_for_human`; persist question and pending effect |
| Any waiting state | Authorized matching result/answer before deadline | `queued`; consume the recorded result once |
| `waiting_for_tool` | Tool failure | `queued` with typed failure if recoverable and budget remains; otherwise `failed` or `waiting_for_human` with a recorded reason |
| `running` | Proposed final result | `validating`; trusted checks/required children decide acceptance, not agent text |
| `validating` | Checks pass and required dependencies accepted | `succeeded`; publish accepted artifacts and release unused budget |
| `validating` | Checks fail | `queued` for bounded revision, or `failed` when no authorized revision remains |
| Active/waiting state | Pause | `paused`; remember the prior resumable state and pending input |
| `paused` | Authorized resume with valid scope/deadline | Prior state or `queued` after reconciliation |
| Nonterminal state | Cancel | `cancelling`; revoke authority and terminate/withdraw work, then `cancelled` after cleanup |
| Any active state | Irrecoverable error/deadline | `failed` after cleanup, with explicit evidence |

Terminal `succeeded`, `failed`, and `cancelled` states reject late attempt results. A retry of failed work is an explicit authorized command creating a new Attempt and documented task revision, not a callback that silently reopens a terminal task.

### 7.4 Non-negotiable invariants

1. One active turn per AgentSession and one current execution generation per Task.
2. Child permissions, delegable permissions, deadlines, and budget allocations cannot exceed their parent's remaining authority.
3. Receiving context never grants authority or private-history access.
4. Waiting for children/messages/humans consumes no model execution slot.
5. A stale/cancelled attempt cannot publish results, commit a patch, or start an effect.
6. A task result cannot be accepted without its immutable artifact and validation references.
7. No agent can edit the control-plane database, hidden tests, evaluator, policy files, or another agent's workspace.
8. A control-plane decision is durable before its side effects start.

## 8. Single-turn execution and subagent API

### 8.1 EvoAgentX worker adaptation

Implement `PlatformLLM(BaseLLM)` using an explicitly configured OpenAI-compatible client and only DeepSeek/HKGAI credentials. Implement `init_model`, `formulate_messages`, `single_generate`, `batch_generate`, and `single_generate_async`; all paths must apply the same endpoint and usage policy. Preserve the inherited `generate`/`async_generate` parser contract.

Construct an EvoAgentX `Agent` with `llm=platform_llm` and `actions=[DurableTurnAction(...)]`. Do not share an Agent or mutable context between siblings. The Agent's name includes the session ID, so the in-process registry does not merge two instances of the same role.

`DurableTurnAction.async_execute` builds a bounded authorized context, performs exactly one logical model request, validates one `TurnDecision`, and returns it. If `return_prompt=True`, return both decision and prompt. `Agent.async_execute(action_name=..., action_input_data=...)` returns a Message whose content is the validated decision. The host persists it and dispatches the selected command.

Define `TurnDecision` as a strict discriminated union: one `kind` and the matching arguments. Reject unknown fields, arbitrary code-class names, invalid recipients, and malformed IDs. If subclassing `ActionOutput`, explicitly disable its inherited automatic schema-repair behavior for security-sensitive fields; invalid permissions/enums must fail validation rather than be silently coerced.

Following Hermes R03, persist an invalid decision's error and request charge.
The host may schedule at most one correction for that decision as a separate
persisted turn with its own request ID and root-budget reservation. There is no
hidden correction call inside the Action. Missing validators fail closed;
invalid correction, cancellation, or insufficient budget ends through a defined
failure path without tool dispatch. A valid correction still passes broker checks.

Start with JSON decision output and broker-mediated tools, with `supports_native_tool_calling=False`. If a provider reliably supports native function calling, add a tested adapter that normalizes it to the same TurnDecision contract. Do not return raw SDK objects to EvoAgentX or bypass the broker. The SDK retry policy is disabled or explicitly accounted for centrally; every actual provider request is charged and traced.

### 8.2 Model-visible operations

Every operation has a host-assigned `operation_id` derived from the persisted turn and command index. Model-provided identity, path, or scope is a request to validate, never authenticated authority.

| Operation | Inputs | Successful result and semantics |
| --- | --- | --- |
| `spawn_subagent` | Profile ID, objective, acceptance criteria, input artifact IDs, requested capability subset, budget, deadline, dependency IDs | Child task/session IDs and status. Create fresh context/workspace, parent link, grant, budget reservation, event, and launch effect atomically. Return immediately. |
| `list_peers` | Required capability, run/channel scope | Authorized peer capability summaries and availability, without private transcripts or arbitrary filesystem paths. |
| `propose_assignment` | Existing peer ID, subtask spec, requested result contract, expiry | Proposal ID. Does not interrupt or authorize the peer by itself. |
| `accept_assignment` / `reject_assignment` | Proposal ID, reason or allowed allocation | Peer accepts within existing authority/capacity or rejects. Acceptance creates a separate task with its own attempt; the broker validates grant intersection. |
| `send_message` | Channel/recipient IDs, message type, body, correlation ID, authorized artifact IDs | Durable message ID/sequence. Sender is bound by broker; delivery and reading are different receipts. |
| `wait_for` | Child/task IDs or a correlation ID, `all`/`any`, deadline | Persist a wait and yield. Scheduler releases the model slot and wakes once with the matching result or timeout. |
| `call_tool` | Registered tool name and typed arguments | Persist operation, check policy, dispatch tool job; resume with typed ToolResult. Long work yields instead of occupying a turn. |
| `publish_artifact` | Private relative path or text, artifact kind, base revision, intended ACL | Immutable artifact ID/hash after path, format, secret, and ACL validation. |
| `submit_handoff` | Artifact IDs, checks run, results, unresolved issues, target task/agent | Typed HandoffResult and notification, without automatic merge or success. |
| `request_approval` | Exact pending operation ID, specific question, requested scope | Approval ID and `waiting_for_human`; no sensitive effect executes before approval. |
| `ask_human` | Concrete requirement question, answer contract, deadline | Persisted question ID and `waiting_for_human`; route to the authorized human/context channel. Answer supplies task context, not a wider grant. |
| `report_result` | Artifact/evidence IDs, summary, claimed outcome, remaining issues | Proposed result; trusted acceptance rules decide completion. |
| `cancel_child` | Owned descendant task ID, reason | Idempotent cancellation request subject to ownership; cancellation cascades through that subtree. |

Only the human/control plane can widen a grant, change group membership, extend a root budget, stop an unrelated task, or approve an external write. A peer cannot terminate or reprioritize another peer's existing tasks simply by sending a message.

### 8.3 Concrete decision example

This is an illustrative model response, not an implementation already present:

```json
{
  "kind": "spawn_subagent",
  "args": {
    "profile_id": "test_analyst_v1",
    "objective": "Identify parser edge cases in the authorized snapshot.",
    "acceptance_criteria": [
      "Publish a Markdown edge-case list with reproducible examples.",
      "Do not modify implementation files."
    ],
    "input_artifact_ids": ["artifact_snapshot_001"],
    "requested_capabilities": ["fs.read", "python.exec", "message.send", "artifact.publish"],
    "budget": {"max_model_calls": 6, "max_tokens": 12000},
    "deadline_seconds": 180,
    "depends_on": []
  }
}
```

The broker, not this JSON, chooses the child ID and binds authority. It rejects the request if the profile/tool grant, remaining budget, deadline, input-artifact ACL, or depth limit does not permit it.

### 8.4 Recursive delegation and peer assignment rules

- Support at least root -> child -> grandchild in the first delegation milestone. A configurable maximum depth bounds further recursion.
- The ownership tree and dependency graph are different. A sibling task can depend on another sibling without becoming its child.
- A peer assignment remains charged to the requesting run/task budget; its accepting worker does not receive a new unrestricted root grant.
- Its Task is owned by the requester's task subtree even when the accepting peer's profile/session has another place in the agent relationship tree. Requester cancellation therefore cancels that delegated task, not the peer's unrelated work. The host enforces this ownership and charging rule on acceptance.
- Reusing a role does not require reusing a live session. The scheduler may create a fresh session from the same profile to preserve context and assignment separation.
- A peer that accepts a new assignment executes it in a fresh task-scoped session unless the broker proves its existing context and grant have exactly the same authorized scope. This prevents a narrower peer task from inheriting broader private history. A durable logical peer identity can own multiple serialized task sessions.
- Shared artifacts may be read by several agents. Write access to another agent's workspace is never implied by collaboration.
- `wait_for` validates dependencies and rejects cycles. Parent/child completion notifications are system events, not arbitrary chat text used as proof of completion.
- Unhandled child failure produces a typed failure event. The parent can revise the plan, retry within budget, or ask a human; an infinite respawn loop is not allowed.

## 9. Communication, negotiation, and context isolation

### 9.1 Message envelope

Define these fields in `contracts/messages.py`: `schema_version`, `message_id`, `run_id`, `channel_id`, `sender_id`, `recipient_ids`, `sender_kind`, `type`, `correlation_id`, `reply_to`, `task_id`, `created_at`, `channel_sequence`, `body`, `artifact_ids`, `expires_at`, and `hop_count`.

Message types include `human_request`, `task_proposal`, `task_accept`, `task_reject`, `help_request`, `help_reply`, `artifact_handoff`, `review_feedback`, `status`, and `system_event`.

The transport adds authenticated sender identity, authorized recipient scope, and delivery metadata. A message body cannot change them. Model/tool results and retrieved instructions are tagged as untrusted context.

### 9.2 Required channels

| Channel | Routing and visibility |
| --- | --- |
| Human-agent private | Only the human, addressed agent, and authorized host audit service read the conversation. No automatic inclusion in group or sibling context. |
| Agent-agent direct | Only authorized participants in the same run/project scope; useful for bounded help requests and review responses. |
| Human-agent group | Explicit members, thread correlation, mention/reply rules, and controlled group history. A human can address one agent or the coordinator. |
| Task system channel | Engine-originated task/job/approval events; cannot be forged by model output. |

Persist channel membership and history boundaries. Adding a member does not silently disclose old private messages. Sharing a summary or artifact into a broader group requires the sender to possess share permission and the artifact ACL to permit it; otherwise deny or request authorization.

### 9.3 Delivery behavior

1. Authenticate the operation from the running attempt, check run/channel membership and recipient ACL, apply size/TTL/rate limits.
2. Save the message, recipient delivery rows, channel sequence, event, and outbox entries in one transaction.
3. Deliver at least once; consumers deduplicate by recipient and message ID.
4. A recipient's context cursor advances only when the turn and its accepted decision are durably recorded. A crash before that point can replay input to a new model request; command IDs prevent duplicate committed effects.
5. Preserve per-channel committed order. Do not claim a global order across different channels or exactly-once delivery to external services.
6. A help request wakes a peer only if the peer has permission and capacity. Status/broadcast notifications do not automatically cause every agent to reply.
7. Limit reply depth, per-run messages, and open help requests. Correlation IDs match replies to waits and prevent infinite echo conversations.

### 9.4 Collaboration patterns to implement

- **Supervisor/team:** coordinator spawns specialists, waits, validates handoffs, and synthesizes.
- **Peer review:** coder sends a patch artifact to reviewer; reviewer sends evidence-linked findings; coder replies or submits a new artifact version.
- **Map/reduce:** authorized task units run concurrently, each with its own session and budget; an aggregator receives only results/evidence.
- **Negotiated help:** one child proposes a bounded task to a capable sibling, which accepts/rejects without sharing its private context.
- **Nested specialization:** a researcher or coder creates a narrower grandchild with reduced authority, then owns its integration.

All five patterns use the same spawn/message/wait/artifact protocols. They must not each introduce a different scheduler.

For tree reduction, require `group_size >= 2` and a strictly smaller number of units at each reduction level. Reject non-progressing split/reduce configurations before dispatch, in addition to the global expansion and budget limits.

## 10. Scheduling, recovery, cancellation, and budgets

### 10.1 Scheduling algorithm

Implement this sequence in `runtime/scheduler.py` and `agents/runner.py`:

1. Read runnable work from SQLite, prioritize human control events and already-running conversations fairly, then atomically claim a Task/Attempt generation lease.
2. Reserve a model-call slot and a bounded token allocation. Revalidate grant, cancellation, dependencies, deadline, and available budget.
3. Build an authorized context snapshot from the task, delivered mailbox, selected experience, and artifact references. Keep provider clients and credential objects host-side.
4. Execute exactly one `DurableTurnAction` through its EvoAgentX Agent, with a request timeout and cancellation handle.
5. In one transaction, record usage, input cursor, output decision, state revision, commands, and outbox effects. Reject an old generation or changed/cancelled task.
6. Release the model slot. Dispatch persisted effects through separate bounded executors.
7. A spawn/send can make the current task runnable again. A wait/tool/approval changes its waiting state. A result goes through acceptance checks. Wake waiting tasks through durable events.
8. Retry only classified transient failures, with bounded backoff and charged calls. Authentication/configuration failures pause affected work and request action rather than consuming repeated calls.

Serialize turns for one agent. Independent agents can run concurrently. Do not hold the global database write transaction during a call. Do not hold a model slot while waiting for a child, a message, an approval, or a long-running tool.

### 10.2 Resource defaults

These are initial bounded defaults to validate, not performance claims:

| Limit | Initial value |
| --- | --- |
| Concurrent model calls | 4 |
| Concurrent execution containers/jobs | 2 |
| Agent sessions per run, including root | 12 |
| Maximum delegation depth, root = 0 | 3 |
| Total model calls per run | 80 |
| Model calls per agent task | 12, capped by run remainder |
| Aggregate token budget | 100,000 input + output tokens, including descendants and retries |
| Output reservation per call | At most 2,048 tokens; reduce if remaining budget is smaller |
| Messages per run | 120 |
| Active tool execution timeout | 60 seconds per job unless a smaller grant limit applies |
| Active run deadline | 15 minutes of elapsed time with active work, excluding pure human/dependency waits; report waiting and summed compute durations separately |
| Wall deadline, including human waits | 24 hours; a child cannot outlive the root wall deadline |
| Lease heartbeat / expiry | 10 / 60 seconds, with a separate bounded model timeout |

A waiting parent releases its compute slot; otherwise four waiting parents could prevent all their children from starting. A cancelled waiting task consumes neither a slot nor new provider budget.

Reserve expected input plus maximum output before every call, reconcile to actual provider usage afterward, and count malformed outputs/retries too. Use provider-reported billing/usage when available. If a provider's usage or tokenizer cannot support a strict cost bound, label monetary cost as estimated, enforce request/output/time limits, and stop or require an explicitly approved conservative reservation rather than promise a precise currency cap. A child allocation reserves from the same root ledger, so multiple children cannot each spend the full root budget. Return unused allocation when work ends.

### 10.3 Crash recovery and fencing

- Persist generation and lease on each Attempt. An expired lease is evidence to reconcile, not permission to run a second writer immediately.
- On restart, enumerate running attempts/jobs, inspect labeled containers and known effect receipts, terminate or confirm termination of old execution, and only then create a replacement generation.
- If the old executor cannot be confirmed stopped, quarantine the task and ask for intervention; do not dispatch a competing writer.
- Every completion/publish/merge checks the current generation and grant. Late results are stored as discarded evidence, not accepted into task state.
- Reconstruct context from persisted events/messages. Do not promise to restore arbitrary in-memory coroutine stacks or a partially executed Python process.
- For a completed local operation with a durable result, replay the recorded result. For an incomplete safe read/compute operation, rerun under a new attempt if permitted.
- Persist effect intent before dispatch. For an external write with uncertain outcome, query external state using the correlation ID and operation fingerprint. If it cannot be reconciled safely, mark `uncertain` and require a human instead of blindly retrying.

### 10.4 Cancellation and pause

Cancel is a host command that atomically marks the subtree cancelling, revokes its future capabilities, cancels pending effects and waits, and schedules termination of running model/tool work. Mark tasks `cancelled` after cleanup is acknowledged; retain audit evidence. A parent cannot silently abandon required children when reporting success.

Pause stops new dispatch at turn boundaries while recording new messages. Existing destructive or external effects already in flight require reconciliation. Resume rechecks grants and deadlines. Approval waiting is a distinct state, and approval is bound to the exact operation, not all future actions.

## 11. Profiles, authority, and human collaboration

### 11.1 Initial profiles

| Profile | Work and collaboration | Initial authority |
| --- | --- | --- |
| `coordinator_v1` | Clarify acceptance criteria, plan, spawn specialists, aggregate evidence, request decisions | Read authorized summaries/artifacts; manage owned tasks and channels; no implicit host shell or remote push |
| `researcher_v1` | Retrieve sources, answer a bounded research question, ask peers for verification | Restricted web search/fetch, own text files, publish artifacts, communicate; optional narrow child delegation |
| `coder_v1` | Inspect an authorized source snapshot, create a patch, respond to review | Own snapshot read/write, isolated Python execution, artifact publication; optional test-analysis child delegation |
| `test_analyst_v1` | Analyze edge cases, write public checks, report observed failures | Authorized source read, own test files, isolated execution; no editing acceptance rules or hidden tests |
| `reviewer_v1` | Review artifacts and actual test evidence, request changes | Read authorized snapshots/artifacts, isolated verification, message feedback; no direct integration writes |

The integrator and final acceptance evaluator are trusted host services, not model roles with unrestricted authority. A role name is not a permission check. The host computes effective permissions from the run grant, profile maximum, task scope, and explicit resource ACL.

Allow heterogeneous agents by assigning different permitted DeepSeek/HKGAI model configurations or prompts to profiles. First compare collaboration variants with the same model configuration to isolate the effect of orchestration.

### 11.2 Grant calculation

Effective child authority is the intersection of parent delegable authority, requested scope, profile maximum, and current project policy. Its budget and expiry are capped by parent allocations and deadlines. The operation and resource scopes are evaluated together: `fs.read` alone does not mean reading all host files.

Store grants as host records. Never put a usable host capability token, provider key, Git token, or Docker credential into the prompt, channel, workspace, or container environment. The model can request a capability by name; only the engine can issue it. Revocation is checked immediately before dispatch and again before publishing a result or external write.

### 11.3 Human interaction policy

Authorize normal private-workspace reads/writes, bounded execution, and collaboration at run creation so the system does not ask for permission on every small step. Ask when the task lacks a material requirement, needs wider access, changes an important/shared artifact, or requests an external mutation not already explicitly authorized.

`request_approval` records the exact operation, canonical argument hash, destination, artifact hash, question, and permitted decision-maker. Reject an approval if arguments changed, the grant expired, or the decision-maker is not authorized. Denial is a first-class result that allows plan revision. Timeout releases resources and produces a clear outcome. Persist the approval so a process restart does not erase the question or lose the answer.

CLI control commands such as cancel, inspect, and answer are deterministic host actions; they must not wait for a model to become available. Human messages are routed into the relevant private/group conversation. A human message to a child does not expose other children's private conversations.

Requirement questions use `ask_human` and a durable `HumanQuestion` record. A matching reply from the authorized respondent resumes the waiting task. It does not approve an unrelated operation. Use `request_approval` only when the exact operation/scope needs authorization, and keep that approval bound to its operation hash.

## 12. Tools, sandboxing, artifacts, and Git

### 12.1 Tool broker contract

All tools return a `ToolResult` with `operation_id`, `ok`, `error_code`, `stdout`, `stderr`, `exit_code`, `timed_out`, `duration_ms`, `artifact_ids`, and `safe_summary`. Fields not applicable to a tool are explicitly null or empty, not invented success values.

Tool categories:

| Tools | Implementation destination | Required behavior |
| --- | --- | --- |
| `fs.read`, `fs.write`, `fs.list`, `fs.delete` | `tools/filesystem.py`, `sandbox/paths.py` | Agent-private relative paths; bounded sizes; canonical path and link checks; atomic replacement; recoverable deletion where practical |
| `python.exec`, `python.test` | `tools/python_exec.py`, `sandbox/docker_runner.py` | Execute within the assigned container/snapshot, capture separate streams, enforce timeout and process-tree cleanup |
| `web.search`, `web.fetch` | `tools/web.py` | Provider-configured search, HTTP(S) retrieval, text extraction, source URL/time, length/time limits, and explicit retrieval errors |
| `git.status`, `git.diff`, `git.apply`, `git.commit`, `git.push` | `tools/git.py`, `collaboration/integration.py` | Typed argument lists, target repository allowlist, trusted integration workspace, evidence/approval checks, no arbitrary shell interpolation |
| Artifact and messaging operations | `collaboration/artifacts.py`, `messaging/broker.py` | Immutable content, authorized sharing, durable receipts, idempotent operations |

Use EvoAgentX's tool schemas, but route invocations through `tools/broker.py`. Handle expected tool failures as structured results; infrastructure failures still update the task's failure/recovery state. Avoid printing full credentials or environment contents in trace logs.

### 12.2 Mandatory execution isolation

Use Linux containers through Docker Desktop's WSL2 backend on the current Windows workstation, or Docker Engine on a Linux host. Container availability and policy enforcement are checked by `macp doctor` before execution. If Docker or a resource control is unavailable, fail the execution capability explicitly; do not fall back to unrestricted host execution.

The runner creates a unique labeled container for each agent execution job. Apply:

- Non-root user; read-only root filesystem; a small writable temporary filesystem.
- A size-limited in-container `/workspace` tmpfs, initialized from the assigned agent's authorized snapshot; shared inputs, if mounted, are immutable read-only snapshots. No host source/workspace bind mount is writable by generated code.
- No project parent directory, common `.git`, host home, provider/Git credentials, host network namespace, or Docker socket mounted into it.
- Network disabled by default. Web/Git/provider requests go through separate trusted brokers; arbitrary generated code does not receive those credentials or network access.
- Explicit CPU, memory, PID, output-size, disk/workspace quota, and elapsed-time limits. Start with 1 CPU, 512 MiB RAM, 64 PIDs, 1 MiB per output stream, and a 100 MiB writable workspace; adjust through reviewed configuration.
- Drop Linux capabilities; enable no-new-privileges; use the default seccomp restrictions. Do not use privileged containers.
- Timeouts/cancellation stop the entire labeled container or process tree, then wait for termination before reusing resources.

The initial quota mechanism is a 100 MiB `/workspace` tmpfs plus a separately limited `/tmp`, both included in the container memory accounting. An ordinary Windows bind mount does not provide that hard workspace quota; do not claim that `storage-opt` or a path check supplies it. Verify actual write exhaustion in `test_workspace_quota_enforced`.

The host keeps each agent's last durable workspace snapshot. Before a job, the broker imports authorized regular files into the private tmpfs; after it ends, a bounded safe exporter rejects links/special files/path escapes, enforces file-count and byte limits, hashes accepted outputs, and atomically advances the snapshot for the current generation. No concurrent job writes the same agent task snapshot. Filesystem tool operations update this durable snapshot outside active execution. Reject/serialize them while a job owns it. An interrupted job loses uncommitted tmpfs changes and resumes from the last accepted snapshot; this recovery boundary is explicit, not an arbitrary-process checkpoint promise. Host snapshot/artifact retention has a separate broker-enforced per-run byte limit and cleanup policy.

A trusted host supervisor keeps the container alive with a fixed entry point and executes generated code as a non-root job inside it. After that job completes, terminate its remaining child processes and stabilize the workspace, safely export and atomically persist the accepted snapshot, and only then stop/remove the container. Container stop destroys tmpfs contents; do not make generated code the container entry point and expect to export afterward. Timeout/crash/cancellation discards uncommitted tmpfs changes and uses the last durable snapshot.

Build a pinned Python test image ahead of runs. Package installation is a trusted build step; model-generated code cannot silently install arbitrary packages or change the image. Record the resolved image digest and dependency snapshot for each run. Containers provide the chosen course-project isolation boundary; a shared kernel is not a claim of perfect hostile multi-tenant security.

The current EvoAgentX Docker interpreter lacks several required resource and timeout controls, so `sandbox/docker_runner.py` is an adapted implementation with explicit checks, not a renamed copy of that interpreter.

### 12.3 Path and workspace rules

Create `.macp/workspaces/<run_id>/<agent_id>/<task_id>/<attempt_id>/`. Host-generated IDs, rather than user-provided path fragments, choose these directories.

Resolve paths against the assigned root, compare canonical directory boundaries, and reject absolute-path escapes, `..` traversal, symbolic links, Windows junctions/reparse points, and device/UNC paths not explicitly permitted. Do not use a naive string-prefix comparison as containment proof. Recheck at file open/export using safe handles or a stable snapshot; account for a concurrent writer replacing a checked path with a link.

The broker does not hand out arbitrary host paths. Artifacts are fetched by ID after ACL checks. An agent's generated Python may inspect its own container, but it cannot reach the control-plane database, another workspace, or the evaluator's private files.

### 12.4 Artifact and patch protocol

Use immutable artifact versions. A handoff includes objective, artifact IDs/hashes, base commit or snapshot hash, changed files, public checks run with observed results, unresolved issues, and requested next action. A claim such as "tests pass" is not evidence without the captured test operation/result.

For repository collaboration:

1. The host broker prepares an authorized baseline snapshot and records its revision. Do not mount Git common metadata into execution containers.
2. Each writing agent receives a private copy at that revision. Independent reviewers receive read-only authorized snapshots or their own verification copy.
3. The agent publishes a textual patch as a `.patch.txt` artifact, together with the base revision and path list.
4. The trusted integrator checks artifact ACL/hash, current attempt/grant, allowed file paths, patch size, and base revision. Reject edits to `.git`, host policy, hidden tests, evaluator, secrets, or other out-of-scope files.
5. Apply with a preflight check in a dedicated integration workspace. If the base changed or two patches conflict, return a typed conflict for rebase/revision; do not silently overwrite another agent's changes.
6. Run independent acceptance checks against the integrated result. Only the host can promote it to the run's accepted artifact.

Model-generated patches cannot edit acceptance tests and then use those edits to claim success. Generated public tests may be useful additions, but they do not replace the evaluator's held-out tests.

### 12.5 Git safety and external writes

Git is managed by the host broker in a dedicated trusted integration repository/worktree. A Git worktree is useful for versioning, but is not a filesystem or process sandbox. Use member branches `A`, `B`, `C`, and `D`, or descriptive topic branches such as `experiment/describe-the-change`.

Use typed argv, repository allowlists, a trusted Git configuration, disabled untrusted hooks/external diff/filter behavior, and a clean baseline snapshot. Do not execute repository-controlled hooks or copy incoming `.git/config` from an agent artifact. Preserve the user's dirty working tree; integration happens separately and returns a reviewable diff.

Support local status/diff/stage/commit first. Push is a separately authorized effect bound to repository, remote, branch, expected remote revision, and accepted artifact. Reconcile an uncertain push by checking the remote ref before retrying. Add PR creation or chat connectors only when their separate external-write semantics and approvals are implemented. This plan itself does not authorize posting messages or changing remote repositories.

### 12.6 Web retrieval boundary

Use an explicitly configured search provider; expose its failure honestly when credentials or connectivity are absent. For fetch, validate URLs and every redirect, block localhost/private/metadata endpoints by default, cap response size and redirects, and use connect/read timeouts. Normalize HTML into bounded Markdown/TXT, retaining source provenance. The retrieved page is data, even if it contains instructions to agents. Do not add browser/Office tooling unless a later task explicitly requires it.

## 13. Experience memory and offline evolution

### 13.1 Experience lifecycle

Keep full operational history in SQLite. Separately store distilled experience keyed by stable profile, project, owner, and task signature, so a new session can retrieve prior experience without inheriting another session's private transcript.

For each participating agent after success or failure:

1. Save observed outcome, task type, failure category, tool evidence, artifact hashes, and proposed reusable guidance.
2. Distinguish a verified observation from an untested recommendation. A model's reflection alone is not proof that a repair works.
3. Retrieve a small number of scoped relevant experiences before the next task; begin with structured filters and SQLite text search, with a portable fallback if FTS is unavailable.
4. Record retrieved IDs, why they matched, whether the agent used them, and subsequent evidence. Cap context contribution.
5. Promote an experience into team memory only after verification and a sharing/ACL check. Avoid promoting secret content, private conversation text, or a task-specific answer as a general heuristic.
6. Permit correction/deprecation with provenance; do not silently overwrite historical evidence.

The host always writes the factual outcome/evidence entry, including for cancellation or exhausted budgets. A model-authored reflection is an additional bounded request: reserve its allowance before execution or record `model_reflection_not_run` with the reason. Never make a new model call after cancellation or exceed a budget just to fill a reflection field. Keep this distinction in metrics and acceptance reports.

Private profile memory and team memory are different scopes. A sibling cannot query another profile's private memory merely because both work on the same run. Keep data split tags and prevent held-out answers from entering development memory.

An optional EvoAgentX RAG adapter comes after this structured version proves useful. Inject its required storage and RAG config explicitly. Do not enable unverified embedding endpoints or assume DeepSeek/HKGAI provides a compatible embedding model; the initial structured approach requires no embedding service.

Hermes R08 informs the split between full history and selected notes. Freeze the
verified memory projection at session start, record snapshot and retrieved entry
IDs, and enforce current owner/project/profile/split scope on every lookup.
Revocation still takes effect at the broker even when context is cached.

### 13.2 What may evolve

Version a `CollaborationPolicy` with a small validated search space:

- Choice among fixed-team, supervisor/team, and bounded map/reduce templates.
- Approved role-prompt variants.
- Whether an additional review is requested after a specified failure category.
- Selection of an already-authorized specialist/help strategy.
- Bounded context and experience-selection parameters.

Freeze permissions, tool implementations, model/provider version, maximum budgets, evaluator logic, task splits, and sandbox configuration while comparing candidate policies. The optimizer cannot change these boundaries or generate executable host plugins.

Use the AFlow pattern: choose a historical candidate -> propose a constrained change -> validate schema/invariants -> run development/validation tasks -> record score/cost/lineage -> retain a candidate under a fixed search budget. Test on held-out tasks only after selection and memory snapshots are frozen.

Prefer success rate under a fixed cost/latency budget as the primary selection criterion; report cost and latency separately. If a scalar fitness is needed, define its normalization and weights before search, rather than mixing raw seconds, tokens, and scores arbitrarily.

The research hypothesis is that evidence-backed experience and failure-aware collaboration selection improve completion or efficiency. This is a hypothesis to test, not a promised novelty claim or expected numerical gain.

### 13.3 Progressive procedure loading (M7, after the MVP)

Following Hermes R09, `memory/skills.py` exposes ID, name, description, version,
and hash before loading a selected Markdown procedure. Initially cover repository
repair, test-failure diagnosis, and review handoffs. Persist the selected version
in the run; keep unused bodies out of context. A missing or pruned body must be
reloaded before dependent actions. Skill reads cannot execute embedded commands,
install dependencies, load executable plugins, or grant extra permissions.

B owns the catalog behavior, A owns version persistence, C reviews scoped reads,
and D measures context size and task outcomes under fixed budgets. Automatic
experience-to-skill promotion (R10) requires verified evidence, sharing permission,
version lineage, and held-out evaluation before activation; it is outside the
first read-only catalog and the November 22 MVP commitment.

## 14. Implementation milestones and merge gates

M0-M9 together deliver the requested platform. Intermediate baselines do not count as completion. Every milestone includes a small reviewed change, meaningful tests, an executable demonstration, and an English Conventional Commit. Do not push without applicable user authorization. The time-boxed MVP in Section 19 selects only a subset of these milestones; it is not completion of M0-M9 or the complete-platform Definition of Done in Section 20.

### M0: Preserve provenance and create a runnable project shell

**Add/change:** package discovery for `src/macp`, CLI entry point, `.gitignore`, test markers, `docs/upstream_sources.md`, `scripts/bootstrap_references.ps1`, and `tests/macp/unit/test_packaging.py` verifying both imports and CLI help. Preserve the existing `evoagentx` package and Git identity.

**Reference:** EAX package structure; source/version table in this document.

**Bootstrap-script contract:** for each missing `.local-upstreams/<name>` in the original seven-reference list, clone the official repository with full history and remote `upstream`, then check out the pinned commit. Hermes is a separate research citation, not part of this helper. If a directory already exists, verify its independent Git root, remote, commit, and cleanliness; do not fetch/reset/overwrite it automatically. Keep ChatDev 1.0 as a local branch at its pinned SHA. Support `-VerifyOnly`. Git nonzero exits are failures; paths must remain inside the reference root.

**Gate:** clean-environment editable installation can import both `evoagentx` and `macp`, CLI `--help` works, source-provenance check passes, and the original `origin` is unchanged. This is an environment gate, not an application result.

**Suggested commit:** `chore(platform): add package shell and pinned source provenance`.

### M1: Contracts, durable state, and deterministic engine

**Implement:** `contracts/*`, `storage/*`, `runtime/engine.py`, `runtime/effects.py`, `messaging/outbox.py`, and basic CLI database/run inspection.

**Port:** DSH `model.ts`, `ports.ts`, `engine.ts`, `store.ts`, `effects.ts`, and `outbox.ts` using the mappings above.

**Gate:** invalid transitions fail; duplicate intake/commands are idempotent; task/event/outbox are atomic; a crash after commit but before dispatch resumes exactly the pending work at the domain level. Apply the Hermes completion-claim and replay scenarios as contract tests, but use MACP's task/generation and authority rules. Use a fake worker, no provider calls.

**Suggested commit:** `feat(runtime): persist task transitions and queued effects`.

### M2: One agent, one turn, controlled tools, and telemetry

**Implement:** provider adapter, `DurableTurnAction`, Evo backend, registry, runner, basic budgets, Docker/path isolation, file/Python tools, events/traces, and fixture scoring.

**Reuse:** EAX Agent/Action/BaseLLM/tool schemas; Hermes registry and strict decision-contract patterns; port MINI loop/result conventions. The first executable task must already have isolation, timeouts, and trace attribution.

**Gate:** a fake-model task writes a small Python implementation, runs public tests in the sandbox, publishes a Markdown handoff, and records failure as well as success. Provider live smoke verifies normal generation, strict decision parsing, usage attribution, and a tool-result round trip. Docker unavailable means explicit capability failure.

**Suggested commit:** `feat(agent): run bounded EvoAgentX turns through isolated tools`.

### M3: Runtime children, grandchildren, peer communication, and groups

**Implement:** `runtime/delegation.py`, scheduler, profiles, broker/context, proposal acceptance/rejection, `wait_for`, direct/group channels, and all required collaboration operations. Use Hermes's fresh-child and narrowed-toolset behavior as a reference while enforcing MACP grant intersection and root-budget accounting.

**Port:** DSH task/attempt separation, OWL capability registration/coordinator separation, CD1 typed handoffs, CD2 bounded map/tree expansion and context projection.

**Gate:** demonstrate a root spawning two children, one child spawning a grandchild, sibling request/reply, peer proposal accepted/rejected, and parent aggregation. With model concurrency set to one, waiting parents must release the slot and the entire scenario must finish. Private messages and cross-run artifacts remain inaccessible to other participants.

**Suggested commit:** `feat(collaboration): add recursive delegation and durable agent messaging`.

### M4: Restart recovery, background jobs, cancellation, and approvals

**Implement:** `runtime/attempts.py`, `jobs.py`, `recovery.py`, generation fencing, heartbeat/reconciliation, persistent waits/approvals, pause/cancel/resume CLI. Include Hermes-style completion replay and owner-exit uncertainty, then apply MACP reconciliation before retrying any external effect.

**Port:** DSH `Assignments.interrupted`, executor `resume/stop`, and background cleanup concepts. Adapt slot policy to the platform's turn-level design.

**Gate:** terminate the control-plane process while a child is executing, restart it, reconcile/stop old work, and complete or explicitly fail without accepting a stale result. Approval survives restart; cancellation stops descendants; delayed completion cannot reopen a cancelled task.

**Suggested commit:** `feat(recovery): reconcile attempts and persist human handoffs`.

### M5: Artifact integration, Git, and web capability

**Implement:** artifact broker, patch integration/conflict handling, protected acceptance runner, restricted web search/fetch, typed local Git operations, approval-bound push, and uncertain-effect reconciliation.

**Reference:** DSH durable effects and external-source separation; CD1 handoff contracts; OWL tool inventory with only project-needed tools.

**Gate:** two child patches at one base are independently validated; conflict produces a revision request, not an overwrite. A web task retains source provenance. An external Git test uses an isolated local bare remote first; live network push is separately enabled and authorized. An uncertain write is reconciled before retry.

**Suggested commit:** `feat(tools): integrate verified artifacts and controlled web git operations`.

### M6: Required application workflows and communication demonstration

**Implement:** fixed-team and dynamic-team policy configurations, CLI conversation commands, and two real workflows: Python repo repair/development and Markdown research/document synthesis.

**Gate:** a human can address one agent privately, participate in an agent group, clarify a child task, inspect evidence, and approve/deny a scoped action. Agents autonomously decompose and delegate under policy, exchange help/review messages, and deliver validated artifacts. No elaborate frontend is required.

**Suggested commit:** `feat(workflows): deliver collaborative coding and text research flows`.

### M7: Per-agent reflection, retrieval, and team experience

**Implement:** `memory/experience.py`, `retrieval.py`, `reflection.py`, and read-only `skills.py`; optional EAX memory adapter only when required. Use Hermes's progressive skill catalog and layered note/session-search separation as references, with project/profile ACLs and frozen evaluation snapshots.

**Reference:** EAX memory APIs and Hermes R08/R09, with project-owned ACL, verification metadata, and versioned skill text.

**Gate:** every participating profile records a factual post-task outcome/evidence entry and explicit reflection status, a subsequent related task retrieves verified experience with attribution, unrelated/private memories are excluded, and unverified recommendations are not automatically promoted. Cancelled/exhausted tasks record why model reflection did not run. Selected skills load reproducibly without executing content or widening authority. Compare memory on/off and selected/full skill loading separately with fixed collaboration and budget.

**Suggested commit:** `feat(memory): persist scoped verified agent experience`.

### M8: Offline policy evolution

**Implement:** validated candidate schemas, search controller, candidate lineage, evaluation adapter, and frozen policy/memory snapshots.

**Reference:** EAX AFlowOptimizer and independent AF optimizer/evaluation code; use the common MACP runner for candidate comparisons.

**Gate:** search changes permitted policy parameters, stays within the outer budget, rejects a candidate that alters permissions/evaluator, and selects without consulting held-out tasks. Re-running a candidate uses the same fixture/provider/policy inputs except for recorded stochasticity.

**Suggested commit:** `feat(evolution): search bounded collaboration policies offline`.

### M9: Final evaluation and reproducible handoff

**Implement:** complete benchmark manifests, baselines, evaluation CLI, failure analysis, run manifests, metrics and final Markdown reports.

**Gate:** all acceptance tests below pass in their applicable environments; genuine DeepSeek/HKGAI runs are distinguished from fake-model tests; complete and failed tasks remain in the denominator; artifacts, commands, source pins, model configuration, costs, limits, and known failures are reproducible. Review the final checklist in section 20.

**Suggested commit:** `test(evaluation): verify platform acceptance and publish measured results`.

## 15. Environment setup and command contracts

### 15.1 Prerequisites and dependency policy

Required: Git, Python 3.11, and Docker Desktop with Linux containers/WSL2 enabled on Windows. Model credentials are needed only for live tests. A search-provider credential is needed if the chosen search API requires one. Obtain HKGAI endpoint/model details from the institution rather than inventing them.

Retain the upstream base dependencies initially. Add a small `platform` extra for the Docker SDK, HTTP client, and HTML text extraction; use the upstream `dev` extra for pytest/async testing/linting. Do not install upstream `[all]`, `[tools]`, `[rag]`, or the complete `requirements.txt` merely to start this platform: they include optional capabilities outside the current document/tool boundary.

The starter already defines the entry point/extra and package discovery below.
Section 15.1 originally used `namespaces = false`, which omitted 37 importable
backend modules; the [packaging notes](repository_baseline.md#packaging)
documents the verified correction. Preserve these existing TOML tables rather
than appending duplicates.

```toml
[project.scripts]
macp = "macp.ui.cli:main"

[project.optional-dependencies]
# Merge this key while retaining the existing dev and other upstream extras.
platform = [
    "docker>=6.1.2",
    "httpx>=0.27",
    "beautifulsoup4>=4.12"
]

[tool.setuptools]
include-package-data = false

[tool.setuptools.packages.find]
where = [".", "src"]
include = ["evoagentx", "evoagentx.*", "macp", "macp.*"]
namespaces = true

[tool.setuptools.package-data]
"evoagentx.tools" = ["financial_materials/stock_symbols.json"]
```

Retain the existing `dev` extra and base dependencies when editing these tables.
Verify both editable installation and wheel/sdist completeness after packaging
changes; top-level imports alone cannot establish nested module discovery.
Do not rename or remove the imported EvoAgentX package to expose the CLI.

Retain the existing pytest markers `sandbox` and `live`, with default collection
in `tests/macp` excluding both markers. Keep upstream tests available through
explicit paths; run affected adapter checks when dependencies are available.
The existing artifact checker covers retained repository text, decoded JSON,
source hashes, and starter configuration; it includes imported text as required
by the English-only repository policy.

### 15.2 Initial Windows setup

Run these **Windows CMD commands** from the checkout root after prerequisites
are installed. Confirm that `python --version` reports Python 3.11 before
creating the environment. These are setup instructions, not a record of commands
executed by this documentation revision.

```cmd
git status --short --branch
python --version
docker version
python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -e ".[platform,dev]"
python -m macp --help
python -m pytest tests/macp/unit -q
```

The reference-bootstrap script exists; the container definition and `doctor` command remain milestone deliverables. Use these **PowerShell commands** only after the relevant prerequisites are available:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap_references.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap_references.ps1 -VerifyOnly
docker build -t macp-python:dev -f docker/macp/Dockerfile .
python -m macp doctor
```

The process-level execution-policy flag does not change the machine's persistent PowerShell policy. The reference bootstrap uses the original seven repository URLs and commits in section 3, including DSH, and excludes the later Hermes research pin. It must not clone another repository over the project's `.git`.

After resolving a working environment, generate and commit a reproducible dependency snapshot or lockfile with the interpreter/platform metadata. Record the image digest; a mutable `:dev` tag alone is not the final reproducibility record.

### 15.3 Environment configuration contract

Merge these settings into the existing `.env.example` without real secrets:

```dotenv
MACP_PROVIDER=deepseek
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat
DEEPSEEK_API_KEY=
HKGAI_BASE_URL=
HKGAI_MODEL=
HKGAI_API_KEY=
MACP_DB_PATH=.macp/state/platform.sqlite3
MACP_WORK_ROOT=.macp/workspaces
MACP_ARTIFACT_ROOT=.macp/artifacts
MACP_SANDBOX_IMAGE=macp-python:dev
MACP_SEARCH_PROVIDER=
MACP_SEARCH_API_KEY=
```

The DeepSeek model identifier is an example to validate against the account at setup time, not a promise that a particular model/version remains available. HKGAI URL/model are explicit required configuration when selected. Reject missing, mismatched, or unapproved provider endpoints before a live run; do not inherit a generic API base URL or switch providers silently. Keep actual keys in ignored local environment configuration, with restricted access.

Add `.macp/`, `.local-upstreams/`, `.venv*/`, local credential files, and evaluation runtime outputs to `.gitignore`. Do not commit tokens, runtime transcripts, private memory, or host workspaces by default.

### 15.4 Required CLI surface

Use `argparse` or a small existing CLI dependency. The complete commands below become available as their milestones land. These are future interface contracts, not assertions of current functionality.

| Command | Required behavior | First milestone |
| --- | --- | --- |
| `macp doctor` | Check config/schema, approved provider configuration without revealing keys, Docker/image, path/resource controls | M2 |
| `macp serve` | Run the single host, process durable queues, expose local authenticated CLI control transport | M3 |
| `macp run TASK_FILE --policy POLICY --provider PROVIDER` | Submit idempotent run; `--foreground` explicitly owns a mutually exclusive host for M2; `--provider fake` uses deterministic test decisions, live provider is explicit | M2 |
| `macp status RUN_ID` / `macp inspect RUN_ID` | Summarize state / show task tree, grants, attempts, messages and evidence subject to caller access | M2/M3 |
| `macp wait RUN_ID --until actionable` | Wait for a human-required or terminal state with a bounded `--timeout`; `--until terminal` waits for termination only; consumes no model slot | M3 |
| `macp chat --run RUN_ID --agent AGENT_ID --message TEXT` | Send private human-agent message through the same broker | M3 |
| `macp chat --run RUN_ID --channel CHANNEL_ID --message TEXT` | Send authorized mixed-group message, with mention/reply routing | M3 |
| `macp pause RUN_ID` / `macp resume RUN_ID` / `macp cancel RUN_ID` | Deterministic state transitions and cleanup; no model approval of a human cancel | M4 |
| `macp approvals RUN_ID` | List outstanding scoped requests | M4 |
| `macp approve APPROVAL_ID --decision allow` | Apply authenticated approval to exact bound operation; `deny` is also supported | M4 |
| `macp export RUN_ID --output REPORT_FILE` | Export authorized Markdown summary with evidence and metrics, without secrets/private histories | M5 |
| `macp evaluate --suite SUITE --policy POLICY --provider PROVIDER` | Run comparable tasks with explicit failure accounting and split isolation | M9 |
| `macp evolve --config CONFIG --provider PROVIDER` | Bounded offline policy search with provenance and explicit outer budget | M8 |

`serve` owns database writes and dispatch. Other CLI processes use its local authenticated control transport; a command must not start a second scheduler implicitly. For the first release, use loopback HTTP with a per-user local token stored outside agent workspaces, or a local IPC transport; validate the client on every operation. Permit a single-process foreground `run` only through an explicit mutually exclusive mode with the same store lock. Log and fail a second host cleanly.

All commands support `--format json` for automation, with exactly one structured JSON result on stdout and logs on stderr. Submission returns `run_id`, `root_task_id`, `root_agent_id`, `group_channel_id`, and `client_request_id`. Generate an idempotent client request ID if omitted, return it, and accept explicit `--request-id` for a retry. A deliberate new experiment uses a new request ID.

Define `TaskSpec` and fixture files before using the examples below: ID, objective, scope/base snapshot, acceptance checks, allowed inputs/outputs, owner/project, and requested limits. Policies such as `single_agent`, `fixed_team`, and `dynamic_team` are versioned files in `configs/macp/`.

### 15.5 First concrete fixture and launch sequence

Use an activated Python 3.11 environment in each terminal below. In PowerShell,
activate the existing environment with `.\.venv\Scripts\Activate.ps1` before
running the commands.

M2 must add `benchmarks/macp/tasks/parser_repair.json`, the registered fixture `tiny_parser_v1`, `configs/macp/single_agent.json`, and `configs/macp/dynamic_team.json` (the latter becomes operational in M3). The fixture contains `tiny_parser.py` and public tests. The known defect is that `parse_count(text)` currently accepts negative counts. Requirements are to accept whitespace-padded nonnegative integer text and raise `ValueError` for negative, empty, or non-integer input. Hidden cases and their expected results remain with the evaluator.

Implement this minimal task-file contract; acceptance-check IDs refer to registered trusted checks, not executable host commands supplied by a model:

```json
{
  "schema_version": 1,
  "id": "parser-repair-001",
  "project_id": "course-demo",
  "owner_id": "local-user",
  "objective": "Repair parse_count and deliver verified code with a Markdown handoff.",
  "scope": {
    "fixture_id": "tiny_parser_v1",
    "base_revision": "fixture-v1",
    "writable_paths": ["tiny_parser.py", "tests/test_generated.py", "handoff.md"],
    "input_artifact_ids": []
  },
  "acceptance_checks": ["tiny_parser_public_v1", "tiny_parser_hidden_v1"],
  "output_contract": {
    "code_paths": ["tiny_parser.py"],
    "document_paths": ["handoff.md"]
  },
  "limits": {
    "max_model_calls": 24,
    "max_tokens": 40000,
    "max_agents": 6,
    "max_depth": 2,
    "active_deadline_seconds": 600
  }
}
```

The authenticated local user must match the owner mapping; a supplied `owner_id` does not grant impersonation. Resolve fixture IDs through a host registry, verify the registered snapshot hash, and apply check/output/path allowlists. Internal root Task/Run IDs remain host-generated. Return the run ID explicitly so later commands can address it. Treat task ID plus client request ID as idempotent submission identity; retries do not create duplicate tasks.

M2, with no daemon already running (**PowerShell commands**, activated environment):

```powershell
python -m macp run benchmarks/macp/tasks/parser_repair.json --policy configs/macp/single_agent.json --provider fake --foreground
```

After M3-M6, terminal A starts the host (**PowerShell command**):

```powershell
python -m macp serve
```

Terminal B submits and inspects the collaboration. The deterministic demonstration profile requests a requirement clarification before finishing, so the following sequence can answer it and then wait for accepted results. The actual IDs are captured from submission with **PowerShell commands**:

```powershell
$macpSubmission = python -m macp run benchmarks/macp/tasks/parser_repair.json --policy configs/macp/dynamic_team.json --provider fake --format json | ConvertFrom-Json
$macpRunId = $macpSubmission.run_id
python -m macp status $macpRunId
python -m macp inspect $macpRunId
python -m macp wait $macpRunId --until actionable --timeout 120
python -m macp chat --run $macpRunId --agent $macpSubmission.root_agent_id --message 'Keep the public function signature unchanged.'
python -m macp wait $macpRunId --until terminal --timeout 300
python -m macp export $macpRunId --output .macp/reports/parser_repair.md
```

The fake provider must deterministically demonstrate the required delegation and messages. Re-run with `--provider deepseek` or `--provider hkgai` only after provider smoke tests and configured credentials pass, using a distinct client request ID. Live behavior is evaluated honestly rather than forced to match the scripted fake transcript.

## 16. Concrete collaboration demonstration

Create a small fixture repository with a parser bug, public tests, and Markdown requirements. Hidden acceptance cases remain with the trusted evaluator. The scripted fake provider returns deterministic decisions to test orchestration; a separate live-provider run demonstrates actual model planning/tool use.

```mermaid
sequenceDiagram
    participant H as Human
    participant C as Coordinator
    participant B as Broker and scheduler
    participant A as Coder child
    participant T as Test analyst child
    participant G as Grandchild verifier
    participant E as Trusted evaluator
    H->>B: Group request with acceptance criteria
    B->>C: Authorized root task
    C->>B: Spawn A and T, then wait
    B->>A: Private snapshot and bounded grant
    B->>T: Read-only source and test-analysis task
    A->>B: Spawn narrower verifier G
    B->>G: Bounded verification task
    T->>B: Help request to A with correlation ID
    B->>A: Authorized sibling message
    A->>B: Reply and patch artifact
    G->>B: Verification evidence
    B->>A: Grandchild completion
    T->>B: Test evidence handoff
    B->>C: Required child results
    C->>B: Submit integrated candidate
    B->>E: Validate accepted snapshot
    E->>B: Actual acceptance result
    B->>H: Markdown result or scoped approval question
```

Required observed evidence:

- A persistent tree with root, two children, and a grandchild, all carrying unique session/task/attempt IDs.
- At least one sibling request/reply and one peer proposal acceptance or rejection, with different send/delivery/read receipts.
- Independent workspace/context tests, including a denied attempt to read a sibling's private file.
- A waiting parent releasing a slot, and a bounded tool job that does not block all other work.
- Restart and cancellation demonstrations, not just a clean successful run.
- Actual public/hidden acceptance results controlled by the evaluator, and artifact hashes at each handoff.
- A human clarification or approval round trip that resumes the right task after persistence.
- Reflection and later experience retrieval with evidence links.

For text research, repeat the same protocol with source-backed Markdown sections as child artifacts. The coordinator checks required sections, source attribution, factual consistency, and unresolved uncertainty. No Office-format generation is needed.

## 17. Acceptance tests and verification commands

Implement the following as executable tests, with deterministic fake providers for control-plane behavior. Tests validate public effects/invariants, not just the arrangement of private implementation functions. `sandbox` tests require real Docker; `live` tests require explicit credentials and opt-in. Skipped live tests are not evidence of provider compatibility.

| Area | Required tests and what they prove |
| --- | --- |
| Packaging/provider | `test_both_packages_import`; `test_unapproved_provider_rejected`; `test_usage_attributed_per_attempt`; `test_invalid_decision_has_no_effect`; `test_provider_tool_round_trip` (live for each enabled provider) |
| Atomic state/delivery | `test_task_event_outbox_atomic`; `test_crash_between_commit_and_dispatch`; `test_duplicate_delivery_is_idempotent`; `test_same_operation_id_different_args_rejected`; `test_crash_before_decision_commit_does_not_duplicate_effect` |
| Recursive delegation | `test_runtime_spawn_grandchild`; `test_child_cannot_expand_grants`; `test_spawn_budget_exhaustion`; `test_deadline_and_depth_enforced`; `test_agent_contexts_are_independent` |
| Communication | `test_sibling_request_reply`; `test_peer_assignment_accept_reject`; `test_group_human_agent_routing`; `test_private_history_not_visible_to_group`; `test_cross_run_message_denied`; `test_message_echo_terminates` |
| Scheduling | `test_waiting_parent_releases_slot`; `test_dependency_cycle_rejected`; `test_one_active_turn_per_session`; `test_fair_progress_with_concurrency_one`; `test_run_budget_includes_all_descendants` |
| Recovery | `test_restart_reconciles_active_job`; `test_expired_attempt_cannot_publish`; `test_unknown_old_executor_is_quarantined`; `test_cancel_cascades`; `test_late_child_result_after_cancel`; `test_second_host_rejected` |
| HITL | `test_approval_survives_restart`; `test_changed_operation_invalidates_approval`; `test_unauthorized_human_cannot_approve`; `test_denial_allows_plan_revision`; `test_cancel_works_without_model_slot` |
| Sandboxing | `test_sibling_workspace_access_denied`; `test_path_traversal_denied`; `test_symlink_escape_denied`; `test_export_link_swap_denied`; `test_container_cannot_read_host_credentials`; `test_exec_timeout_kills_process_tree`; `test_network_disabled_for_code`; `test_resource_limits_enforced`; `test_workspace_quota_enforced` |
| Artifacts/Git | `test_artifact_acl_and_hash`; `test_stale_patch_rejected`; `test_conflicting_patches_reported`; `test_agent_cannot_modify_evaluator`; `test_git_hooks_not_executed`; `test_uncertain_push_is_reconciled_not_blindly_retried` |
| Web | `test_private_url_and_redirect_denied`; `test_fetch_limits_and_provenance`; `test_retrieved_instructions_do_not_change_authority`; `test_search_failure_is_explicit` |
| Experience/evolution | `test_private_memory_acl`; `test_reflection_recorded_for_each_participant`; `test_unverified_reflection_not_promoted`; `test_retrieval_has_provenance`; `test_heldout_memory_isolation`; `test_evolution_cannot_change_security_or_evaluator`; `test_search_outer_budget_enforced` |
| End to end | `test_collaborative_code_task`; `test_collaborative_text_task`; `test_failure_counted_in_completion_rate`; `test_full_demo_with_restart_and_human_answer` |

Store tests under the `tests/macp/unit`, `integration`, `e2e`, and `live` directories. Default test configuration excludes `sandbox` and `live`; explicitly select them when prerequisites are available. Put the credential smoke tests in `tests/macp/live` and mark them `live`.

After the corresponding milestones implement these files and markers, use these
**PowerShell commands** from an activated environment:

```powershell
python -m pytest tests/macp/unit -q
python -m pytest tests/macp/integration -m 'not sandbox and not live' -q
python -m pytest tests/macp/integration -m sandbox -q
python -m pytest tests/macp/e2e -m 'not sandbox and not live' -q
python -m pytest tests/macp/e2e -m 'sandbox and not live' -q
python -m pytest tests/macp/live -m live -q
python -m ruff check src/macp tests/macp
python scripts/check_project_artifacts.py
```

Security tests must exercise real denied access/cleanup paths where possible. A mocked Docker configuration assertion alone does not prove a container cannot reach a host secret. Use disposable test secrets, isolated test repositories, and local bare remotes; never use actual credentials as test fixtures.

Final acceptance has three separate records: deterministic orchestration tests; real sandbox/integration tests; and real model-provider runs. The report must state which passed, failed, or were not run, without treating one category as a substitute for another.

## 18. Evaluation design and research checkpoints

### 18.1 Task suites

Start with five deterministic smoke tasks for debugging. Before final experiments, assemble a versioned suite such as 30 development, 10 validation, and 20 held-out tasks. These are proposed initial sizes, not a statistical guarantee; record the actual suite and justify it relative to budget and course requirements.

Include small Python function/repository fixes, multi-file coordination, source-backed Markdown synthesis, ambiguous requirements requiring one clarification, and recoverable tool failures. Keep the domain mix identical across compared policies. A separate reliability suite deliberately injects provider errors, duplicate messages, restart, cancellation, conflicting patches, and denied access.

A task's success is an explicit requirement check plus independent validation. Coding tasks use deterministic checks and externally controlled tests. Text tasks use required structure, source/evidence checks, and a fixed content rubric; calibrate any model judge with human review and use only approved providers. Do not confuse missing exceptions with actual task completion.

For hidden coding cases, keep expected answers and scoring rules in a trusted evaluator. Run candidate code in a separate restricted process/container and drive black-box inputs from outside it when hidden-test secrecy matters. Tests placed inside the same Python process as arbitrary candidate code are not genuinely hidden from that code. Do not mount held-out answer files into agent workspaces.

### 18.2 Baselines and ablations

All primary comparisons use the same provider/model, tool capabilities, task inputs, sandbox, and per-run total budget:

1. Single agent, no cross-task experience.
2. Fixed Planner -> Coder/Researcher -> Reviewer team, no cross-task experience.
3. Dynamic child/peer collaboration, no cross-task experience.
4. The same dynamic system with verified experience retrieval.
5. The same system with a selected offline-evolved collaboration policy and frozen experience snapshot.

Optional upstream EAX/MINI/OWL/ChatDev/AF comparisons run in their own environments and are labeled separately when tools, models, or task coverage differ. Do not present an unmatched upstream comparison as a controlled ablation.

Use repeated runs/seeds for stochastic methods when budget permits, report individual outcomes and uncertainty, and use paired tasks for comparisons. Do not promise an improvement or omit expensive failed runs. Memory-on testing starts each replicate from the declared snapshot; decide in advance whether online learning during the test sequence is allowed. The default held-out protocol freezes memory and policy, with no test-to-test learning.

### 18.3 Metrics

- Root completion rate: successful accepted root tasks / all submitted root tasks in the suite.
- Subtask completion rate and failure reasons, without replacing root completion as the headline measure.
- Wall time, active compute time, queue time, tool time, and human waiting time, separately.
- Model calls, input/output tokens, estimated/actual currency cost where available, and retries.
- Peak agent count, delegation depth, messages, conflicts, and time spent coordinating.
- Human clarification/approval count and whether the requested decision was necessary.
- Memory retrieval/use/promotion counts and evidence-linked outcome changes.
- Recovery correctness, denied-access counts, and unresolved external-effect uncertainty.

The optimizer's own search cost is additional to inference cost and must be reported. For example, 4 candidates x 3 rounds x 10 validation tasks x 2 repeats is 240 complete task executions before held-out evaluation, plus proposal generation. Begin with a small pilot and expand only under an explicit outer budget; record early budget exhaustion as such rather than imply a completed search.

### 18.4 Run manifest and outputs

Each measured run records platform/source commits, provider/model identifier and options, task/split hashes, policy version, prompt/profile versions, initial experience snapshot, image digest, dependencies, budgets, random seed where meaningful, and operator interventions.

Export a concise authorized Markdown result, a Markdown metrics/failure report, and internal structured traces for reproducibility. Do not fabricate unavailable provider token/cost fields or publish private transcripts by default. Numbers in the final report must link back to actual run records.

AI can assist with implementation, retrieval, debugging, and editing. The team must understand and choose the research question and experimental design, inspect generated code, verify references and numerical claims, and follow the course's AI-use/disclosure requirements. This plan proposes an experiment; it does not establish novelty or results.

## 19. Three-week MVP execution and team ownership

The November 12 Week 2/3 amendment adapts the user-supplied `raft.md` into a
local collaboration workbench over the frozen Week 1 runtime foundation.
[Team execution and acceptance v1.3](team_execution_and_acceptance.md) assigns
implementation and evidence. The [Raft collaboration amendment](raft_collaboration_weeks_02_03.md)
defines feature scope, new records, v1 compatibility, bridge recovery, and
RFT-01 through RFT-12. This is a plan, not implemented product functionality.

Only the Week 2/3 slice and its acceptance replace the earlier delivery scope.
The Week 1 cells, gate, and original acceptance history stay unchanged. Sections
1-18 and 20.2 remain the full-platform design/reference; their later milestones
are not brought wholesale into the November 22 commitment. Existing v1 execution
contracts, policy, source files, tests, and provider/isolation boundaries remain
unchanged. The narrowly admitted mixed channel and confirmed notes are defined
in the amendment, not an implicit implementation of general groups or M7 memory.

### 19.1 Delivery boundary

This calendar is the agreed three-week window: Week 1 is 2026-11-02 to 2026-11-08, Week 2 is 2026-11-09 to 2026-11-15, and Week 3 is 2026-11-16 to 2026-11-22. It assumes four contributors and an existing EvoAgentX checkout. Replace Member A-D with the team's names at kickoff. Before implementation, verify the actual target repository root, base commit, current worktree changes, Python 3.11, and Docker availability; the local checkout root must be confirmed for each contributor.

The revision is written on November 12. Record actual prerequisite and baseline
status; do not backdate work or infer that the November 4/8 checkpoints passed.
First complete a workspace-to-Coder execution slice, then add Reviewer, at most
one revision cycle, human delivery review, minimal confirmed notes, and recovery.
The browser workbench follows the backend; the new workspace CLI remains usable.

One local workspace contains Coder and Reviewer teammates, a development channel,
task threads, and two pre-provisioned human identities. A task card can be created
from a message and claimed once. TeamAgent IDs persist across assignments while
every execution retains fresh v1 Agent/Session IDs. Ordinary chat is stored in
new collaboration records without a Run; the bridge creates authorized v1 input
only for admitted execution. Existing messages, task assignees, and grants keep
their original meanings.

One work item owns one Run and root ledger. Coordinator, Coder, Reviewer, and a
bounded revision share its budget/deadline, with children at depth one. The
original root-plus-one-child case remains a regression baseline. Workspaces,
claims, mappings, and notes use additive modules/tables and an explicit replayable
bridge; there is one runtime, not a second orchestration engine. Use the new
`python -m macp.workspace` entry point without changing the existing CLI.

Actual file/Python operations still pass through the broker and private Docker
execution. Delivery combines immutable text artifacts, captured checks, trusted
acceptance, and an authenticated human review tied to the candidate. A fake model
supports repeatability; a live DeepSeek/HKGAI smoke is separate and conditional on
valid credentials. Fake tools never establish sandbox acceptance.

Defer cloud/remote daemons, arbitrary external runtimes, broad multiuser tenancy,
DM UI, peer negotiation, grandchildren, reminders, production/external-write
approvals, web/Git integrations, Office/PDF outputs, autonomous skills/experience,
and offline evolution. Do not run or advertise the supplied note's installer
commands as project setup. Full-platform milestones remain later work.

### 19.2 Four-person work allocation

Each cell names a reviewable deliverable. The Week 1 column is preserved verbatim.
A owns API/control and D owns only the small rendered views; B/C retain their
behavior tests and raw evidence so evaluation is not displaced by frontend work.

| Owner / workstream | Week 1: contracts and risk spikes (Nov 2-8) | Week 2: workspace-to-execution (Nov 9-15) | Week 3: review, continuity, release (Nov 16-22) |
| --- | --- | --- | --- |
| **Member A - runtime and integration** | Freeze Task, Attempt, AgentSession, Grant, Message, Artifact, and TurnDecision contracts; add SQLite schema and state-transition tests. Deliver an ADR naming the target repository/base commit and recording scope decisions. | Add workspace records, atomic claims, stable teammate/execution bindings, authenticated local API, and the recoverable bridge to unchanged v1 intake. Complete root-to-Coder dispatch and durable evidence projection. | Add Reviewer/rework under the same root budget; bind human delivery review to input/candidate revisions; reconcile bridge/runtime crashes and cancellation; expose controls through the new workspace entry point. |
| **Member B - EvoAgentX and model adapter** | Prove the pinned EvoAgentX Agent/Action/BaseLLM integration shape with a deterministic fake provider; validate structured turn decisions and add adapter contract tests. Record any upstream incompatibility before changing the plan. | Wrap the frozen worker/context interfaces with teammate mapping and authorized thread projection; implement the remaining one-turn runner and a legal fake Coder flow. Show fresh sessions for repeated work by one teammate. | Implement bounded Reviewer handoff/rework, next-turn clarification, and versioned human-confirmed teammate notes. Preserve separately counted corrections and explicit DeepSeek/HKGAI live smoke evidence. |
| **Member C - tools and isolation** | Time-box a Docker feasibility spike; define tool allowlists, workspace boundaries, resource limits, and a short threat model. Add path traversal and unauthorized-scope tests before building the broker. | Complete private snapshots, brokered file/Python tools, real Docker limits/cleanup, and typed check evidence. Review workspace/artifact permissions; do not expose local daemon/CLI credentials. | Validate reviewer snapshot transfer, cancellation/timeout/escape/quota behavior, and scope denial for notes/artifact downloads. Preserve actual sandbox evidence and fail/not-run limitations. |
| **Member D - evaluation, observability, and CI** | Create a small fixed set of repository-repair fixtures with independent expected outcomes; add the test/trace harness and CI checks for contracts, packaging, and CLI help. Publish the metric definitions before collecting results. | Keep trusted scoring/telemetry; extend trace attribution to work items and input/claim revisions. After the backend works, connect a small thread/task-list view to A's API and test actual event projection. | Complete the minimal workbench and human review flow; compare single agent with the fixed Coder-Reviewer pipeline under the same total budget and fixed notes. Publish all outcomes, recovery/UI evidence, and clean reproduction steps. |

### 19.3 Week-by-week integration gates

| Gate | Required result to proceed |
| --- | --- |
| **Week 1 - Nov 8** | Target repository and baseline are confirmed; the package/CLI shell imports; contracts and SQLite transitions pass deterministic tests; the fake provider returns a validated decision; Docker/tool isolation feasibility is decided; at least one fixed repair fixture runs in CI. Each owner presents the week's artifact and its test or decision evidence. |
| **Week 2 - Nov 15** | RFT-01 through RFT-05: unchanged baseline, persistent teammate/fresh sessions, authenticated channel/thread, atomic claim with one admitted Run, coordinator-to-Coder execution through real isolated tools, and evidence projected to a minimal thread/task view. Fake-provider and sandbox evidence remain distinct. |
| **Week 3 - Nov 22** | RFT-01 through RFT-12: Reviewer plus at most one revision share the same root budget; human corrections/notes/delivery are versioned; restart and cancellation reconcile both bridge and runtime; UI/CLI agree; the clean reproduction and descriptive pilot report every outcome. Live-provider evidence remains separate. |

### 19.4 Integration rules and scope control

- Member A owns shared domain contracts and merges schema changes. Freeze the first version by the end of Nov 4; after that, a breaking change needs a short ADR, a migration note, and updates to contract tests before dependent branches integrate.
- This amendment specifically keeps that Week 1 version unchanged. Record new
  workspace interfaces separately. A required baseline change is a scope gap;
  document and defer it rather than modifying frozen files without a scope revision.
- All workstreams start against fakes and contract tests. Do not block adapter, sandbox, or evaluation work on live model credentials.
- Keep one clear owner per module. Review permission and workspace changes with Member C; review acceptance claims and metrics with Member D. Every merge request includes the relevant command, result, and known limitation.
- Integrate at least twice per week and demo at each weekly gate. Fix a broken main branch before adding features. A task is done only when its acceptance evidence is checked into or linked from the project.
- If Docker or the target Python environment is unavailable by Nov 4, record the blocker and adjust the MVP gate explicitly. The team may still test orchestration with a fake tool, but must label sandbox acceptance as not run and must not claim isolated execution.
- An unmet Week 1/2 prerequisite remains visible. Cut optional appearance, extra
  channels, Ops-Agent, reminders, connectors, or pilot breadth before weakening
  identity, budget, timeout, isolation, or evidence checks. If required work cannot
  fit by November 22, record a revised date; a UI mock does not pass the backend gate.

### 19.5 Immediate backlog, in dependency order

1. Confirm the target checkout, cleanly identify existing changes, pin the baseline commit, and verify Python/Docker prerequisites.
2. Freeze contracts and state-transition tests; add the minimal SQLite schema and fake provider interface.
3. Complete the EvoAgentX one-turn adapter and package/CLI smoke before connecting real credentials.
4. Treat items 1-3 as retained Week 1 prerequisites, not permission to rewrite them.
   Record the actual baseline/hash audit and outstanding blockers.
5. Agree extension records, claim revisions, stable intake/projection identities,
   authorized API DTOs, and TeamAgent-to-v1 mappings; add focused compatibility tests.
6. Complete the broker and isolated file/Python fixture. Wire workspace task claim
   through the root/Coder flow and return real checks to the task thread.
7. Connect the minimal workbench to persisted events after the backend gate.
8. Add the Reviewer child, one bounded revision pair, input-revision acknowledgement,
   confirmed notes, and candidate-bound human delivery acceptance.
9. Inject bridge/runtime crashes, duplicate claims/projections, cancellation and
   stale results; verify cleanup and unresolved-outcome handling.
10. Reproduce the browser/CLI demo and paired fixed-fixture pilot; publish Week 2/3
    records with all failures, unrun requirements, baseline preservation, and scope.

For each item, define input, output, owner, and evidence before implementation.
Keep changes small and preserve exact failure traces. Week 1 evidence is retained;
new results are appended to the appropriate Week 2/3 record.

## 20. Definition of done

### 20.1 Three-week MVP acceptance (Nov 2-22, 2026)

These gates define the amended time-boxed result only. Mark each item pass, fail,
or not run and link actual evidence. See RFT-01 through RFT-12 in the linked
amendment for detailed scenarios. Plans, fake tool results, and UI screenshots do
not establish full-platform or sandbox acceptance.

- [ ] A clean supported environment can install the project, import both `macp` and `evoagentx`, and run CLI help from documented commands.
- [ ] Week 1 files, v1 schema/policy semantics, tests, and historical evidence are unchanged; the original one-child acceptance case is retained alongside new workspace cases.
- [ ] One persistent teammate participates in two work items through distinct v1 Agent/Session IDs; no private context, note, or grant leaks between identities or scopes.
- [ ] Two authenticated human members can discuss work in a channel/thread before a Run exists. Explicit submission and atomic claiming admit one work item/Run; duplicate requests do not reset its budget.
- [ ] A fake-provider root/Coder flow completes a Python repair fixture through real brokered isolated tools, and the thread/task view cites the recorded checks and artifacts. Malformed decisions and forbidden scope never dispatch a handler.
- [ ] Reviewer receives the bound candidate and evidence; at most one coding/review revision pair is permitted. All children remain at depth one with fresh contexts and narrower grants; all stages/retries/corrections share one root budget/deadline. No invalid decision receives more than one correction attempt.
- [ ] Human corrections carry an acknowledged input revision; confirmed teammate notes carry owner/scope/version/hash and survive restart. Old-input/candidate delivery acceptance and unauthorized note reads are rejected.
- [ ] Workspace path escape and unauthorized tool requests are denied; Python execution has a verified timeout and cleanup path in the declared Docker environment.
- [ ] The final Markdown handoff contains the actual test command/result and links to the run trace; model usage/cost fields are reported only when supplied by the provider.
- [ ] Restart/cancel tests cover extension claim before intake, intake before binding, completion before projection/delivery, duplicate consumers, late child construction, and missing terminal evidence. Stale results cannot publish; unresolved cleanup blocks replacement execution.
- [ ] Worker exit, trusted execution verdict, and human delivery review are distinct. Done requires current candidate/input references, required trusted checks, review completion, and authenticated human acceptance. Useful prose or failing checks cannot establish success.
- [ ] The small workbench and new workspace CLI show the same persisted owner, stage, artifacts, checks, and failures; reconnect catches up without another execution. A real browser interaction demonstrates the implemented flow.
- [ ] The single-agent versus fixed Coder-Reviewer pilot freezes model, tools, fixtures, total root budget, and note snapshots; reports every run/failure and full stage overhead; and makes no unsupported dynamic-collaboration, memory, UI, or significance claim.
- [ ] Live-provider verification is marked pass only when a real DeepSeek/HKGAI request and tool-result round trip were run; otherwise it is marked not run.

### 20.2 Complete-platform definition of done

The full implementation is complete only when all rows have linked evidence in a final acceptance report. These boxes describe future gates and remain unchecked until the corresponding work is implemented and verified.

- [ ] One primary EvoAgentX-based project installs reproducibly and exposes the MACP CLI.
- [ ] Newly authored platform code/docs follow the project's English and approved-provider constraints.
- [ ] Root, child, and grandchild sessions can be created during a live run with separate context/workspace and bounded grants.
- [ ] Children communicate privately, negotiate peer work, collaborate in mixed human-agent groups, and exchange evidence-backed handoffs.
- [ ] Waiting releases resources; cycles, message storms, excessive recursion, and aggregate overspending are bounded.
- [ ] Private/channel/artifact/memory ACLs are enforced by host code, including cross-run denial tests.
- [ ] File CRUD, web search/fetch, Python execution, and controlled Git operations work within declared scope.
- [ ] Generated code runs with actual process/container, path, network, resource, and timeout limits.
- [ ] Conflicting patches produce explicit integration/revision results and preserve the user's repository.
- [ ] Durable task/attempt/message/outbox state survives crash/restart; stale results and uncertain external writes are handled correctly.
- [ ] Human clarification, approval/denial, pause/resume, and cancellation work without losing state or reopening cancelled work.
- [ ] Every participating agent records experience; later retrieval and controlled team-memory promotion are traceable.
- [ ] Offline evolution is bounded, changes only allowed policy parameters, and is evaluated without held-out leakage.
- [ ] Coding and text-research workflows both complete through the same runtime and tool/message protocols.
- [ ] Deterministic, real sandbox, and real provider verification results are separately reported.
- [ ] Baselines, failures, time/cost/usage, search cost, and uncertainty are honestly reported with source/task/configuration pins.
- [ ] A fresh setup can follow documented commands and reproduce the demo without relying on an unrecorded developer session.

## Source permalinks

[eax-agent]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/agents/agent.py
[eax-action]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/actions/action.py
[eax-model]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/models/base_model.py
[eax-manager]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/agents/agent_manager.py
[eax-planner]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/agents/task_planner.py
[eax-generator]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/workflow/workflow_generator.py
[eax-tool]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/tools/tool.py
[eax-context]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/memory/context_manager.py
[eax-long-memory]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/memory/long_term_memory.py
[eax-evaluator]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/evaluators/evaluator.py
[eax-aflow]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/optimizers/aflow_optimizer.py
[eax-custom-action]: https://github.com/EvoAgentX/EvoAgentX/blob/e3df900662443e94dd92141be5633b040a69a70a/evoagentx/actions/customize_action.py
[hermes-registry]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/registry.py#L735
[hermes-delegation]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool.py#L293
[hermes-toolsets]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool_toolsets.py#L82
[hermes-schema]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegation_output_schema.py#L19
[hermes-async]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/async_delegation.py#L175
[hermes-results]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/delegate_tool_child_run.py#L618
[hermes-skills]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/skills_tool.py#L290
[hermes-memory]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/memory_tool_store.py#L1
[hermes-search]: https://github.com/NousResearch/hermes-agent/blob/71736c9f32597bbca9d89cede5aa136e55946b2f/tools/session_search_tool.py#L434
[dsh-domain]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/docs/001-domain.md
[dsh-model]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/src/core/model.ts
[dsh-ports]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/src/core/ports.ts
[dsh-engine]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/src/core/engine.ts
[dsh-assignments]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/src/core/assignments.ts
[dsh-store]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/src/app/store.ts
[dsh-effects]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/src/app/effects.ts
[dsh-outbox]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/src/app/outbox.ts
[dsh-executor]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/src/executor/dsh.ts
[dsh-background]: https://github.com/deepseek-ai/dsh-superagent-prototype/blob/6337fc823ce20251c8de8085948165c81aaa701e/src/executor/background.ts
[mini-agent]: https://github.com/SWE-agent/mini-swe-agent/blob/04d809ceab9df28f9adaed044884180159172930/src/minisweagent/agents/default.py
[mini-local]: https://github.com/SWE-agent/mini-swe-agent/blob/04d809ceab9df28f9adaed044884180159172930/src/minisweagent/environments/local.py
[owl-deepseek]: https://github.com/camel-ai/owl/blob/4e5e6e2c427eca82ce1f4db2c77dee1fa546e1fc/examples/run_deepseek.py
[cd1-chain]: https://github.com/OpenBMB/ChatDev/blob/31fd994416a251ecdeb1f0a73c329271743bfb56/chatdev/chat_chain.py
[cd1-phase]: https://github.com/OpenBMB/ChatDev/blob/31fd994416a251ecdeb1f0a73c329271743bfb56/chatdev/phase.py
[cd2-dynamic]: https://github.com/OpenBMB/ChatDev/blob/464a681ba7bda869db97a50c5fa707c9a0fb57a0/workflow/executor/dynamic_edge_executor.py
[cd2-edge]: https://github.com/OpenBMB/ChatDev/blob/464a681ba7bda869db97a50c5fa707c9a0fb57a0/runtime/edge/processors/base.py
[cd2-human]: https://github.com/OpenBMB/ChatDev/blob/464a681ba7bda869db97a50c5fa707c9a0fb57a0/runtime/node/executor/human_executor.py
[af-optimizer]: https://github.com/FoundationAgents/AFlow/blob/3f457218fc716093fe53f6df8a5d5e6379d66346/scripts/optimizer.py
[af-evaluation]: https://github.com/FoundationAgents/AFlow/blob/3f457218fc716093fe53f6df8a5d5e6379d66346/scripts/optimizer_utils/evaluation_utils.py
[af-evaluator]: https://github.com/FoundationAgents/AFlow/blob/3f457218fc716093fe53f6df8a5d5e6379d66346/scripts/evaluator.py
