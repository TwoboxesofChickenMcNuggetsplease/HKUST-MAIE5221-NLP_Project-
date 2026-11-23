"""A bounded socket-to-owner queue. Only the owner thread ever executes storage work."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any


class QueueUnavailable(RuntimeError):
    pass


class OwnerQueue:
    def __init__(self, capacity: int = 32) -> None:
        self.owner = threading.get_ident()
        self._capacity = capacity
        self._lock = threading.Lock()
        self._pending: deque[tuple[Future, Callable[[], Any]]] = deque()
        self._closed = False

    def call(self, action: Callable[[], Any]) -> Any:
        if threading.get_ident() == self.owner:
            return action()
        result: Future = Future()
        with self._lock:
            if self._closed or len(self._pending) >= self._capacity:
                raise QueueUnavailable("The host control queue is unavailable.")
            self._pending.append((result, action))
        return result.result()

    def poll(self) -> None:
        if threading.get_ident() != self.owner:
            raise RuntimeError("Only the host owner may service requests.")
        # Bounded work per pass leaves execution, socket acceptance and deadlines live.
        for _ in range(8):
            with self._lock:
                if not self._pending:
                    return
                future, action = self._pending.popleft()
            try:
                value = action()
            except BaseException as error:
                future.set_exception(error)
                if not isinstance(error, Exception):
                    raise
            else:
                future.set_result(value)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            while self._pending:
                result, _ = self._pending.popleft()
                result.set_exception(QueueUnavailable("The host is shutting down."))
