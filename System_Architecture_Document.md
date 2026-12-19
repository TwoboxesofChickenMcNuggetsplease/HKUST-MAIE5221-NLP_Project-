# System Architecture Document

**A** Luo Ziyang · **B** Li Yucheng · **C** Chen Ruichao · **D** Fan Bin

**Team OOM**

The Multi-Agent Collaborative Platform (MACP) turns a request into assignments for a team of agents. A local host checks the plan, controls tool access and records which responses produced the final file. A second task can reuse the same team and a checked copy of an earlier delivery.

![Planning routes ready steps to agents, the host checks evidence and publishes a versioned result.](MACP-System-Architecture-Team-OOM-diagram.png)

*Figure 1. The host schedules work, records tool evidence and makes completed files available for a separate audit. Arrows show the flow of requests, context and results.*

## System scope and deployment

The generic workbench runs on port 8773 by default. The fixed-roster course runner uses separate state. Its three demo ports are 8770–8772. Earlier repair evaluations use a separate scoring pipeline.

## How agents divide and review the work

A new run starts with a task, a unique run ID and the current provider configuration. A request accepted for processing returns HTTP 202. After a lost response, the client reads that same run before deciding whether any action is needed.

| **Team selection** | **How the host assigns work**                                                                                                                    |
|---|---|
| **Automatic**      | With only a task, the model proposes the roles and steps. A simple task may need just one agent.                                                 |
| **Role document**  | A structured roster fixes the roles. Each role receives work. For free-form descriptions, the operator reviews extracted roles before execution. |
| **Hybrid**         | The planner retains the supplied roles. The operator reviews additions before the host starts work.                                              |

### From a plan to concurrent assignments

The plan validator checks step IDs, role assignments and dependencies. Cycles are invalid. Optional steps can only occur at the ends of branches so that required steps never depend on optional results.

Each server handles one active run. The scheduler starts up to three ready assignments in parallel. A worker receives its role, the task, a shared brief and direct inputs. For example, a developer can build a booking form while a tester defines overlap cases. An integration step waits for both products.

### Feedback and human control

A worker can send up to two messages of 400 characters each to other steps. The host groups requests by target, removes duplicates and asks for a revision. Peer questions stay within the team. Agents state assumptions or conditional alternatives when details are missing.

Optional quality review compares outputs with the criteria. The reviewer can add up to three corrections for existing roles within the step limit. A second review cannot expand the plan again. The operator can inspect a preview and grant tools before execution. Planning itself sends information to the provider.

Default limits allow eight roles, twelve planned assignments, two feedback rounds and 72 reserved model calls per run. Review is off by default. See the execution policy.

## What a returning team remembers

Each task has its own run ID. Choosing Continue task appends a version to the existing session after a complete or partial delivery. The session store checks the team, agent identities, provider endpoint and saved files before rebuilding the next input.

| **State**             | **What the next task receives**                                                                                                                                             |
|---|---|
| **Shared context**    | Summaries of the last four delivered tasks and a list of saved files. Reading a file through a tool still requires authorization.                                           |
| **Role context**      | Up to four recent notes or output excerpts for that role. Each excerpt takes up to 384 UTF-8 bytes of the source. Only that role receives these notes through this channel. |
| **Selected delivery** | The host compares byte count and SHA-256 before supplying the complete selected file, its original request and any recorded legacy decisions.                               |
| **New permissions**   | Each task starts with tools off. Reusing a prior file does not restore an earlier grant. Failed or cancelled follow-ups add no new team memory.                             |

### How a revision changes the next answer

A worker can propose up to 16 exact replacements against the selected file. Each match must occur once and the ranges cannot overlap. The host checks the original bytes and digest, preserves the earlier version and passes the new text forward. Selecting an older file leaves recent summaries and current workspace files in place.

This is context-based adaptation. The team can carry a correction or a defective assumption into a later answer. The implementation supplies prior context at inference time. The evidence provides no basis for claiming a change to model weights.

### Separate memory paths

The earlier authenticated workspace supports confirmed, versioned teammate notes with withdrawal. The generic workbench uses a private, single-user store. Role-specific prompt selection offers no protection against a person who can read its local files.

The section “Evolution of intelligent agent memory during testing” in the companion Test Results and Performance Report describes how teams reuse earlier work.

## Tool isolation and delivery checks

The operator grants tools to individual roles at plan confirmation. A grant lasts through recovery of that run. The tool policy limits requests to four per turn, three tool turns per step and 64 tool calls per run.

| **Boundary**         | **Enforcement and evidence**                                                                                                                                                                         |
|---|---|
| **Local analysis**   | Text and data tools inspect supplied content. Virtual file access is limited to 16 files of up to 512 KiB each. A claimed write needs a matching successful receipt.                                 |
| **Public sources**   | The web reader admits approved public HTTPS pages. Local search uses those pages. Optional DeepSeek Search has a separate grant. A search match alone supplies no proof that an agent read the page. |
| **Code and browser** | Python and browser jobs need a Docker image pinned by digest. If the executor is unavailable, the tool fails. The host never falls back to direct execution.                                         |
| **Isolation limits** | Each job has a 20-second limit, one CPU, 512 MiB of memory and a 128-process limit. It runs as UID 65534 with a read-only root, no external network and temporary writable storage.                  |
The execution adapter selects the timeout. The resource policy and Docker executor enforce the process and filesystem limits. These controls apply to the isolated jobs.

### What happens after an interruption

A saved prefix can resume when a returned suffix supplies a valid byte position or a reliable overlap. An ambiguous join stops publication. An uncertain provider send requires an explicit decision before retry. Restarting preserves the call budget.

### What a download proves

The publisher records the source reply, byte count and SHA-256. Missing evidence, unresolved review findings or omissions can produce a partial result. The read-only verifier checks consistency. A reviewer still has to use the file, recalculate important figures and check factual claims against the sources.


### AI Usage Statement
All team members used chatGPT and Gemini to learn and understand the knowledge required in the project that they had not previously encountered or learned. After completing the study, each member is responsible for completing their own tasks