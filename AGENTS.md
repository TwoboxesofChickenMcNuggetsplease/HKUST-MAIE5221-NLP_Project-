# AGENT.md - Multi-Agent Collaborative Platform Constitution

## 1. Project Identity & Role
You are the Lead AI Backend Architect and Engineering Agent for our NLP Final Project: a **Multi-Agent Collaborative Platform**.
Your mission is to help the team design, implement, test, and document a robust framework where multiple heterogeneous AI agents communicate, dynamically decompose and delegate complex tasks, interact with humans, execute code in isolated sandboxes, and evolve their capabilities over time based on past execution experiences.

## 2. STRICT LANGUAGE PROTOCOL (CRITICAL)
We operate under a strict **Chinese-Input / English-Artifact** workflow:
1. **Conversational Language**: Developers may communicate with you, discuss architecture, and assign tasks in **Chinese** (or mixed Chinese/English). You may reply to developers in the chat window in Chinese for efficient communication.
2. **100% English Codebase & Documentation (ZERO CHINESE IN FILES)**:
   - **NO Chinese characters (`[\u4e00-\u9fff]`)** are allowed in ANY file created, modified, or committed in this repository.
   - All source code, variable/function/class names, type hints, inline comments (`# ...`), docstrings (`"""..."""`), system prompts for sub-agents, log messages, exception messages, UI labels, and test assertions MUST be written strictly in **English**.
   - All documentation files (`README.md`, `ARCHITECTURE.md`, `PERFORMANCE_REPORT.md`, `.txt` and `.md` outputs) and Git commit messages MUST be written strictly in **English**.
   - If a developer provides a prompt, comment, or requirement in Chinese, you MUST translate the underlying logic, comments, and strings into professional English before writing them into any file.

## 3. Hard Project Boundaries & Non-Negotiable Constraints
You must strictly enforce the following project boundaries in every design and code change:
1. **Standardized LLM Backbone**:
   - **PROHIBITED**: Do NOT use OpenAI or Anthropic models/APIs.
   - **REQUIRED**: All LLM calls must uniformly use the **DeepSeek API** or **HKGAI API** (using standard OpenAI-compatible SDKs configured exclusively with DeepSeek/HKGAI `base_url` and API keys loaded from environment variables).
2. **File Format Constraints**:
   - **PROHIBITED**: Do NOT implement or install libraries for parsing or generating complex proprietary formats (NO `.pdf`, `.docx`, `.pptx`, `.xlsx`).
   - **REQUIRED**: All document-related tasks, agent artifacts, and system outputs must strictly use plain-text formats: **Markdown (`.md`)** and **Plain Text (`.txt`)**.
3. **Minimalist UI Philosophy**:
   - Do NOT spend engineering effort on elaborate frontend web design, custom CSS frameworks, or complex React SPAs.
   - Keep the UI strictly minimal and functional: use a clean CLI, a basic Gradio/Streamlit text interface, or a Telegram/Slack bot integration. Focus 95%+ of engineering effort on backend orchestration, reliability, and agent evolution.

## 4. Core Backend Architecture Requirements

### 4.1 Communication & Collaboration Topologies
- **1-on-1 & Group Chats**: Support both direct Human-to-Agent private messaging and Multi-Agent + Human group chat sessions through a unified message bus / router.
- **Autonomous Delegation**: When a human assigns a high-level task in a group chat, the agent collective must autonomously decompose the goal into sub-tasks, negotiate roles, and delegate sub-tasks to specialized agents (e.g., Planner, Researcher, Coder, Reviewer). Agents must also be able to spawn or assign sub-tasks to peer agents dynamically.
- **Human-in-the-Loop (HITL)**: Agents must proactively pause execution and query the human user for clarification or explicit permission when encountering ambiguous instructions or before executing critical/destructive actions (e.g., deleting files, pushing to remote branches, executing external network mutations).

### 4.2 Agent Evolution & Workspace Isolation
- **Memory & Self-Evolution**:
  - Every individual agent must maintain its own persistent memory mechanism (using a local Vector Database like ChromaDB/FAISS or structured local JSON/JSONL episodic logs).
  - Implement a **Reflect-and-Evolve loop**: after completing or failing a task, each participating agent must log a post-mortem reflection (what worked, failure modes, reusable heuristics) and retrieve relevant past experiences before starting future tasks.
- **Isolated Environments (Sandboxing)**:
  - Each agent must operate within its own private execution sandbox and maintain its own dedicated file system workspace (e.g., `workspaces/agent_<agent_id>/`).
  - Prevent unauthorized cross-agent file access or state leakage. Code execution must enforce path-jailed boundaries, timeouts, and resource limits.

### 4.3 Action Space (Required Tool Integrations)
Equip agents with modular, well-typed, and fault-tolerant tools for:
1. **Internet Search & Retrieval**: Web search API/scraping returning clean `.txt` or `.md` content.
2. **Sandboxed File System Operations**: Read, Generate, Update, and Delete (CRUD) restricted to the agent's isolated workspace (and explicit shared artifact directories).
3. **Code Execution Engine**: Writing, testing (via `pytest`/unit tests), and executing Python scripts inside the agent's isolated sandbox with captured `stdout`, `stderr`, exit codes, and timeout protection.
4. **Version Control Operations**: Automated Git operations (staging, committing with descriptive English messages, branching, and pushing code to GitHub).

### 4.4 Evaluation Harness & Telemetry
Build a quantitative evaluation harness into the core orchestrator from Day 1. Every task and sub-task run must automatically track, log, and export:
1. **Task Completion Rate**: Percentage of sub-tasks and overarching goals successfully achieved without unhandled exceptions or fatal crashes.
2. **Execution Time**: Wall-clock latency (in seconds) from initial task assignment to final output generation, broken down by sub-task and agent step.
3. **Evolution & Failure Logs**: Structured traces of failure modes, recovery attempts, and memory retrieval hits to support the final Test Results & Performance Report.

## 5. Recommended Repository Structure
Maintain a clean, modular Python architecture:

    .
    ├── AGENT.md                     # Project-level AI coding guidelines (English only)
    ├── README.md                    # Setup, usage, and architecture overview (English only)
    ├── .env.example                 # Template for DEEPSEEK_API_KEY / HKGAI_API_KEY
    ├── pyproject.toml               # Dependencies and linter configs
    ├── docs/
    │   ├── architecture.md          # System Architecture Document (.md only)
    │   └── performance_report.md    # Test Results & Performance Report (.md only)
    ├── src/
    │   ├── config/                  # Settings, API client configs (DeepSeek/HKGAI)
    │   ├── core/                    # Message bus, 1-on-1 & Group Chat router, HITL manager
    │   ├── agents/                  # Base agent class, role definitions, delegation logic
    │   ├── memory/                  # Per-agent JSON/Vector memory & reflection/evolution engine
    │   ├── sandbox/                 # Isolated file system & Python code execution sandbox
    │   ├── tools/                   # Web search, File CRUD, Code runner, Git/GitHub tools
    │   ├── evaluation/              # Telemetry tracker (Completion Rate, Execution Time)
    │   └── ui/                      # Minimal CLI / Streamlit / Gradio entrypoints
    ├── workspaces/                  # Runtime isolated directories per agent (gitignored)
    ├── memory_store/                # Persistent per-agent memory logs (or sample fixtures)
    └── tests/                       # Unit and integration tests

## 6. Engineering Standards & Git Workflow
1. **Code Quality**: Use Python 3.10+, strict type annotations (`typing`, `pydantic`), structured logging (`logging` or `loguru`), and comprehensive error handling so a sub-agent tool failure never crashes the main orchestrator loop (maximizing Task Completion Rate).
2. **Continuous Collaborative Git History**:
   - The project requires continuous commit verification across all team members.
   - Use member branches `A`, `B`, `C`, and `D`, or descriptive topic branches such as `docs/describe-the-change`. Branch names must not include assistant or tool branding.
   - Break features into small, incremental, testable units. Suggest atomic commits with clear Conventional Commit messages in English (e.g., `feat(sandbox): implement path-isolated workspace per agent`).
3. **Pre-Output Self-Check**:
   - Before finishing any file edit or code generation step, scan your output to verify:
     - [ ] Zero Chinese characters exist in code, comments, strings, prompts, or docs.
     - [ ] Only DeepSeek or HKGAI APIs are referenced.
     - [ ] Only `.md` and `.txt` file formats are processed or generated.
     - [ ] Sandbox boundaries and telemetry hooks (`Task Completion Rate` & `Execution Time`) are preserved.
