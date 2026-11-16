"""Shared fixtures for additive Week 2 tests; existing tests opt in explicitly."""

import socket
from contextvars import ContextVar

import pytest


@pytest.fixture
def week02_no_network(monkeypatch):
    inside_pair = ContextVar("week02_socketpair", default=False)
    original_connect = socket.socket.connect
    original_pair = socket.socketpair

    def deny(*args, **kwargs):
        raise AssertionError("Week 2 fake verification must not access a network.")

    def guarded_connect(sock, address):
        return original_connect(sock, address) if inside_pair.get() else deny()

    def local_pair(*args, **kwargs):
        token = inside_pair.set(True)
        try:
            return original_pair(*args, **kwargs)
        finally:
            inside_pair.reset(token)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket, "socketpair", local_pair)
    for key in (
        "DEEPSEEK_API_KEY",
        "HKGAI_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def workspace_demo(week02_no_network):
    from types import SimpleNamespace

    from macp.workspace.coder_demo import make_demo_binding
    from macp.workspace.teammates import TeammateRegistry

    registry = TeammateRegistry()
    return SimpleNamespace(registry=registry, binding=make_demo_binding(registry))
