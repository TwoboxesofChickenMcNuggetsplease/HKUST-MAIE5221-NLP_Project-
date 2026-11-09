"""Run one offline EvoAgentX turn; this demonstrates no tools or task acceptance."""

import argparse
import asyncio
import json

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import RequestIdentity, TurnFailure
from macp.agents.decisions import DecisionValidator
from macp.agents.evo_backend import build_agent
from macp.contracts.decisions import DecisionContext, OperationPolicy
from macp.messaging.context import TaskContext, project_context


async def run_demo(invalid: bool = False) -> int:
    assignment = TaskContext(
        session_id="session_00000000000040008000000000000001",
        objective="Summarize the next authorized repair step.",
        profile_id="coder", profile_version="coder_v1", input_artifact_ids=(),
    )
    identity = RequestIdentity(
        run_id="run_00000000000040008000000000000001",
        task_id="task_00000000000040008000000000000001",
        attempt_id="attempt_00000000000040008000000000000001",
        session_id=assignment.session_id,
        agent_id="agent_00000000000040008000000000000001",
        request_id="request_00000000000040008000000000000001",
        generation=0,
        budget_reservation_id="reservation_00000000000040008000000000000001",
    )
    response = {"kind": "report_result", "args": {
        "summary": "Ready for a host-brokered repair task; no tests have been executed.",
        "artifact_ids": [], "check_operation_ids": [], "claimed_outcome": "partial",
        "remaining_issues": [],
    }}
    if invalid:
        response["grant_id"] = "model_supplied_authority"
    provider = FakeProvider([json.dumps(response)])
    policy = OperationPolicy(version="offline_demo_v1", enabled_operations=("report_result",))
    context = DecisionContext(
        policy=policy, run_policy_version=policy.version,
        known_profile_ids=frozenset(), known_reference_ids=frozenset(),
        known_capabilities=frozenset(), tool_argument_models={},
        tool_reference_validators={},
        authorize=lambda decision: decision.kind == "report_result",
    )
    agent = build_agent(assignment, provider, DecisionValidator(context=context))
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
