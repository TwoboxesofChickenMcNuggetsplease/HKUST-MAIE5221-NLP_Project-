"""Offline socket guard for deterministic adapter checks."""

import socket
from contextvars import ContextVar

import pytest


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
