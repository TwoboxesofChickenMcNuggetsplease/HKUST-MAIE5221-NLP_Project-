"""Host-like inputs for the deterministic Member B contract tests."""

import json
import socket
from contextvars import ContextVar

import pytest

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import RequestIdentity
from macp.agents.decisions import DecisionValidator
from macp.agents.evo_backend import build_agent
from macp.messaging.context import TaskContext, project_context

RESULT = {
    "kind": "report_result", "args": {
        "summary": "Candidate ready; acceptance is pending.",
        "artifact_ids": [], "claimed_outcome": "partial",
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
def turn_factory():
    def make(response=None, *, validator=None, session_id="session_one", provider=None):
        assignment = TaskContext(
            session_id=session_id, objective="Repair the authorized Python fixture.",
            profile_id="coder", profile_version="coder/0.1", input_artifact_ids=(),
        )
        identity = RequestIdentity(
            run_id="run_one", task_id="task_one", attempt_id="attempt_one",
            session_id=session_id, agent_id="agent_one", request_id="request_one",
            generation=1, budget_reservation_id="reservation_one",
        )
        provider = provider or FakeProvider([json.dumps(RESULT) if response is None else response])
        agent = build_agent(assignment, provider, validator or DecisionValidator())
        inputs = {"context": project_context(assignment, {}), "identity": identity}
        return agent, provider, inputs

    return make
