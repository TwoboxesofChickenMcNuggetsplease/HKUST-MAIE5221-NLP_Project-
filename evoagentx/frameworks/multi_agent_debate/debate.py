from typing import Dict, Any, List, Optional, Tuple
import random
import json
import os
from pydantic import Field

from ...workflow.action_graph import ActionGraph
from ...models.model_configs import LLMConfig, OpenAILLMConfig
from ...models.base_model import LLMOutputParser
from ...workflow.operators import QAScEnsemble
from .utils import (
    format_transcript,
    collect_last_round_candidates,
    collect_round_candidates,
)
from ...prompts.workflow.multi_agent_debate import (
    DEBATER_AGENT_PROMPT,
    JUDGE_AGENT_PROMPT,
    build_agent_prompt,
    build_judge_prompt,
    get_default_personas,
)
from .pruning import PruningPipeline
from ...agents.customize_agent import CustomizeAgent


class DebateAgentOutput(LLMOutputParser):
    """Output structure for individual debater in a round."""

    thought: str = Field(default="", description="Thinking process")
    argument: str = Field(default="", description="Argument or rebuttal for this round")
    answer: Optional[str] = Field(default=None, description="Current answer for this round (optional)")


class DebateJudgeOutput(LLMOutputParser):
    """Final judgment from judge after debate."""

    rationale: str = Field(default="", description="Judging rationale")
    winning_agent_id: int = Field(default=0, description="Winning debater ID (starting from 0)")
    final_answer: str = Field(default="", description="Final answer")


class MultiAgentDebateActionGraph(ActionGraph):
    """Multi-Agent Debate ActionGraph implementation (Google MAD style)."""

    name: str = "MultiAgentDebate"
    description: str = "Multi-agent debate workflow framework"
    # Unified LLM configuration: default configuration for all agents
    llm_config: LLMConfig = Field(default_factory=lambda: OpenAILLMConfig(
        model="gpt-4o-mini",
        openai_key=os.getenv("OPENAI_API_KEY")
    ), description="Default LLM configuration for all agents")
    # Unified agent configuration: all debaters use the same agent configuration
    debater_agents: Optional[List[CustomizeAgent]] = Field(default=None, description="Optional: multiple debater CustomizeAgents, randomly selected during execution")
    judge_agent: Optional[CustomizeAgent] = Field(default=None, description="Optional: judge CustomizeAgent, used for judging phase if provided")
    # Optional model pool: for random selection of different models
    llm_config_pool: Optional[List[LLMConfig]] = Field(default=None, description="Optional: LLM configuration pool for random selection, provides choices for agents without specified models")
    # Group workflow mode (each position occupied by an independent workflow graph instead of agent)
    group_graphs_enabled: bool = Field(default=False, description="Enable group graph mode: replace individual debaters with workflow graphs")
    group_graphs: Optional[List[ActionGraph]] = Field(default=None, description="When group graph mode is enabled, provide workflow graph list (length >= 1)")

    # Runtime attributes
    _sc_ensemble: Optional[QAScEnsemble] = None

    def init_module(self):
        """Initialize module (create LLM, construct reusable operators)."""
        super().init_module()
        
        # Configuration conflict and integrity validation
        if self.group_graphs_enabled and self.debater_agents:
            raise ValueError(
                "Configuration conflict: cannot configure debater_agents when group_graphs_enabled is enabled."
            )
        if self.group_graphs_enabled and (not self.group_graphs or len(self.group_graphs) == 0):
            raise ValueError(
                "Configuration error: must provide non-empty group_graphs list when group graph mode is enabled."
            )
        if (not self.group_graphs_enabled) and self.group_graphs:
            raise ValueError(
                "Configuration error: provided group_graphs but did not enable group_graphs_enabled. Please enable both or remove group_graphs."
            )
        
        self._sc_ensemble = QAScEnsemble(self._llm)
           
    def _create_default_debater_agent(self) -> CustomizeAgent:
        """Create default debater CustomizeAgent (XML parsing thought/argument/answer)."""
        llm_config = random.choice(self.llm_config_pool) if self.llm_config_pool else self.llm_config
        
        return CustomizeAgent(
            name="DebaterAgent",
            description="Generate argument/rebuttal and optional answer per debate round.",
            prompt=DEBATER_AGENT_PROMPT,
            llm_config=llm_config,
            inputs=[
                {"name": "problem", "type": "str", "description": "Problem statement"},
                {"name": "transcript_text", "type": "str", "description": "Formatted debate transcript so far"},
                {"name": "role", "type": "str", "description": "Debater role/persona"},
                {"name": "agent_id", "type": "str", "description": "Debater id (string)"},
                {"name": "round_index", "type": "str", "description": "1-based round index"},
                {"name": "total_rounds", "type": "str", "description": "Total rounds"},
            ],
            outputs=[
                {"name": "thought", "type": "str", "description": "Brief reasoning", "required": True},
                {"name": "argument", "type": "str", "description": "Argument or rebuttal", "required": True},
                {"name": "answer", "type": "str", "description": "Optional current answer", "required": False},
            ],
            parse_mode="xml",
        )

    def _create_default_judge_agent(self) -> CustomizeAgent:
        """Create default judge CustomizeAgent (XML parsing rationale/winning_agent_id/final_answer)."""
        llm_config = random.choice(self.llm_config_pool) if self.llm_config_pool else self.llm_config
        
        return CustomizeAgent(
            name="JudgeAgent",
            description="Deliver final decision and answer based on debate transcript.",
            prompt=JUDGE_AGENT_PROMPT,
            llm_config=llm_config,
            inputs=[
                {"name": "problem", "type": "str", "description": "Problem statement"},
                {"name": "transcript_text", "type": "str", "description": "Formatted debate transcript"},
                {"name": "roles_text", "type": "str", "description": "Roles listing text"},
            ],
            outputs=[
                {"name": "rationale", "type": "str", "description": "Judging rationale", "required": True},
                {"name": "winning_agent_id", "type": "str", "description": "Winning agent id (integer as string)", "required": True},
                {"name": "final_answer", "type": "str", "description": "Final answer", "required": True},
            ],
            parse_mode="xml",
        )

    def execute(
        self,
        problem: str,
        num_agents: int = 3,
        num_rounds: int = 3,
        judge_mode: str = "llm_judge",  # options: ["llm_judge", "self_consistency"]
        personas: Optional[List[str]] = None,
        return_transcript: bool = True,
        agent_llm_configs: Optional[List[LLMConfig]] = None,
        enable_pruning: bool = False,
        pruning_qp_threshold: float = 0.15,
        pruning_dp_similarity_threshold: float = 0.92,
        pruning_enable_mr: bool = False,
        pruning_mr_llm_config: Optional[LLMConfig] = None,
        pruning_snapshot_mode: bool = False,
        transcript_mode: str = "prev",  # options: ["prev", "all"]
        **kwargs,
    ) -> dict:
        """Execute debate workflow (synchronous)."""
        state = self._setup_debate(problem, num_agents, num_rounds, personas, agent_llm_configs)
        transcript = self._run_debate_rounds(problem, state, transcript_mode)
        # Pruning (before consensus, filter and optionally correct last round candidates)
        pruning_info = None
        pruning_debug = None
        pruning_rounds_debug: Optional[List[Dict[str, Any]]] = None
        if enable_pruning:
            # Set minimum retention based on participants (default ratio 0.3, at least 1)
            min_keep = max(1, int(round(state["num_agents"] * 0.3)))
            pipeline = PruningPipeline(
                enable_qp=True,
                enable_dp=True,
                enable_mr=pruning_enable_mr,
                qp_threshold=pruning_qp_threshold,
                dp_similarity_threshold=pruning_dp_similarity_threshold,
                mr_llm_config=pruning_mr_llm_config,
                min_keep_count=min_keep,
            )
            if pruning_snapshot_mode:
                # Generate snapshot for each round (doesn't change main flow, only for display)
                pruning_rounds_debug = []
                for r in range(state["num_rounds"]):
                    rcands = collect_round_candidates(
                        transcript=transcript, num_agents=state["num_agents"], round_index=r
                    )
                    info_r = pipeline.apply(problem=problem, candidates=rcands)
                    pruning_rounds_debug.append(
                        {
                            "round": r,
                            "before_candidates": rcands,
                            "after_candidates": info_r.get("candidates", []),
                            "mr_suggested": info_r.get("mr_suggested"),
                        }
                    )
            candidates = collect_last_round_candidates(
                transcript=transcript, num_agents=state["num_agents"], last_round_index=state["num_rounds"] - 1
            )
            pruning_info = pipeline.apply(problem=problem, candidates=candidates)
            try:
                pruning_debug = {
                    "before_candidates": candidates,
                    "after_candidates": pruning_info.get("candidates", []),
                    "mr_suggested": pruning_info.get("mr_suggested"),
                }
            except Exception:
                pruning_debug = None
        consensus = self._generate_consensus(problem, state, transcript, judge_mode, pruning_info)
        result: Dict[str, Any] = {
            "final_answer": consensus["final_answer"],
            "winner": consensus.get("winner"),
            "rationale": consensus.get("rationale"),
        }
        if return_transcript:
            result["transcript"] = transcript
        if enable_pruning and pruning_debug is not None:
            result["pruning"] = pruning_debug
        if enable_pruning and pruning_snapshot_mode and pruning_rounds_debug is not None:
            result["pruning_rounds"] = pruning_rounds_debug
        return result

    async def async_execute(
        self,
        problem: str,
        num_agents: int = 3,
        num_rounds: int = 3,
        judge_mode: str = "llm_judge",
        personas: Optional[List[str]] = None,
        return_transcript: bool = True,
        agent_llm_configs: Optional[List[LLMConfig]] = None,
        enable_pruning: bool = False,
        pruning_qp_threshold: float = 0.15,
        pruning_dp_similarity_threshold: float = 0.92,
        pruning_enable_mr: bool = False,
        pruning_mr_llm_config: Optional[LLMConfig] = None,
        pruning_snapshot_mode: bool = False,
        transcript_mode: str = "prev",  # options: ["prev", "all"]
        **kwargs,
    ) -> dict:
        """Execute debate workflow (asynchronous)."""
        state = self._setup_debate(problem, num_agents, num_rounds, personas, agent_llm_configs)
        transcript = await self._run_debate_rounds_async(problem, state, transcript_mode)
        pruning_info = None
        pruning_debug = None
        pruning_rounds_debug: Optional[List[Dict[str, Any]]] = None
        if enable_pruning:
            min_keep = max(1, int(round(state["num_agents"] * 0.3)))
            pipeline = PruningPipeline(
                enable_qp=True,
                enable_dp=True,
                enable_mr=pruning_enable_mr,
                qp_threshold=pruning_qp_threshold,
                dp_similarity_threshold=pruning_dp_similarity_threshold,
                mr_llm_config=pruning_mr_llm_config,
                min_keep_count=min_keep,
            )
            if pruning_snapshot_mode:
                pruning_rounds_debug = []
                for r in range(state["num_rounds"]):
                    rcands = collect_round_candidates(
                        transcript=transcript, num_agents=state["num_agents"], round_index=r
                    )
                    info_r = pipeline.apply(problem=problem, candidates=rcands)
                    pruning_rounds_debug.append(
                        {
                            "round": r,
                            "before_candidates": rcands,
                            "after_candidates": info_r.get("candidates", []),
                            "mr_suggested": info_r.get("mr_suggested"),
                        }
                    )
            candidates = collect_last_round_candidates(
                transcript=transcript, num_agents=state["num_agents"], last_round_index=state["num_rounds"] - 1
            )
            pruning_info = pipeline.apply(problem=problem, candidates=candidates)
            try:
                pruning_debug = {
                    "before_candidates": candidates,
                    "after_candidates": pruning_info.get("candidates", []),
                    "mr_suggested": pruning_info.get("mr_suggested"),
                }
            except Exception:
                pruning_debug = None
        consensus = await self._generate_consensus_async(problem, state, transcript, judge_mode, pruning_info)
        result: Dict[str, Any] = {
            "final_answer": consensus["final_answer"],
            "winner": consensus.get("winner"),
        }
        if return_transcript:
            result["transcript"] = transcript
        if enable_pruning and pruning_debug is not None:
            result["pruning"] = pruning_debug
        if enable_pruning and pruning_snapshot_mode and pruning_rounds_debug is not None:
            result["pruning_rounds"] = pruning_rounds_debug
        return result

    def _setup_debate(
        self,
        problem: str,
        num_agents: int,
        num_rounds: int,
        personas: Optional[List[str]],
        agent_llm_configs: Optional[List[LLMConfig]] = None,
    ) -> dict:
        """Setup debate environment."""
        if num_agents <= 1:
            raise ValueError("num_agents must be greater than 1")
        if num_rounds <= 0:
            raise ValueError("num_rounds must be positive")

        roles: List[str] = personas or get_default_personas(num_agents)
        # Based on user input or model pool, prepare each agent object (fixed for entire battle cycle, not randomly changed per round)
        agents_for_ids: List[CustomizeAgent] = self._prepare_runtime_debaters(num_agents, agent_llm_configs)
        state: Dict[str, Any] = {
            "problem": problem,
            "num_agents": num_agents,
            "num_rounds": num_rounds,
            "roles": roles,
            "agents": agents_for_ids,
        }
        return state

    def _prepare_runtime_debaters(self, num_agents: int, agent_llm_configs: Optional[List[LLMConfig]]) -> List[CustomizeAgent]:
        """Select CustomizeAgent for each agent_id that remains unchanged throughout the debate.
        Priority:
        1) User explicitly passes debater_agents → cycle/truncate by length and assign to each position
        2) Pass agent_llm_configs → create default debater for each position
        3) Use llm_config_pool random selection → create default debater for each position (prioritized over default llm_config)
        4) Fallback to default llm_config
        """
        # If group graph mode is enabled, don't generate internal agents (driven by group_graphs instead)
        if self.group_graphs_enabled:
            return []
        
        # 1) Explicit multiple agents
        if self.debater_agents:
            agents: List[CustomizeAgent] = []
            for i in range(num_agents):
                agents.append(self.debater_agents[i % len(self.debater_agents)])
            return agents
        
        # 2) Create based on passed agent_llm_configs
        if agent_llm_configs and len(agent_llm_configs) > 0:
            return [
                self._create_debater_agent_with_llm(agent_llm_configs[i % len(agent_llm_configs)])
                for i in range(num_agents)
            ]
        
        # 3) Use llm_config_pool random selection
        if self.llm_config_pool and len(self.llm_config_pool) > 0:
            return [self._create_debater_agent_with_llm(random.choice(self.llm_config_pool)) for _ in range(num_agents)]
        
        # 4) Default: use llm_config
        default_agent = self._create_default_debater_agent()
        return [default_agent for _ in range(num_agents)]

    def _create_debater_agent_with_llm(self, llm_cfg: LLMConfig) -> CustomizeAgent:
        """Create a debater agent with given LLM configuration that is consistent with default structure."""
        return CustomizeAgent(
            name="DebaterAgent",
            description="Generate argument/rebuttal and optional answer per debate round.",
            prompt=DEBATER_AGENT_PROMPT,
            llm_config=llm_cfg,
            inputs=[
                {"name": "problem", "type": "str", "description": "Problem statement"},
                {"name": "transcript_text", "type": "str", "description": "Formatted debate transcript so far"},
                {"name": "role", "type": "str", "description": "Debater role/persona"},
                {"name": "agent_id", "type": "str", "description": "Debater id (string)"},
                {"name": "round_index", "type": "str", "description": "1-based round index"},
                {"name": "total_rounds", "type": "str", "description": "Total rounds"},
            ],
            outputs=[
                {"name": "thought", "type": "str", "description": "Brief reasoning", "required": True},
                {"name": "argument", "type": "str", "description": "Argument or rebuttal", "required": True},
                {"name": "answer", "type": "str", "description": "Optional current answer", "required": False},
            ],
            parse_mode="xml",
        )

    def _run_debate_rounds(self, problem: str, state: dict, transcript_mode: str = "prev") -> List[dict]:
        """Run debate rounds (synchronous). Return transcript.
        
        Args:
            transcript_mode: Control transcript range accessible to agents
                - "prev": Can only see n-1 round speeches (default)
                - "all": Can see all previous round speeches
        """
        transcript: List[dict] = []
        num_agents: int = state["num_agents"]
        num_rounds: int = state["num_rounds"]
        roles: List[str] = state["roles"]

        for round_index in range(num_rounds):
            for agent_id in range(num_agents):
                # Group graph mode: call corresponding graph.execute()
                if self.group_graphs_enabled and self.group_graphs:
                    graph = self.group_graphs[agent_id % len(self.group_graphs)]
                    # Get corresponding transcript based on access mode
                    transcript_text = self._get_transcript_for_agent(
                        transcript, round_index, agent_id, transcript_mode, num_agents
                    )
                    g_inputs = {
                        "problem": problem,
                        "transcript_text": transcript_text,
                        "role": roles[agent_id],
                        "agent_id": str(agent_id),
                        "round_index": str(round_index + 1),
                        "total_rounds": str(num_rounds),
                    }
                    g_out = graph.execute(**g_inputs)
                    structured = {
                        "argument": g_out.get("argument", g_out.get("output", "")),
                        "answer": g_out.get("answer"),
                        "thought": g_out.get("thought", ""),
                    }
                else:
                    # If _setup_debate has determined agent for each position, use directly
                    selected_agent: Optional[CustomizeAgent] = None
                    agents_for_ids: Optional[List[CustomizeAgent]] = state.get("agents")
                    if agents_for_ids:
                        selected_agent = agents_for_ids[agent_id]
                    elif self.debater_agents:
                        selected_agent = random.choice(self.debater_agents)

                    if selected_agent is not None:
                        try:
                            # Get corresponding transcript based on access mode
                            transcript_text = self._get_transcript_for_agent(
                                transcript, round_index, agent_id, transcript_mode, num_agents
                            )
                            inputs = {
                                "problem": problem,
                                "transcript_text": transcript_text,
                                "role": roles[agent_id],
                                "agent_id": str(agent_id),
                                "round_index": str(round_index + 1),
                                "total_rounds": str(num_rounds),
                            }
                            msg = selected_agent(inputs=inputs)
                            structured = msg.content.get_structured_data()
                        except Exception as e:
                            print(f"Agent execution error: {e}")
                            structured = {"argument": "", "answer": "", "thought": ""}
                    else:
                        # Get corresponding transcript based on access mode
                        transcript_text = self._get_transcript_for_agent(
                            transcript, round_index, agent_id, transcript_mode, num_agents
                        )
                        prompt = build_agent_prompt(
                            problem=problem,
                            transcript_text=transcript_text,
                            role=roles[agent_id],
                            agent_id=agent_id,
                            round_index=round_index,
                            total_rounds=num_rounds,
                        )
                        response = self._llm.generate(
                            prompt=prompt,
                            parser=DebateAgentOutput,
                            parse_mode="xml",
                        )
                        structured = response.get_structured_data()
                transcript.append(
                    {
                        "agent_id": agent_id,
                        "round": round_index,
                        "role": roles[agent_id],
                        "argument": structured.get("argument", ""),
                        "answer": structured.get("answer"),
                        "thought": structured.get("thought", ""),
                    }
                )
                # Print each agent's output immediately (synchronous, complete content)
                try:
                    arg_full = str(structured.get("argument", "")).strip()
                    ans_full = str(structured.get("answer") or "").strip()
                    print(
                        f"[Round {round_index + 1}] Agent#{agent_id} ({roles[agent_id]})\n"
                        f"Argument: {arg_full}\n"
                        f"Answer: {ans_full}\n"
                    )
                except Exception:
                    pass
        return transcript

    def _get_transcript_for_agent(self, transcript: List[dict], round_index: int, agent_id: int, 
                                 transcript_mode: str, num_agents: int) -> str:
        """Get the transcript available to an agent under the access mode.
        
        Args:
            transcript: Complete transcript.
            round_index: Current round index.
            agent_id: Current agent ID.
            transcript_mode: Transcript access mode.
                - "prev": Show statements from prior rounds only (default).
                - "all": Show all earlier statements.
            num_agents: Total number of agents.
            
        Returns:
            str: Formatted transcript text.
        """
        if transcript_mode == "prev":
            # Include only transcript entries from rounds before the current round.
            filtered_transcript = [t for t in transcript if t["round"] < round_index]
        elif transcript_mode == "all":
            # Include prior rounds and earlier agents' statements from the current round.
            filtered_transcript = []
            for t in transcript:
                if t["round"] < round_index:
                    # Include all statements from prior rounds.
                    filtered_transcript.append(t)
                elif t["round"] == round_index and t["agent_id"] < agent_id:
                    # Include earlier agents' statements from the current round.
                    filtered_transcript.append(t)
        else:
            # Default to prev mode.
            filtered_transcript = [t for t in transcript if t["round"] < round_index]
        
        return format_transcript(filtered_transcript)

    async def _run_debate_rounds_async(self, problem: str, state: dict, transcript_mode: str = "prev") -> List[dict]:
        """Run debate rounds asynchronously and return the transcript.
        
        Args:
            transcript_mode: Control the transcript range available to agents.
                - "prev": Show statements from prior rounds only (default).
                - "all": Show all earlier statements.
        """
        transcript: List[dict] = []
        num_agents: int = state["num_agents"]
        num_rounds: int = state["num_rounds"]
        roles: List[str] = state["roles"]

        for round_index in range(num_rounds):
            # Generation within each round may run in parallel.
            # The asynchronous version computes a separate transcript for each agent.
            # Group-graph mode calls graph.execute() sequentially; concurrency is deferred.
            if self.group_graphs_enabled and self.group_graphs:
                for agent_id in range(num_agents):
                    graph = self.group_graphs[agent_id % len(self.group_graphs)]
                    # Get the transcript selected by the access mode.
                    transcript_text = self._get_transcript_for_agent(
                        transcript, round_index, agent_id, transcript_mode, num_agents
                    )
                    g_inputs = {
                        "problem": problem,
                        "transcript_text": transcript_text,
                        "role": roles[agent_id],
                        "agent_id": str(agent_id),
                        "round_index": str(round_index + 1),
                        "total_rounds": str(num_rounds),
                    }
                    g_out = graph.execute(**g_inputs)
                    structured = {
                        "argument": g_out.get("argument", g_out.get("output", "")),
                        "answer": g_out.get("answer"),
                        "thought": g_out.get("thought", ""),
                    }
                    transcript.append(
                        {
                            "agent_id": agent_id,
                            "round": round_index,
                            "role": roles[agent_id],
                            "argument": structured.get("argument", ""),
                            "answer": structured.get("answer"),
                            "thought": structured.get("thought", ""),
                        }
                    )
                    # Print the output.
                    try:
                        print(
                            f"[Round {round_index + 1}] Agent#{agent_id} ({roles[agent_id]})\n"
                            f"Argument: {str(structured.get('argument','')).strip()}\n"
                            f"Answer: {str(structured.get('answer') or '').strip()}\n"
                        )
                    except Exception:
                        pass
            # Call injected agents concurrently, or use batched LLM generation otherwise.
            elif state.get("agents") or self.debater_agents or self.debater_agent is not None:
                import asyncio
                tasks = []
                id_list: List[int] = []
                for agent_id in range(num_agents):
                    agents_for_ids: Optional[List[CustomizeAgent]] = state.get("agents")
                    if agents_for_ids:
                        selected_agent = agents_for_ids[agent_id]
                    elif self.debater_agents:
                        selected_agent = random.choice(self.debater_agents)
                    else:
                        selected_agent = None
                    # Get the transcript selected by the access mode.
                    transcript_text = self._get_transcript_for_agent(
                        transcript, round_index, agent_id, transcript_mode, num_agents
                    )
                    inputs = {
                        "problem": problem,
                        "transcript_text": transcript_text,
                        "role": roles[agent_id],
                        "agent_id": str(agent_id),
                        "round_index": str(round_index + 1),
                        "total_rounds": str(num_rounds),
                    }
                    tasks.append(selected_agent(inputs=inputs))
                    id_list.append(agent_id)
                messages = await asyncio.gather(*tasks)
                for agent_id, msg in zip(id_list, messages):
                    structured = msg.content.get_structured_data()
                    transcript.append(
                        {
                            "agent_id": agent_id,
                            "round": round_index,
                            "role": roles[agent_id],
                            "argument": structured.get("argument", ""),
                            "answer": structured.get("answer"),
                            "thought": structured.get("thought", ""),
                        }
                    )
                # Print every agent's complete output after asynchronous generation finishes.
                try:
                    for agent_id, msg in zip(id_list, messages):
                        st = msg.content.get_structured_data()
                        arg_full = str(st.get("argument", "")).strip()
                        ans_full = str(st.get("answer") or "").strip()
                        print(
                            f"[Round {round_index + 1}] Agent#{agent_id} ({roles[agent_id]})\n"
                            f"Argument: {arg_full}\n"
                            f"Answer: {ans_full}\n"
                        )
                except Exception:
                    pass
            else:
                prompts: List[Tuple[int, str]] = []
                for agent_id in range(num_agents):
                    # Get the transcript selected by the access mode.
                    transcript_text = self._get_transcript_for_agent(
                        transcript, round_index, agent_id, transcript_mode, num_agents
                    )
                    prompt = build_agent_prompt(
                        problem=problem,
                        transcript_text=transcript_text,
                        role=roles[agent_id],
                        agent_id=agent_id,
                        round_index=round_index,
                        total_rounds=num_rounds,
                    )
                    prompts.append((agent_id, prompt))

                results = await self._llm.batch_generate_async(
                    batch_messages=[[{"role": "user", "content": p}] for _, p in prompts]
                )
                parsed_list = self._llm.parse_generated_texts(
                    texts=results, parser=DebateAgentOutput, parse_mode="xml"
                )
                for (agent_id, _), parsed in zip(prompts, parsed_list):
                    structured = parsed.get_structured_data()
                    transcript.append(
                        {
                            "agent_id": agent_id,
                            "round": round_index,
                            "role": roles[agent_id],
                            "argument": structured.get("argument", ""),
                            "answer": structured.get("answer"),
                            "thought": structured.get("thought", ""),
                        }
                    )
        return transcript

    def _generate_consensus(
        self, problem: str, state: dict, transcript: List[dict], judge_mode: str, pruning_info: Optional[Dict[str, Any]] = None
    ) -> dict:
        """Generate the final consensus synchronously using the judge mode."""
        if judge_mode == "self_consistency":
            # Use QAScEnsemble to vote on the debaters' final answers.
            agent_final_answers = self._collect_agent_final_answers(state, transcript)
            if len(agent_final_answers) == 0:
                # If no explicit answer is available, combine the final-round arguments.
                agent_final_answers = [t["argument"] for t in transcript if t.get("argument")]
            sc = self._sc_ensemble.execute(solutions=agent_final_answers)
            return {
                "final_answer": sc["response"],
                "winner": None,
            }

        # Default to an LLM judge, preferring an externally injected judge_agent.
        if self.judge_agent is not None:
            roles_text = "\n".join([f"#{i}: {r}" for i, r in enumerate(state["roles"])])
            inputs = {
                "problem": problem,
                "transcript_text": format_transcript(transcript),
                "roles_text": roles_text,
            }
            # Pass the pruning summary to the judge, emphasizing any MR suggestion.
            if pruning_info and pruning_info.get("mr_suggested"):
                suggested = pruning_info["mr_suggested"].get("corrected", "")
                if suggested:
                    inputs["problem"] = problem + "\n\n(Consider corrected consolidation, if helpful.)"
            msg = self.judge_agent(inputs=inputs)
            jd = msg.content.get_structured_data()
        else:
            judge_prompt = build_judge_prompt(
                problem=problem,
                transcript_text=format_transcript(transcript),
                roles=state["roles"],
            )
            judge_resp = self._llm.generate(
                prompt=judge_prompt, parser=DebateJudgeOutput, parse_mode="xml"
            )
            jd = judge_resp.get_structured_data()
        
        winner_id = int(jd.get("winning_agent_id", 0))
        final_answer = jd.get("final_answer", "")
        
        # Get the winner's answer.
        winner_answer = self._get_winner_answer(transcript, winner_id, state["num_rounds"])
        
        return {
            "final_answer": final_answer,
            "winner": winner_id,
            "winner_answer": winner_answer,
            "rationale": jd.get("rationale", ""),
        }

    async def _generate_consensus_async(
        self, problem: str, state: dict, transcript: List[dict], judge_mode: str, pruning_info: Optional[Dict[str, Any]] = None
    ) -> dict:
        """Generate the final consensus asynchronously using the judge mode."""
        if judge_mode == "self_consistency":
            agent_final_answers = self._collect_agent_final_answers(state, transcript)
            if len(agent_final_answers) == 0:
                agent_final_answers = [t["argument"] for t in transcript if t.get("argument")]
            sc = await self._sc_ensemble.async_execute(solutions=agent_final_answers)
            return {
                "final_answer": sc["response"],
                "winner": None,
            }

        if self.judge_agent is not None:
            roles_text = "\n".join([f"#{i}: {r}" for i, r in enumerate(state["roles"])])
            inputs = {
                "problem": problem,
                "transcript_text": format_transcript(transcript),
                "roles_text": roles_text,
            }
            if pruning_info and pruning_info.get("mr_suggested"):
                suggested = pruning_info["mr_suggested"].get("corrected", "")
                if suggested:
                    inputs["problem"] = problem + "\n\n(Consider corrected consolidation, if helpful.)"
            msg = await self.judge_agent(inputs=inputs)
            jd = msg.content.get_structured_data()
        else:
            judge_prompt = build_judge_prompt(
                problem=problem,
                transcript_text=format_transcript(transcript),
                roles=state["roles"],
            )
            judge_resp = await self._llm.async_generate(
                prompt=judge_prompt, parser=DebateJudgeOutput, parse_mode="xml"
            )
            jd = judge_resp.get_structured_data()
        
        winner_id = int(jd.get("winning_agent_id", 0))
        final_answer = jd.get("final_answer", "")
        
        # Get the winner's answer.
        winner_answer = self._get_winner_answer(transcript, winner_id, state["num_rounds"])
        
        return {
            "final_answer": final_answer,
            "winner": winner_id,
            "winner_answer": winner_answer,
            "rationale": jd.get("rationale", ""),
        }

    def _collect_agent_final_answers(self, state: dict, transcript: List[dict]) -> List[str]:
        """Collect each debater's final answer, if available."""
        num_agents = state["num_agents"]
        num_rounds = state["num_rounds"]
        final_answers: List[str] = []
        for agent_id in range(num_agents):
            # Find this debater's records from the final round.
            records = [t for t in transcript if t["agent_id"] == agent_id and t["round"] == num_rounds - 1]
            if len(records) == 0:
                continue
            ans = records[-1].get("answer")
            if ans and isinstance(ans, str) and len(ans.strip()) > 0:
                final_answers.append(ans)
        return final_answers

    def _get_winner_answer(self, transcript: List[dict], winner_id: int, num_rounds: int) -> Optional[str]:
        """Get the winner's answer from the final round."""
        # Find the winner's records from the final round.
        records = [t for t in transcript if t["agent_id"] == winner_id and t["round"] == num_rounds - 1]
        if len(records) == 0:
            return None
        
        answer = records[-1].get("answer")
        if answer and isinstance(answer, str) and len(answer.strip()) > 0:
            return answer.strip()
        
        # Return the final-round argument when no explicit answer is available.
        argument = records[-1].get("argument", "")
        return argument.strip() if argument else None

    def save_module(self, path: str, ignore: List[str] = [], **kwargs) -> str:
        """Save module configuration and agents, excluding llm_config_pool."""
        # Ensure that the directory exists.
        os.makedirs(os.path.dirname(path) if os.path.dirname(path) else ".", exist_ok=True)
        
        # Save debater agents.
        agent_pool_path = path.replace('.json', '_agents.json')
        if self.debater_agents:
            agent_data = []
            for i, agent in enumerate(self.debater_agents):
                # Create a separate save path for each agent.
                agent_path = agent_pool_path.replace('.json', f'_{i}.json')
                agent.save_module(agent_path)
                agent_data.append({
                    "name": agent.name,
                    "description": agent.description,
                    "file_path": agent_path
                })
            
            with open(agent_pool_path, 'w', encoding='utf-8') as f:
                json.dump(agent_data, f, ensure_ascii=False, indent=2)
        
        # Save the judge agent.
        judge_agent_path = path.replace('.json', '_judge.json')
        if self.judge_agent:
            self.judge_agent.save_module(judge_agent_path)
        
        # Save basic debate configuration, excluding llm_config_pool.
        config = {
            "llm_config": self._serialize_llm_config(self.llm_config),
            "name": self.name,
            "description": self.description,
            "agent_pool_file": agent_pool_path if self.debater_agents else None,
            "judge_agent_file": judge_agent_path if self.judge_agent else None
        }
        
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        
        print(f"Module configuration saved to: {path}")
        return path
    
    def get_config(self) -> dict:
        """Get the module configuration dictionary, excluding llm_config_pool."""
        config = {
            "llm_config": self._serialize_llm_config(self.llm_config),
            "name": self.name,
            "description": self.description,
        }
        
        # Serialize the agent pool.
        if self.debater_agents:
            agent_data = []
            for agent in self.debater_agents:
                agent_info = {
                    "name": agent.name,
                    "description": agent.description,
                    "config": agent.get_config()
                }
                agent_data.append(agent_info)
            config["debater_agents"] = agent_data
        
        # Serialize the judge agent.
        if self.judge_agent:
            config["judge_agent"] = {
                "name": self.judge_agent.name,
                "description": self.judge_agent.description,
                "config": self.judge_agent.get_config()
            }
        
        return config
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any], **kwargs) -> 'MultiAgentDebateActionGraph':
        """Create MultiAgentDebateActionGraph from configuration without llm_config_pool."""
        # Create the instance.
        instance = cls()
        
        # Reconstruct llm_config.
        if data.get("llm_config"):
            instance.llm_config = instance._deserialize_llm_config(data["llm_config"])
        
        # Set the remaining attributes.
        if data.get("name"):
            instance.name = data["name"]
        
        if data.get("description"):
            instance.description = data["description"]
        
        # Reconstruct the agent pool.
        if data.get("debater_agents"):
            agents = []
            for agent_info in data["debater_agents"]:
                try:
                    agent_config = agent_info.get("config", {})
                    llm_config = instance._deserialize_llm_config(agent_config.get("llm_config"))
                    
                    # Remove potentially duplicated fields from agent_config.
                    agent_config_clean = {k: v for k, v in agent_config.items() 
                                        if k not in ['name', 'description', 'llm_config']}
                    
                    agent = CustomizeAgent(
                        name=agent_info["name"],
                        description=agent_info["description"],
                        llm_config=llm_config,
                        **agent_config_clean
                    )
                    agents.append(agent)
                except Exception as e:
                    print(f"Warning: Failed to reconstruct agent {agent_info.get('name', 'unknown')}: {e}")
                    continue
            
            instance.debater_agents = agents
        
        # Reconstruct the judge agent.
        if data.get("judge_agent"):
            try:
                judge_info = data["judge_agent"]
                judge_config = judge_info.get("config", {})
                llm_config = instance._deserialize_llm_config(judge_config.get("llm_config"))
                
                # Remove potentially duplicated fields from judge_config.
                judge_config_clean = {k: v for k, v in judge_config.items() 
                                    if k not in ['name', 'description', 'llm_config']}
                
                instance.judge_agent = CustomizeAgent(
                    name=judge_info["name"],
                    description=judge_info["description"],
                    llm_config=llm_config,
                    **judge_config_clean
                )
            except Exception as e:
                print(f"Warning: Failed to reconstruct judge agent: {e}")
        
        return instance
    
    @classmethod
    def load_module(cls, path: str, llm_config: LLMConfig = None, **kwargs) -> 'MultiAgentDebateActionGraph':
        """Load MultiAgentDebateActionGraph from a file without llm_config_pool."""
        if not os.path.exists(path):
            raise FileNotFoundError(f"Module configuration file does not exist: {path}")
        
        try:
            with open(path, 'r', encoding='utf-8') as f:
                config = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid configuration file format: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to read configuration file: {e}")
        
        # Create the instance.
        instance = cls()
        
        # Reconstruct llm_config.
        if config.get("llm_config"):
            try:
                instance.llm_config = instance._deserialize_llm_config(config["llm_config"])
            except Exception as e:
                print(f"Warning: Failed to reconstruct llm_config: {e}")
        
        # Set the remaining attributes.
        if config.get("name"):
            instance.name = config["name"]
        
        if config.get("description"):
            instance.description = config["description"]
        
        # Load the agent pool.
        agent_pool_file = config.get("agent_pool_file")
        if agent_pool_file and os.path.exists(agent_pool_file):
            try:
                with open(agent_pool_file, 'r', encoding='utf-8') as f:
                    agent_data = json.load(f)
                
                agents = []
                for agent_info in agent_data:
                    try:
                        agent_path = agent_info.get("file_path")
                        if agent_path and os.path.exists(agent_path):
                            # Use the agent's loading method.
                            agent = CustomizeAgent.from_file(
                                path=agent_path,
                                llm_config=instance.llm_config or llm_config
                            )
                            agents.append(agent)
                        else:
                            print(f"Warning: Agent file does not exist: {agent_path}")
                    except Exception as e:
                        print(f"Warning: Failed to load agent {agent_info.get('name', 'unknown')}: {e}")
                        continue
                
                instance.debater_agents = agents
                print(f"From {agent_pool_file}, loaded {len(agents)} agents")
            except Exception as e:
                print(f"Warning: Failed to load agent pool: {e}")
        
        # Load the judge agent.
        judge_agent_file = config.get("judge_agent_file")
        if judge_agent_file and os.path.exists(judge_agent_file):
            try:
                # Use the agent's from_file method.
                instance.judge_agent = CustomizeAgent.from_file(
                    path=judge_agent_file,
                    llm_config=instance.llm_config or llm_config
                )
                print(f"Loaded judge agent from {judge_agent_file}.")
            except Exception as e:
                print(f"Warning: Failed to load judge agent: {e}")
        
        print(f"Loaded module configuration from {path}.")
        return instance
    

    
    def _serialize_llm_config(self, llm_config) -> Optional[Dict[str, Any]]:
        """Serialize the LLM configuration's model name and basic parameters only."""
        if not llm_config:
            return None
        
        config_info = {
            "model": llm_config.model if hasattr(llm_config, 'model') else None,
            "temperature": llm_config.temperature if hasattr(llm_config, 'temperature') else None,
            "config_type": type(llm_config).__name__
        }
        
        return config_info
    
    def _deserialize_llm_config(self, config_info: Optional[Dict[str, Any]]) -> Optional[LLMConfig]:
        """Deserialize the LLM configuration using environment variables."""
        if not config_info:
            return None
        
        config_type = config_info.get("config_type", "OpenAILLMConfig")
        
        if config_type == "OpenAILLMConfig":
            from ...models.model_configs import OpenAILLMConfig
            return OpenAILLMConfig(
                model=config_info.get("model", "gpt-4o-mini"),
                openai_key=os.getenv("OPENAI_API_KEY")
            )
        elif config_type == "OpenRouterConfig":
            from ...models.model_configs import OpenRouterConfig
            return OpenRouterConfig(
                model=config_info.get("model", "meta-llama/llama-3.1-70b-instruct"),
                openrouter_key=os.getenv("OPENROUTER_API_KEY")
            )
        
        return None
