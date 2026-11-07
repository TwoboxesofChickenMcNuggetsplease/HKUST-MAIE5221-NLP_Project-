"""Construct one private Agent/Action pair for an explicitly supplied session."""

from evoagentx.agents.agent import Agent
from macp.adapters.fake import FakeProvider
from macp.agents.decisions import DecisionValidator
from macp.agents.turn_action import DurableTurnAction
from macp.messaging.context import TaskContext


def build_agent(
    assignment: TaskContext, provider: FakeProvider, validator: DecisionValidator,
) -> Agent:
    """Avoid a role-only registry key and never copy a parent's mutable memory."""
    return Agent(
        name=f"{assignment.profile_id}__{assignment.session_id}",
        description="An isolated one-turn MACP worker.",
        llm=provider, actions=[DurableTurnAction(validator, assignment=assignment)],
        use_long_term_memory=False,
    )
