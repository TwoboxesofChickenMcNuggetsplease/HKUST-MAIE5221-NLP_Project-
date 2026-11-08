"""Host-like inputs for the deterministic Member B contract tests."""

import json
import socket
from contextvars import ContextVar
from uuid import UUID

import pytest

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import RequestIdentity
from macp.agents.decisions import DecisionValidator
from macp.agents.evo_backend import build_agent
from macp.contracts.decisions import DecisionContext, OperationPolicy
from macp.messaging.context import TaskContext, project_context

RESULT = {
    "kind": "report_result", "args": {
        "summary": "Candidate ready; acceptance is pending.",
        "artifact_ids": [], "check_operation_ids": [], "claimed_outcome": "partial",
        "remaining_issues": [],
    },
}


@pytest.fixture
def deny_network(monkeypatch):
    inside_socketpair = ContextVar("inside_socketpair", default=False)
    original_connect, original_pair = socket.socket.connect, socket.socketpair

    def deny(*args, **kwargs):
        raise AssertionError("The fake adapter must not access the network.")

    def guarded_connect(sock, address):
        if inside_socketpair.get():
            return original_connect(sock, address)
        return deny()

    def control_pair(*args, **kwargs):
        # Windows asyncio creates its private control pipe through socketpair.
        # Allow only that internal construction; ordinary loopback is still denied.
        token = inside_socketpair.set(True)
        try:
            return original_pair(*args, **kwargs)
        finally:
            inside_socketpair.reset(token)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "socketpair", control_pair)
    monkeypatch.setattr(socket, "create_connection", deny)
    for key in ("DEEPSEEK_API_KEY", "HKGAI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def decision_validator_factory():
    def make(*, allowed_kinds=("report_result",), **updates):
        policy = OperationPolicy(
            version="offline_test_v1", enabled_operations=tuple(allowed_kinds),
        )
        fields = {
            "policy": policy, "run_policy_version": policy.version,
            "known_profile_ids": frozenset(), "known_reference_ids": frozenset(),
            "known_capabilities": frozenset(), "tool_argument_models": {},
            "tool_reference_validators": {}, "authorize": lambda _: True,
        }
        fields.update(updates)
        return DecisionValidator(context=DecisionContext(**fields))
    return make


@pytest.fixture
def turn_factory(decision_validator_factory):
    def make(response=None, *, validator=None, session_id="session_one", provider=None):
        session_number = int.from_bytes(session_id.encode("utf-8"), "big") % (1 << 128)
        session_id = f"session_{UUID(int=session_number, version=4).hex}"
        assignment = TaskContext(
            session_id=session_id, objective="Repair the authorized Python fixture.",
            profile_id="coder", profile_version="coder_v1", input_artifact_ids=(),
        )
        identity = RequestIdentity(
            run_id="run_00000000000040008000000000000001",
            task_id="task_00000000000040008000000000000001",
            attempt_id="attempt_00000000000040008000000000000001",
            session_id=session_id, agent_id="agent_00000000000040008000000000000001",
            request_id="request_00000000000040008000000000000001",
            generation=1,
            budget_reservation_id="reservation_00000000000040008000000000000001",
        )
        provider = provider or FakeProvider([json.dumps(RESULT) if response is None else response])
        agent = build_agent(assignment, provider, validator or decision_validator_factory())
        inputs = {"context": project_context(assignment, {}), "identity": identity}
        return agent, provider, inputs

    return make
