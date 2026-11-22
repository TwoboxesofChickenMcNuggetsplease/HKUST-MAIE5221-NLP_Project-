"""Cooperative cancellation for tool dispatch.

Cancellation in this codebase is *cooperative*: a token is a predicate that
long-running work polls, and the sandbox layer turns it into a container kill.
Nothing here interrupts a Python function that is already executing — that
would require signals or subinterpreters and is out of scope (see
``docs/acceptance/week-03-member-c.md``).

Two rules make the token safe to trust:

* **Fail closed.** A token whose ``is_cancelled`` raises, is missing, or returns
  something whose truth value cannot be computed counts as *cancelled*. A broken
  cancellation adapter must stop work, not silently permit it.
* **Scope, do not pass.** Handlers do not take a token argument. The broker puts
  the current token in a :class:`contextvars.ContextVar` for the duration of one
  handler call, and tools that can use it read :func:`current_token`. That keeps
  every handler signature unchanged and restores the previous token afterwards,
  including for nested dispatch.

A context variable is per-thread context, so a handler that starts its own
worker thread and calls a tool there does **not** inherit the token: that call
sees :class:`NullToken` and cannot be cancelled. Passing the token explicitly to
such a worker is the caller's responsibility; nothing here pretends to reach
into a thread it did not create.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "CancelToken",
    "CancellationToken",
    "NullToken",
    "cancellation_scope",
    "current_token",
    "is_cancelled",
]


@runtime_checkable
class CancellationToken(Protocol):
    """Minimal predicate a caller can supply to stop work."""

    def is_cancelled(self) -> bool:  # pragma: no cover - protocol definition
        ...


class NullToken:
    """A token that is never cancelled.

    Used when the caller supplies nothing, so tools can always call
    :func:`is_cancelled` without a ``None`` check.
    """

    __slots__ = ()

    def is_cancelled(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "NullToken()"


class CancelToken:
    """Thread-safe cancellation flag.

    ``cancel()`` is idempotent and may be called from any thread, including a
    signal handler. Readers only ever observe a monotonic transition from "not
    cancelled" to "cancelled"; there is no reset, so a token cannot be reused
    for a second operation by accident.
    """

    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        """Request cancellation. Safe to call more than once."""

        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def __repr__(self) -> str:
        return f"CancelToken(cancelled={self.is_cancelled()})"


#: Shared immutable fallback. ``NullToken`` has no state, so one instance is safe
#: to share across threads and contexts.
_NULL = NullToken()

_current: ContextVar[Any] = ContextVar("macp_cancellation_token", default=None)


def current_token() -> Any:
    """Return the token for the handler currently executing, if any."""

    token = _current.get()
    return _NULL if token is None else token


def is_cancelled(token: Any) -> bool:
    """Return whether ``token`` requests cancellation, failing closed.

    ``None`` means "no cancellation requested". Anything else is asked for its
    state; if reading that state raises — a broken property, a missing method, a
    ``__bool__`` that fails — the answer is ``True``, because work must not
    continue on the strength of an unreadable stop signal.
    """

    if token is None:
        return False
    try:
        return bool(token.is_cancelled())
    except Exception:  # noqa: BLE001 - an unreadable token must stop work
        return True


@contextmanager
def cancellation_scope(token: Any) -> Iterator[Any]:
    """Install ``token`` as the current token for the duration of the block.

    Restores whatever token was current before, so nested dispatch (a handler
    that calls the broker again) cannot leak its token outwards or overwrite the
    outer one.
    """

    effective = _NULL if token is None else token
    reset: Token[Any] = _current.set(effective)
    try:
        yield effective
    finally:
        _current.reset(reset)
