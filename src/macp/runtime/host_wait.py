"""Cooperative IO waits for a thread-owned host. No polling inside a storage unit."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TypeVar

_T = TypeVar("_T")
_poll: ContextVar[Callable[[], None] | None] = ContextVar("macp_host_poll", default=None)


@contextmanager
def servicing_controls(poll: Callable[[], None] | None) -> Iterator[None]:
    token = _poll.set(poll)
    try:
        yield
    finally:
        _poll.reset(token)


def poll_controls() -> None:
    """Only call at an explicit scheduler boundary outside all transactions."""
    callback = _poll.get()
    if callback is not None:
        callback()


def wait_external(future: Future[_T]) -> _T:
    if _poll.get() is not None:
        while not future.done():
            poll_controls()
            wait((future,), timeout=0.01)
    return future.result()


def external_call(call: Callable[[], _T]) -> _T:
    """Do external work off-thread when serving; direct local embeddings stay synchronous."""
    if _poll.get() is None:
        return call()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="macp-external") as pool:
        return wait_external(pool.submit(call))
