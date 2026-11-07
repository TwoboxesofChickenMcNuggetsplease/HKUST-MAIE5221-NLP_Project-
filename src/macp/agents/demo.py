"""Run one offline EvoAgentX turn; this demonstrates no tools or task acceptance."""

import argparse
import asyncio
import json

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import RequestIdentity, TurnFailure
from macp.agents.decisions import DecisionValidator
from macp.agents.evo_backend import build_agent
from macp.messaging.context import TaskContext, project_context


async def run_demo(invalid: bool = False) -> int:
    assignment = TaskContext(
        session_id="session_demo", objective="Summarize the next authorized repair step.",
        profile_id="coder", profile_version="coder/0.1", input_artifact_ids=(),
    )
    identity = RequestIdentity(
        run_id="run_demo", task_id="task_demo", attempt_id="attempt_demo",
        session_id=assignment.session_id, agent_id="agent_demo", request_id="request_demo",
        generation=0, budget_reservation_id="reservation_demo",
    )
    response = {"kind": "report_result", "args": {
        "summary": "Ready for a host-brokered repair task; no tests have been executed.",
        "artifact_ids": [], "claimed_outcome": "partial",
    }}
    if invalid:
        response["grant_id"] = "model_supplied_authority"
    provider = FakeProvider([json.dumps(response)])
    agent = build_agent(assignment, provider, DecisionValidator())
    action = agent.get_action("DurableTurnAction")
    try:
        message = await agent.async_execute(
            action_name=action.name,
            action_input_data={"context": project_context(assignment, {}), "identity": identity},
        )
        result = {"status": "validated", "decision": message.content.model_dump(mode="json")}
        exit_code = 0
    except TurnFailure as exc:
        result = {"status": "rejected", "error_code": exc.code, "issues": exc.issues}
        exit_code = 2
    result.update({
        "request_count": provider.request_count,
        "tool_dispatch_count": 0,
        "task_acceptance": "not_evaluated",
        "request_records": [item.model_dump(mode="json") for item in action.request_records],
    })
    print(json.dumps(result, indent=2))
    return exit_code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--invalid", action="store_true", help="Demonstrate strict rejection.")
    return asyncio.run(run_demo(parser.parse_args().invalid))


if __name__ == "__main__":
    raise SystemExit(main())
