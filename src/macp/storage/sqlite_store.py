"""Synchronous, single-writer SQLite persistence with transactional replay.

Construct and use the store on one dedicated host writer thread. Transactions
contain only bounded record validation and local SQL: no model, tool, network,
or execution callback is invoked here. Host admission and trusted acceptance
remain engine responsibilities, not consequences of parsing a stored record.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import TypeVar, get_args

from pydantic import TypeAdapter

from macp.contracts.decisions import (
    DecisionContext,
    DecisionKind,
    OperationPolicy,
    TurnDecision,
)
from macp.contracts.domain import (
    AgentSession,
    Artifact,
    Attempt,
    BudgetReservation,
    ChannelCursor,
    ContractModel,
    Grant,
    ModelProposal,
    Run,
    Task,
    Usage,
    UtcDateTime,
)
from macp.contracts.handoff import HandoffResult
from macp.contracts.messages import Message
from macp.contracts.ports import (
    CommitReceipt,
    ConsumptionReceipt,
    DeliveryClaim,
    DomainEvent,
    ExecutionFence,
    ExecutionRequest,
    IntakeReceipt,
    OperationReceipt,
    OutboxItem,
)
from macp.storage.migrations import migrate

_Record = TypeVar("_Record", bound=ContractModel)
_Result = TypeVar("_Result")
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
_WAITING = frozenset(
    {
        "waiting_for_children",
        "waiting_for_message",
        "waiting_for_tool",
        "waiting_for_human",
    }
)
_TRANSITIONS = {
    "queued": {"running", "paused", "cancelling", "failed"},
    "running": {"queued", "validating", "paused", "cancelling", "failed"} | _WAITING,
    **{state: {"queued", "paused", "cancelling", "failed"} for state in _WAITING},
    "validating": {"succeeded", "queued", "failed", "paused", "cancelling"},
    "paused": {"queued", "cancelling", "failed"},
    "cancelling": {"cancelled", "failed"},
    **{state: set() for state in _TERMINAL},
}
_TRANSITIONS["waiting_for_tool"].add("waiting_for_human")
_DECISIONS = TypeAdapter(TurnDecision)
_USAGE_OBSERVATION_FIELDS = frozenset(
    {
        "finished_at",
        "duration_ms",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "actual_cost",
        "currency",
        "error_code",
    }
)


class StoreError(RuntimeError):
    """A failed storage command has no committed partial result."""


class ConflictError(StoreError):
    """An immutable identity was reused for different content."""


class StaleGenerationError(StoreError):
    """The producer no longer owns the task's current execution generation."""


class InvalidTransitionError(StoreError):
    """A task or execution lifecycle transition is not allowed."""


class RevisionConflictError(StoreError):
    """The expected persisted revision does not match."""


def _json(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def canonical_arguments_hash(value: Mapping[str, object] | ModelProposal) -> str:
    """Hash canonical JSON; key order does not change a command fingerprint."""
    document = (
        value.model_dump(mode="json")
        if isinstance(value, ModelProposal)
        else dict(value)
    )

    def check_keys(item: object) -> None:
        if isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise ValueError("Canonical JSON object keys must be strings.")
            for child in item.values():
                check_keys(child)
        elif isinstance(item, (tuple, list)):
            for child in item:
                check_keys(child)

    check_keys(document)
    return hashlib.sha256(_json(document).encode("ascii")).hexdigest()


def _dump(record: ContractModel) -> str:
    return _json(record.model_dump(mode="json"))


def _now() -> datetime:
    return datetime.now(timezone.utc)  # noqa: UP017 - Support Python 3.10.


def _stored_datetime(value: object) -> datetime:
    """Decode only the ISO UTC text written by the host serializer."""
    if not isinstance(value, str) or "T" not in value:
        raise StoreError("A stored timestamp must be explicit ISO datetime text.")
    return TypeAdapter(UtcDateTime).validate_json(_json(value), strict=True)


def _write(method: Callable[..., _Result]) -> Callable[..., _Result]:
    """A caught write failure still invalidates the entire surrounding unit."""

    @wraps(method)
    def guarded(self: SQLiteTransaction, *args: object, **kwargs: object) -> _Result:
        try:
            _ = self._db
            return method(self, *args, **kwargs)
        except BaseException:
            self._failed = True
            raise

    return guarded


class SQLiteStore:
    """One process/thread-owned writer connection for a local database file.

    An OS lock excludes a second store, including another process. The lock file
    is retained on close; unlinking it would permit a competing inode lock.
    Async callers must schedule the entire unit of work on the owner thread.
    """

    def __init__(
        self,
        path: Path,
        *,
        busy_timeout_ms: int = 5000,
        tool_argument_models: Mapping[str, type[ModelProposal]] | None = None,
    ) -> None:
        if type(busy_timeout_ms) is not int or not 1 <= busy_timeout_ms <= 30000:
            raise ValueError("Busy timeout must be an integer from 1 to 30000 ms.")
        if str(path) == ":memory:":
            raise ValueError("Durable storage requires a local database file.")
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread = threading.get_ident()
        self._closed = False
        self._transaction: SQLiteTransaction | None = None
        self._tools = dict(tool_argument_models or {})
        self._lock = None
        self._connection: sqlite3.Connection | None = None
        self._check_thread()
        try:
            self._acquire_lock()
            self._connection = sqlite3.connect(
                self.path,
                isolation_level=None,
                timeout=busy_timeout_ms / 1000,
            )
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
            mode = self._connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            if mode.lower() != "wal":
                raise StoreError("The local database must support WAL mode.")
            self._connection.execute("PRAGMA synchronous = FULL")
            migrate(self._connection)
        except BaseException as exc:
            if self._connection is not None:
                self._connection.close()
            self._release_lock()
            self._closed = True
            if isinstance(exc, sqlite3.Error):
                raise StoreError(
                    "The database schema could not be opened safely."
                ) from exc
            raise

    def _acquire_lock(self) -> None:
        descriptor = os.open(
            str(self.path) + ".writer.lock", os.O_RDWR | os.O_CREAT, 0o600
        )
        self._lock = os.fdopen(descriptor, "r+b", buffering=0)
        if os.fstat(descriptor).st_size == 0:
            self._lock.write(b"\0")
        self._lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._lock.close()
            self._lock = None
            raise StoreError("Another writer owns this database.") from exc

    def _release_lock(self) -> None:
        if self._lock is not None:
            self._lock.close()
            self._lock = None

    def _check_thread(self) -> None:
        if threading.get_ident() != self._thread:
            raise StoreError("Use the store only on its dedicated owner thread.")
        if self._closed:
            raise StoreError("The store is closed.")
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        raise StoreError("A storage unit of work cannot run on an active async loop.")

    @property
    def _db(self) -> sqlite3.Connection:
        self._check_thread()
        if self._connection is None:
            raise StoreError("The connection is unavailable.")
        return self._connection

    def __enter__(self) -> SQLiteStore:  # noqa: PYI034 - Support Python 3.10.
        self._check_thread()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._check_thread()
        if self._transaction is not None:
            raise StoreError("Cannot close a store during a transaction.")
        try:
            self._db.close()
        finally:
            self._release_lock()
            self._closed = True

    @contextmanager
    def transaction(self) -> Iterator[SQLiteTransaction]:
        """Commit one synchronous SQL-only unit, or roll back every staged row."""
        connection = self._db
        if self._transaction is not None:
            raise StoreError("Nested transactions are not supported.")
        transaction = SQLiteTransaction(self)
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._transaction = transaction
            yield transaction
            self._check_thread()
            if transaction._failed:
                raise StoreError("A failed write invalidated this transaction.")
            transaction._validate_graph()
            connection.commit()
        except BaseException as exc:
            connection.rollback()
            if isinstance(exc, sqlite3.Error):
                raise StoreError(
                    "The database rejected the atomic transaction."
                ) from exc
            raise
        finally:
            transaction._active = False
            self._transaction = None

    def _read(
        self, table: str, key: str, identity: str, model: type[_Record]
    ) -> _Record | None:
        row = self._db.execute(
            f"SELECT data FROM {table} WHERE {key} = ?", (identity,)
        ).fetchone()
        return (
            None if row is None else model.model_validate_json(row["data"], strict=True)
        )

    def get_task(self, task_id: str) -> Task | None:
        return self._read("tasks", "task_id", task_id, Task)

    def get_attempt(self, attempt_id: str) -> Attempt | None:
        return self._read("attempts", "attempt_id", attempt_id, Attempt)

    def get_operation(self, operation_id: str) -> OperationReceipt | None:
        return self._read("operations", "operation_id", operation_id, OperationReceipt)

    def _decode_outbox(self, data: str) -> OutboxItem:
        values = json.loads(data)
        if values.get("kind") == "execute":
            payload = values["payload"]
            schema = self._tools.get(payload["tool_name"])
            if schema is None:
                raise StoreError(
                    "A registered argument schema is required to read execution work."
                )
            arguments = schema.model_validate_json(
                _json(payload["arguments"]), strict=True
            )
            # Validate other JSON fields normally, then restore the concrete arguments.
            values["payload"] = self._execution_from_json(payload, arguments)
            if values["claim_expires_at"] is not None:
                values["claim_expires_at"] = _stored_datetime(
                    values["claim_expires_at"]
                )
            return OutboxItem.model_validate(values)
        return OutboxItem.model_validate_json(data, strict=True)

    @staticmethod
    def _execution_from_json(
        payload: dict, arguments: ModelProposal
    ) -> ExecutionRequest:
        values = dict(payload)
        values["identity"] = TypeAdapter(
            ExecutionRequest.model_fields["identity"].annotation
        ).validate_json(_json(values["identity"]), strict=True)
        values["fence"] = ExecutionFence.model_validate_json(
            _json(values["fence"]), strict=True
        )
        values["snapshot"] = TypeAdapter(
            ExecutionRequest.model_fields["snapshot"].annotation
        ).validate_json(_json(values["snapshot"]), strict=True)
        values["deadline_at"] = _stored_datetime(values["deadline_at"])
        values["arguments"] = arguments
        return ExecutionRequest.model_validate(values)

    def list_outbox(self, run_id: str) -> tuple[OutboxItem, ...]:
        rows = self._db.execute(
            "SELECT data FROM outbox WHERE run_id = ? ORDER BY rowid",
            (run_id,),
        )
        return tuple(self._decode_outbox(row["data"]) for row in rows)

    def admit_intake(
        self,
        receipt: IntakeReceipt,
        *,
        run: Run,
        task: Task,
        session: AgentSession,
        grant: Grant,
        source: str,
        external_event_id: str,
    ) -> IntakeReceipt:
        """Create a root graph once; duplicate intake returns its original IDs."""
        if not source.strip() or not external_event_id.strip():
            raise ValueError("Source and external event identity cannot be blank.")
        receipt = IntakeReceipt.model_validate(receipt)
        with self.transaction() as transaction:
            old = transaction.find_intake(
                receipt.project_id, receipt.owner_id, receipt.client_request_id
            )
            ingress = self._db.execute(
                "SELECT project_id, owner_id, client_request_id FROM ingress "
                "WHERE source = ? AND external_event_id = ?",
                (source, external_event_id),
            ).fetchone()
            scope = (receipt.project_id, receipt.owner_id, receipt.client_request_id)
            if ingress is not None and tuple(ingress) != scope:
                raise ConflictError(
                    "An external event cannot be rebound to another intake."
                )
            if old is None:
                if (
                    (
                        receipt.run_id,
                        receipt.root_task_id,
                        receipt.project_id,
                        receipt.owner_id,
                    )
                    != (run.run_id, task.task_id, run.project_id, run.owner_id)
                    or run.root_task_id != task.task_id
                    or task.parent_task_id is not None
                ):
                    raise ConflictError(
                        "Root intake bindings do not match the admitted graph."
                    )
                transaction.put_run(run)
                transaction.put_grant(grant)
                transaction.put_session(session)
                transaction.put_task(task, None, None)
            accepted = transaction.put_intake(receipt)
            if ingress is None:
                self._db.execute(
                    "INSERT INTO ingress VALUES (?, ?, ?, ?, ?)",
                    (source, external_event_id, *scope),
                )
            return accepted

    def commit_command(
        self,
        *,
        task: Task,
        expected_revision: int,
        operation: OperationReceipt,
        event: DomainEvent,
        outbox: tuple[OutboxItem, ...] = (),
        message: Message | None = None,
    ) -> CommitReceipt:
        """Atomically save one command and its task/event/outbox outcome.

        Replaying a committed command returns its receipt without transitioning
        the task or allocating delivery work again. External execution is absent.
        """
        command_hash = hashlib.sha256(
            _json(
                {
                    "task": task.model_dump(mode="json"),
                    "expected_revision": expected_revision,
                    "operation": operation.model_dump(mode="json"),
                    "event": event.model_dump(mode="json"),
                    "outbox": [item.model_dump(mode="json") for item in outbox],
                    "message": None
                    if message is None
                    else message.model_dump(mode="json"),
                }
            ).encode("ascii")
        ).hexdigest()
        with self.transaction() as transaction:
            prior = self._db.execute(
                "SELECT command_hash, data FROM commits WHERE operation_id = ?",
                (operation.identity.operation_id,),
            ).fetchone()
            if prior is not None:
                if prior["command_hash"] != command_hash:
                    raise ConflictError(
                        "A committed command cannot be replayed with different inputs."
                    )
                return CommitReceipt.model_validate_json(prior["data"])
            transaction._fenced(operation.fence, require_active=True)
            if (task.task_id, task.run_id, task.revision) != (
                event.task_id,
                event.run_id,
                event.aggregate_revision,
            ) or (event.attempt_id, event.generation) != (
                operation.fence.attempt_id,
                operation.fence.generation,
            ):
                raise ConflictError(
                    "Command state, event, and execution identity must agree."
                )
            transaction.put_operation(operation)
            transaction.put_task(task, expected_revision, operation.fence)
            transaction.append_event(event)
            if message is not None:
                transaction.put_message(message)
            for item in outbox:
                if (
                    item.event_id != event.event_id
                    or item.operation_id != operation.identity.operation_id
                ):
                    raise ConflictError(
                        "Outbox work must belong to this command and event."
                    )
                transaction.enqueue(item)
            receipt = CommitReceipt(
                operation_id=operation.identity.operation_id,
                task_id=task.task_id,
                revision=task.revision,
                event_ids=(event.event_id,),
                dispatch_ids=tuple(item.dispatch_id for item in outbox),
            )
            self._db.execute(
                "INSERT INTO commits VALUES (?, ?, ?)",
                (receipt.operation_id, command_hash, _dump(receipt)),
            )
            return receipt


class SQLiteTransaction:
    """A callback-free unit of work, invalid outside its owning context."""

    def __init__(self, store: SQLiteStore) -> None:
        self._store = store
        self._active = True
        self._failed = False
        self._changed: dict[str, set[str]] = {}
        self._terminal_transitions: set[tuple[str, int]] = set()

    @property
    def _db(self) -> sqlite3.Connection:
        if not self._active or self._store._transaction is not self:
            raise StoreError("The transaction handle is no longer active.")
        return self._store._db

    def _read(
        self, table: str, key: str, identity: str, model: type[_Record]
    ) -> _Record | None:
        _ = self._db
        return self._store._read(table, key, identity, model)

    def _insert(self, table: str, record: ContractModel, **columns: object) -> None:
        columns["data"] = _dump(record)
        names = ", ".join(columns)
        placeholders = ", ".join("?" for _ in columns)
        self._db.execute(
            f"INSERT INTO {table} ({names}) VALUES ({placeholders})",
            tuple(columns.values()),
        )
        self._changed.setdefault(table, set()).add(str(next(iter(columns.values()))))

    def _update(
        self,
        table: str,
        key: str,
        identity: str,
        record: ContractModel,
        **columns: object,
    ) -> None:
        columns["data"] = _dump(record)
        names = ", ".join(f"{name} = ?" for name in columns)
        self._db.execute(
            f"UPDATE {table} SET {names} WHERE {key} = ?", (*columns.values(), identity)
        )
        self._changed.setdefault(table, set()).add(identity)

    def get_run(self, run_id: str) -> Run | None:
        return self._read("runs", "run_id", run_id, Run)

    def get_task(self, task_id: str) -> Task | None:
        return self._read("tasks", "task_id", task_id, Task)

    def get_attempt(self, attempt_id: str) -> Attempt | None:
        return self._read("attempts", "attempt_id", attempt_id, Attempt)

    def get_session(self, session_id: str) -> AgentSession | None:
        return self._read("sessions", "session_id", session_id, AgentSession)

    def get_grant(self, grant_id: str) -> Grant | None:
        return self._read("grants", "grant_id", grant_id, Grant)

    def get_artifact(self, artifact_id: str) -> Artifact | None:
        return self._read("artifacts", "artifact_id", artifact_id, Artifact)

    def get_handoff(self, handoff_id: str) -> HandoffResult | None:
        return self._read("handoffs", "handoff_id", handoff_id, HandoffResult)

    def get_reservation(self, reservation_id: str) -> BudgetReservation | None:
        return self._read(
            "reservations", "reservation_id", reservation_id, BudgetReservation
        )

    def get_operation(self, operation_id: str) -> OperationReceipt | None:
        return self._read("operations", "operation_id", operation_id, OperationReceipt)

    @staticmethod
    def _required(record: _Record | None) -> _Record:
        if record is None:
            raise ConflictError("A referenced durable record is missing.")
        return record

    @staticmethod
    def _immutable(
        old: ContractModel, new: ContractModel, fields: tuple[str, ...]
    ) -> None:
        if any(getattr(old, name) != getattr(new, name) for name in fields):
            raise ConflictError("An immutable record binding cannot be changed.")

    def _same(self, table: str, key: str, identity: str, record: ContractModel) -> bool:
        row = self._db.execute(
            f"SELECT data FROM {table} WHERE {key} = ?", (identity,)
        ).fetchone()
        if row is None:
            return False
        if row["data"] != _dump(record):
            raise ConflictError(
                "An immutable identity was reused with different content."
            )
        return True

    def _authority(self, task: Task, now: datetime | None = None) -> None:
        now = _now() if now is None else now
        run = self._required(self.get_run(task.run_id))
        if task.state in _TERMINAL | {"paused", "cancelling"} or run.state != "active":
            raise InvalidTransitionError(
                "Paused, cancelling, or terminal work cannot issue effects."
            )
        if run.wall_deadline_at <= now:
            raise InvalidTransitionError("The run deadline has expired.")
        grant = self._required(self.get_grant(task.grant_id))
        visited: set[str] = set()
        while True:
            if grant.grant_id in visited:
                raise ConflictError("Grant ancestry cannot contain a cycle.")
            visited.add(grant.grant_id)
            if grant.revocation_state != "active" or grant.expires_at <= now:
                raise InvalidTransitionError(
                    "The effective grant has expired or been revoked."
                )
            if grant.parent_grant_id is None:
                break
            grant = self._required(self.get_grant(grant.parent_grant_id))

    def _fenced(self, fence: ExecutionFence, *, require_active: bool = False) -> Task:
        fence = ExecutionFence.model_validate(fence)
        task = self._required(self.get_task(fence.task_id))
        attempt = self._required(self.get_attempt(fence.attempt_id))
        if (task.current_generation, task.task_id, task.assignee) != (
            fence.generation,
            attempt.task_id,
            attempt.session_id,
        ) or attempt.generation != fence.generation:
            raise StaleGenerationError(
                "The attempt no longer owns the current task generation."
            )
        if require_active:
            self._authority(task)
            if attempt.state != "running" or attempt.lease_expires_at <= _now():
                raise InvalidTransitionError(
                    "Effects require a running attempt with a live lease."
                )
        return task

    def find_intake(
        self, project_id: str, owner_id: str, client_request_id: str
    ) -> IntakeReceipt | None:
        row = self._db.execute(
            "SELECT data FROM intake WHERE project_id = ? AND owner_id = ? AND client_request_id = ?",
            (project_id, owner_id, client_request_id),
        ).fetchone()
        return None if row is None else IntakeReceipt.model_validate_json(row["data"])

    @_write
    def put_intake(self, receipt: IntakeReceipt) -> IntakeReceipt:
        receipt = IntakeReceipt.model_validate(receipt)
        old = self.find_intake(
            receipt.project_id, receipt.owner_id, receipt.client_request_id
        )
        if old is not None:
            if old.request_hash != receipt.request_hash:
                raise ConflictError(
                    "An intake identity cannot be reused with a different request hash."
                )
            return old
        run = self._required(self.get_run(receipt.run_id))
        if (run.project_id, run.owner_id, run.root_task_id) != (
            receipt.project_id,
            receipt.owner_id,
            receipt.root_task_id,
        ):
            raise ConflictError(
                "The intake must belong to its authenticated run and root task."
            )
        self._insert(
            "intake",
            receipt,
            project_id=receipt.project_id,
            owner_id=receipt.owner_id,
            client_request_id=receipt.client_request_id,
            request_hash=receipt.request_hash,
            run_id=receipt.run_id,
            root_task_id=receipt.root_task_id,
        )
        return receipt

    @_write
    def put_run(self, run: Run) -> None:
        run = Run.model_validate(run)
        old = self.get_run(run.run_id)
        if old is not None:
            self._immutable(
                old, run, tuple(name for name in Run.model_fields if name != "state")
            )
            allowed = {
                "active": {"paused", "cancelling", "succeeded", "failed"},
                "paused": {"active", "cancelling", "failed"},
                "cancelling": {"cancelled", "failed"},
            }
            if run.state != old.state and run.state not in allowed.get(
                old.state, set()
            ):
                raise InvalidTransitionError("The run state transition is invalid.")
            self._update("runs", "run_id", run.run_id, run)
            return
        if run.state != "active":
            raise InvalidTransitionError("A new run must be active.")
        self._insert(
            "runs",
            run,
            run_id=run.run_id,
            project_id=run.project_id,
            owner_id=run.owner_id,
            root_task_id=run.root_task_id,
            root_ledger_id=run.root_ledger_id,
        )

    @_write
    def put_task(
        self, task: Task, expected_revision: int | None, fence: ExecutionFence | None
    ) -> None:
        task = Task.model_validate(task)
        old = self.get_task(task.task_id)
        if old is None:
            if (
                expected_revision is not None
                or fence is not None
                or (task.revision, task.current_generation, task.state)
                != (0, 0, "queued")
            ):
                raise RevisionConflictError(
                    "Creation requires no fence and an initial queued revision."
                )
            self._insert(
                "tasks",
                task,
                task_id=task.task_id,
                run_id=task.run_id,
                parent_task_id=task.parent_task_id,
                assignee=task.assignee,
                grant_id=task.grant_id,
                revision=task.revision,
                current_generation=task.current_generation,
                state=task.state,
            )
        else:
            if (
                type(expected_revision) is not int
                or expected_revision != old.revision
                or task.revision != old.revision + 1
            ):
                raise RevisionConflictError(
                    "The persisted task revision does not match the expected revision."
                )
            if fence is None or fence.task_id != task.task_id:
                raise StaleGenerationError(
                    "Task updates require their current execution fence."
                )
            self._fenced(fence)
            self._immutable(
                old,
                task,
                ("task_id", "run_id", "parent_task_id", "assignee", "grant_id"),
            )
            if old.state in _TERMINAL or (
                task.state != old.state and task.state not in _TRANSITIONS[old.state]
            ):
                raise InvalidTransitionError("The task state transition is invalid.")
            if task.state not in _TERMINAL | {"paused", "cancelling"}:
                self._authority(task)
            if task.current_generation != old.current_generation:
                attempt = self._required(self.get_attempt(fence.attempt_id))
                if (
                    task.current_generation != old.current_generation + 1
                    or attempt.state != "ended"
                    or attempt.active_job_ids
                ):
                    raise StaleGenerationError(
                        "Generation replacement requires observed termination of all old work."
                    )
            self._update(
                "tasks",
                "task_id",
                task.task_id,
                task,
                revision=task.revision,
                current_generation=task.current_generation,
                state=task.state,
            )
            if task.state in _TERMINAL and task.state != old.state:
                self._terminal_transitions.add((task.task_id, task.revision))
            self._db.execute(
                "DELETE FROM task_dependencies WHERE task_id = ?", (task.task_id,)
            )
        self._db.executemany(
            "INSERT INTO task_dependencies VALUES (?, ?)",
            ((task.task_id, dependency) for dependency in task.depends_on),
        )

    @_write
    def put_attempt(self, attempt: Attempt, fence: ExecutionFence) -> None:
        attempt = Attempt.model_validate(attempt)
        fence = ExecutionFence.model_validate(fence)
        task = self._required(self.get_task(attempt.task_id))
        if (fence.task_id, fence.attempt_id, fence.generation) != (
            attempt.task_id,
            attempt.attempt_id,
            attempt.generation,
        ) or task.current_generation != attempt.generation:
            raise StaleGenerationError(
                "Attempt writes require the task's current generation."
            )
        if attempt.session_id != task.assignee:
            raise ConflictError("An attempt must belong to the assigned session.")
        old = self.get_attempt(attempt.attempt_id)
        if old is None:
            self._authority(task)
            if attempt.state == "ended" or attempt.last_durable_turn is not None:
                raise InvalidTransitionError(
                    "A new attempt cannot claim prior durable progress or completion."
                )
            if attempt.state == "running" and attempt.lease_expires_at <= _now():
                raise InvalidTransitionError(
                    "A new running attempt requires an unexpired lease."
                )
            competing = self._db.execute(
                "SELECT 1 FROM attempts WHERE session_id = ? AND state != 'ended'",
                (attempt.session_id,),
            ).fetchone()
            if competing is not None:
                raise ConflictError("A session cannot own competing live attempts.")
            self._insert(
                "attempts",
                attempt,
                attempt_id=attempt.attempt_id,
                task_id=attempt.task_id,
                session_id=attempt.session_id,
                generation=attempt.generation,
                state=attempt.state,
            )
            return
        self._immutable(
            old,
            attempt,
            ("attempt_id", "task_id", "session_id", "generation", "last_durable_turn"),
        )
        allowed = {
            "pending": {"running", "ended"},
            "running": {"ended"},
            "ended": set(),
        }
        if attempt.state != old.state and attempt.state not in allowed[old.state]:
            raise InvalidTransitionError("An attempt cannot move backwards or restart.")
        if old.state == "ended" and attempt != old:
            raise InvalidTransitionError("An ended attempt is immutable.")
        if attempt.state == "ended" and attempt.active_job_ids:
            raise InvalidTransitionError(
                "Termination requires all jobs to be confirmed stopped."
            )
        if (
            old.state == "running"
            and attempt.state == "running"
            and attempt.lease_owner != old.lease_owner
        ):
            raise InvalidTransitionError(
                "A running lease cannot be stolen by another host."
            )
        if attempt.state == "running" and attempt != old:
            self._authority(task)
            if attempt.lease_expires_at <= _now():
                raise InvalidTransitionError(
                    "A running lease update must extend beyond the current time."
                )
        self._update(
            "attempts", "attempt_id", attempt.attempt_id, attempt, state=attempt.state
        )

    @_write
    def put_session(self, session: AgentSession) -> None:
        session = AgentSession.model_validate(session)
        old = self.get_session(session.session_id)
        if old is not None:
            self._immutable(
                old,
                session,
                (
                    "session_id",
                    "agent_id",
                    "profile_id",
                    "profile_version",
                    "run_id",
                    "parent_agent_id",
                    "depth",
                    "grant_id",
                ),
            )
            cursors = {
                cursor.channel_id: cursor.sequence for cursor in session.context_cursor
            }
            if any(
                cursors.get(cursor.channel_id, -1) < cursor.sequence
                for cursor in old.context_cursor
            ):
                raise ConflictError(
                    "A session cursor cannot move backwards or disappear."
                )
            if old.state == "ended" and session != old:
                raise InvalidTransitionError("An ended session cannot be reopened.")
            self._update("sessions", "session_id", session.session_id, session)
            return
        self._insert(
            "sessions",
            session,
            session_id=session.session_id,
            agent_id=session.agent_id,
            run_id=session.run_id,
            grant_id=session.grant_id,
            parent_agent_id=session.parent_agent_id,
        )

    @_write
    def put_grant(self, grant: Grant) -> None:
        grant = Grant.model_validate(grant)
        old = self.get_grant(grant.grant_id)
        if old is not None:
            self._immutable(
                old,
                grant,
                tuple(
                    name
                    for name in Grant.model_fields
                    if name not in {"revocation_state", "revoked_at"}
                ),
            )
            if old.revocation_state == "revoked" and grant != old:
                raise ConflictError(
                    "A revoked grant cannot be reactivated or rewritten."
                )
            self._update("grants", "grant_id", grant.grant_id, grant)
            return
        self._insert(
            "grants",
            grant,
            grant_id=grant.grant_id,
            run_id=grant.run_id,
            parent_grant_id=grant.parent_grant_id,
        )

    @_write
    def record_turn(
        self,
        fence: ExecutionFence,
        turn_index: int,
        decision: TurnDecision,
        input_cursor: tuple[ChannelCursor, ...],
    ) -> None:
        task = self._fenced(fence, require_active=True)
        if type(turn_index) is not int or turn_index < 0:
            raise ValueError("Turn indices must be nonnegative integers.")
        context = DecisionContext(
            policy=OperationPolicy(
                version="storage_v1", enabled_operations=get_args(DecisionKind)
            ),
            run_policy_version="storage_v1",
            known_profile_ids=frozenset(),
            known_reference_ids=frozenset(),
            known_capabilities=frozenset(),
            tool_argument_models=self._store._tools,
            tool_reference_validators={
                name: lambda _arguments, _known: True for name in self._store._tools
            },
            authorize=None,
        )
        # Admission is an engine responsibility; this is structural revalidation only.
        decision = _DECISIONS.validate_json(
            _dump(decision), strict=True, context=context
        )
        cursors = TypeAdapter(tuple[ChannelCursor, ...]).validate_python(
            input_cursor, strict=True
        )
        if len({cursor.channel_id for cursor in cursors}) != len(cursors):
            raise ConflictError("Turn input cursors cannot repeat a channel.")
        data = _dump(decision)
        cursor_data = _json([cursor.model_dump(mode="json") for cursor in cursors])
        old = self._db.execute(
            "SELECT data, cursor FROM turns WHERE attempt_id = ? AND turn_index = ?",
            (fence.attempt_id, turn_index),
        ).fetchone()
        if old is not None:
            if tuple(old) != (data, cursor_data):
                raise ConflictError(
                    "A durable turn cannot be replayed with different inputs."
                )
            return
        attempt = self._required(self.get_attempt(fence.attempt_id))
        expected = (
            0 if attempt.last_durable_turn is None else attempt.last_durable_turn + 1
        )
        if turn_index != expected:
            raise ConflictError("Durable turn indices must advance contiguously.")
        self._db.execute(
            "INSERT INTO turns VALUES (?, ?, ?, ?)",
            (fence.attempt_id, turn_index, data, cursor_data),
        )
        self._update(
            "attempts",
            "attempt_id",
            attempt.attempt_id,
            attempt.model_copy(update={"last_durable_turn": turn_index}),
        )
        session = self._required(self.get_session(task.assignee))
        positions = {cursor.channel_id: cursor for cursor in session.context_cursor}
        for cursor in cursors:
            if (
                cursor.channel_id in positions
                and cursor.sequence < positions[cursor.channel_id].sequence
            ):
                raise ConflictError("Turn cursors cannot replay older session context.")
            positions[cursor.channel_id] = cursor
        self.put_session(
            session.model_copy(update={"context_cursor": tuple(positions.values())})
        )

    @_write
    def put_operation(self, operation: OperationReceipt) -> OperationReceipt:
        operation = OperationReceipt.model_validate(operation)
        identity = operation.identity
        old = self.get_operation(identity.operation_id)
        if old is not None:
            self._immutable(old, operation, ("identity", "fence"))
            if operation == old or (
                operation.state == "pending"
                and operation.job_id is None
                and operation.result is None
            ):
                return old
            if old.state in {"completed", "failed", "cancelled"}:
                raise ConflictError(
                    "A terminal operation observation cannot be rewritten."
                )
            task = self._fenced(operation.fence)
            allowed = {
                "pending": {"running", "completed", "failed", "cancelled", "uncertain"},
                "running": {"completed", "failed", "cancelled", "uncertain"},
                "uncertain": {"completed", "failed", "cancelled"},
            }
            if operation.state not in allowed.get(old.state, set()):
                raise InvalidTransitionError(
                    "An operation result cannot be rewritten or moved backwards."
                )
            if old.job_id is not None and operation.job_id != old.job_id:
                raise ConflictError(
                    "An operation cannot switch its observed execution job."
                )
            if operation.state in {"running", "completed"}:
                self._authority(task)
            self._update("operations", "operation_id", identity.operation_id, operation)
            return operation
        self._fenced(operation.fence, require_active=True)
        turn = self._db.execute(
            "SELECT data FROM turns WHERE attempt_id = ? AND turn_index = ?",
            (identity.attempt_id, identity.turn_index),
        ).fetchone()
        if turn is None or identity.command_index != 0:
            raise ConflictError(
                "An operation must reference the one command in a persisted turn."
            )
        decision = json.loads(turn["data"])
        fingerprint = decision["args"] if decision["kind"] == "call_tool" else decision
        if canonical_arguments_hash(fingerprint) != identity.arguments_hash:
            raise ConflictError(
                "The operation fingerprint differs from its durable decision."
            )
        self._insert(
            "operations",
            operation,
            operation_id=identity.operation_id,
            attempt_id=identity.attempt_id,
            turn_index=identity.turn_index,
            command_index=identity.command_index,
            arguments_hash=identity.arguments_hash,
            task_id=operation.fence.task_id,
            generation=operation.fence.generation,
        )
        return operation

    @_write
    def append_event(self, event: DomainEvent) -> None:
        event = DomainEvent.model_validate(event)
        if self._same("events", "event_id", event.event_id, event):
            return
        task = self._required(self.get_task(event.task_id))
        if task.run_id != event.run_id or task.revision != event.aggregate_revision:
            raise ConflictError(
                "An event must describe the current persisted task revision."
            )
        if event.attempt_id is not None:
            self._fenced(
                ExecutionFence(
                    task_id=event.task_id,
                    attempt_id=event.attempt_id,
                    generation=event.generation,
                )
            )
        self._insert(
            "events",
            event,
            event_id=event.event_id,
            run_id=event.run_id,
            task_id=event.task_id,
            attempt_id=event.attempt_id,
            generation=event.generation,
            aggregate_revision=event.aggregate_revision,
            sequence=event.sequence,
        )

    @_write
    def put_message(self, message: Message) -> None:
        message = Message.model_validate(message)
        if self._same("messages", "message_id", message.message_id, message):
            return
        self._required(self.get_run(message.run_id))
        if (
            message.task_id is not None
            and self._required(self.get_task(message.task_id)).run_id != message.run_id
        ):
            raise ConflictError("A message cannot refer to a task from another run.")
        if message.reply_to is not None:
            parent = self._required(
                self._read("messages", "message_id", message.reply_to, Message)
            )
            if (parent.run_id, parent.channel_id) != (
                message.run_id,
                message.channel_id,
            ):
                raise ConflictError(
                    "A reply must remain in its original run and channel."
                )
        for identity in message.artifact_ids:
            if self._required(self.get_artifact(identity)).run_id != message.run_id:
                raise ConflictError("Message artifacts must belong to the same run.")
        self._insert(
            "messages",
            message,
            message_id=message.message_id,
            run_id=message.run_id,
            task_id=message.task_id,
            channel_id=message.channel_id,
            channel_sequence=message.channel_sequence,
            reply_to=message.reply_to,
        )

    @_write
    def put_artifact(self, artifact: Artifact, fence: ExecutionFence) -> None:
        artifact = Artifact.model_validate(artifact)
        task = self._fenced(fence, require_active=True)
        run = self._required(self.get_run(task.run_id))
        session = self._required(self.get_session(task.assignee))
        if (
            artifact.run_id,
            artifact.project_id,
            artifact.creation_attempt_id,
            artifact.generation,
        ) != (
            run.run_id,
            run.project_id,
            fence.attempt_id,
            fence.generation,
        ) or artifact.owner_id not in {
            run.owner_id,
            session.agent_id,
            session.session_id,
        }:
            raise ConflictError(
                "Artifact ownership and execution scope must match the producer."
            )
        if not self._same("artifacts", "artifact_id", artifact.artifact_id, artifact):
            self._insert(
                "artifacts",
                artifact,
                artifact_id=artifact.artifact_id,
                run_id=artifact.run_id,
                creation_attempt_id=artifact.creation_attempt_id,
                generation=artifact.generation,
            )

    @_write
    def put_handoff(self, handoff: HandoffResult, fence: ExecutionFence) -> None:
        handoff = HandoffResult.model_validate(handoff)
        task = self._fenced(fence)
        self._authority(task)
        attempt = self._required(self.get_attempt(fence.attempt_id))
        if (
            handoff.task_id,
            handoff.attempt_id,
            handoff.generation,
            handoff.run_id,
        ) != (
            fence.task_id,
            fence.attempt_id,
            fence.generation,
            task.run_id,
        ) or attempt.exit_reason != handoff.worker_exit_reason:
            raise ConflictError(
                "A handoff requires matching durable worker exit evidence."
            )
        for reference in handoff.artifact_refs:
            artifact = self._required(self.get_artifact(reference.artifact_id))
            if (
                artifact.run_id,
                artifact.content_hash,
                artifact.creation_attempt_id,
                artifact.generation,
            ) != (
                handoff.run_id,
                reference.content_hash,
                handoff.attempt_id,
                handoff.generation,
            ):
                raise ConflictError(
                    "A handoff artifact hash or producer does not match."
                )
        for check in handoff.checks:
            operation = self._required(self.get_operation(check.operation_id))
            if (
                operation.fence != fence
                or operation.result is None
                or any(
                    getattr(operation.result, name) != getattr(check, name)
                    for name in type(operation.result).model_fields
                )
            ):
                raise ConflictError(
                    "Handoff checks must match durable operation observations."
                )
        if not self._same("handoffs", "handoff_id", handoff.handoff_id, handoff):
            self._insert(
                "handoffs",
                handoff,
                handoff_id=handoff.handoff_id,
                task_id=handoff.task_id,
                attempt_id=handoff.attempt_id,
                generation=handoff.generation,
            )

    @_write
    def enqueue(self, item: OutboxItem) -> None:
        item = OutboxItem.model_validate(item)
        if self._same("outbox", "dispatch_id", item.dispatch_id, item):
            return
        if (
            item.state != "pending"
            or item.claim_owner is not None
            or item.claim_revision
            or item.delivery_attempts
        ):
            raise ConflictError(
                "New outbox work must start pending without a delivery claim."
            )
        operation = self._required(self.get_operation(item.operation_id))
        task = self._fenced(operation.fence)
        event = self._required(
            self._read("events", "event_id", item.event_id, DomainEvent)
        )
        terminal_notification = (
            item.kind != "execute"
            and (task.task_id, task.revision) in self._terminal_transitions
            and event.aggregate_revision == task.revision
            and item.event_id in self._changed.get("events", set())
        )
        if not terminal_notification:
            self._authority(task)
        if (
            item.originating_attempt_id,
            item.generation,
            event.run_id,
            event.task_id,
            event.attempt_id,
            event.generation,
            item.payload.run_id,
        ) != (
            operation.fence.attempt_id,
            operation.fence.generation,
            task.run_id,
            task.task_id,
            operation.fence.attempt_id,
            operation.fence.generation,
            task.run_id,
        ):
            raise ConflictError(
                "Outbox event, payload, and execution scope must agree."
            )
        if isinstance(item.payload, Message):
            message = self._required(
                self._read("messages", "message_id", item.payload.message_id, Message)
            )
            if (
                message != item.payload
                or item.destination_id not in message.recipient_ids
            ):
                raise ConflictError(
                    "Message delivery must match a persisted envelope and recipient."
                )
        elif isinstance(item.payload, HandoffResult):
            if self.get_handoff(item.payload.handoff_id) != item.payload:
                raise ConflictError("Handoff delivery must match a persisted result.")
        else:
            self._fenced(operation.fence, require_active=True)
            if (
                item.payload.identity,
                item.payload.fence,
                item.payload.session_id,
                item.payload.grant_id,
            ) != (operation.identity, operation.fence, task.assignee, task.grant_id):
                raise ConflictError(
                    "Execution delivery must retain the authorized operation bindings."
                )
            schema = self._store._tools.get(item.payload.tool_name)
            if schema is None or type(item.payload.arguments) is not schema:
                raise ConflictError(
                    "Execution delivery requires its exact registered argument schema."
                )
        self._insert(
            "outbox",
            item,
            dispatch_id=item.dispatch_id,
            event_id=item.event_id,
            operation_id=item.operation_id,
            originating_attempt_id=item.originating_attempt_id,
            generation=item.generation,
            run_id=task.run_id,
            destination_id=item.destination_id,
            kind=item.kind,
            state=item.state,
            claim_owner=None,
            claim_expires_at=None,
            claim_revision=0,
        )

    def _outbox(self, dispatch_id: str) -> OutboxItem:
        row = self._db.execute(
            "SELECT data FROM outbox WHERE dispatch_id = ?", (dispatch_id,)
        ).fetchone()
        if row is None:
            raise ConflictError("The dispatch identity does not exist.")
        return self._store._decode_outbox(row["data"])

    def _update_outbox(self, item: OutboxItem) -> None:
        self._update(
            "outbox",
            "dispatch_id",
            item.dispatch_id,
            item,
            state=item.state,
            claim_owner=item.claim_owner,
            claim_expires_at=None
            if item.claim_expires_at is None
            else item.claim_expires_at.isoformat(),
            claim_revision=item.claim_revision,
        )

    @_write
    def claim_delivery(
        self, dispatch_id: str, owner_id: str, now: datetime, expires_at: datetime
    ) -> DeliveryClaim | None:
        now = TypeAdapter(UtcDateTime).validate_python(now, strict=True)
        item = self._outbox(dispatch_id)
        claim = DeliveryClaim(
            dispatch_id=dispatch_id,
            owner_id=owner_id,
            claim_revision=item.claim_revision + 1,
            expires_at=expires_at,
        )
        if expires_at <= now:
            raise ValueError("A delivery claim must expire after the observation time.")
        if item.state in {"delivered", "withdrawn"} or (
            item.state == "claimed" and item.claim_expires_at > now
        ):
            return None
        operation = self._required(self.get_operation(item.operation_id))
        task = self._fenced(operation.fence)
        # Committed notifications remain deliverable after the producer finishes.
        # They grant no execution authority; execution work has a separate gate.
        if isinstance(item.payload, ExecutionRequest):
            self._authority(task, now)
            attempt = self._required(self.get_attempt(operation.fence.attempt_id))
            if attempt.state != "running" or attempt.lease_expires_at <= now:
                raise InvalidTransitionError(
                    "Execution delivery requires a live producer lease."
                )
            if item.payload.deadline_at <= now:
                raise InvalidTransitionError(
                    "The execution delivery deadline has expired."
                )
        if (
            isinstance(item.payload, Message)
            and item.payload.expires_at is not None
            and item.payload.expires_at <= now
        ):
            self._update_outbox(
                item.model_copy(
                    update={
                        "state": "withdrawn",
                        "claim_owner": None,
                        "claim_expires_at": None,
                    }
                )
            )
            return None
        self._update_outbox(
            item.model_copy(
                update={
                    "state": "claimed",
                    "claim_owner": owner_id,
                    "claim_expires_at": expires_at,
                    "claim_revision": claim.claim_revision,
                    "delivery_attempts": item.delivery_attempts + 1,
                }
            )
        )
        return claim

    @_write
    def mark_delivered(self, claim: DeliveryClaim, now: datetime) -> None:
        claim = DeliveryClaim.model_validate(claim)
        now = TypeAdapter(UtcDateTime).validate_python(now, strict=True)
        item = self._outbox(claim.dispatch_id)
        if (
            item.state != "claimed"
            or (item.claim_owner, item.claim_revision, item.claim_expires_at)
            != (claim.owner_id, claim.claim_revision, claim.expires_at)
            or claim.expires_at <= now
        ):
            raise RevisionConflictError(
                "A stale or expired delivery claim cannot acknowledge work."
            )
        operation = self._required(self.get_operation(item.operation_id))
        self._fenced(operation.fence)
        self._update_outbox(
            item.model_copy(
                update={
                    "state": "delivered",
                    "claim_owner": None,
                    "claim_expires_at": None,
                }
            )
        )

    @_write
    def record_consumption(self, receipt: ConsumptionReceipt) -> bool:
        receipt = ConsumptionReceipt.model_validate(receipt)
        if (
            self._db.execute(
                "SELECT 1 FROM consumptions WHERE consumer_id = ? AND message_id = ?",
                (receipt.consumer_id, receipt.message_id),
            ).fetchone()
            is not None
        ):
            return False
        message = self._required(
            self._read("messages", "message_id", receipt.message_id, Message)
        )
        if receipt.consumer_id not in message.recipient_ids:
            raise ConflictError("Only an admitted recipient can consume a message.")
        if message.expires_at is not None and message.expires_at <= receipt.consumed_at:
            raise InvalidTransitionError(
                "An expired message cannot create a new consumption."
            )
        self._insert(
            "consumptions",
            receipt,
            consumer_id=receipt.consumer_id,
            message_id=receipt.message_id,
        )
        return True

    @_write
    def put_reservation(self, reservation: BudgetReservation) -> None:
        reservation = BudgetReservation.model_validate(reservation)
        task = self._required(self.get_task(reservation.task_id))
        run = self._required(self.get_run(reservation.run_id))
        if (
            task.run_id != run.run_id
            or reservation.root_ledger_id != run.root_ledger_id
        ):
            raise ConflictError("Reservations must remain in the task's root ledger.")
        if reservation.parent_reservation_id is not None:
            parent = self._required(
                self.get_reservation(reservation.parent_reservation_id)
            )
            if (
                parent.root_ledger_id != reservation.root_ledger_id
                or parent.run_id != reservation.run_id
            ):
                raise ConflictError(
                    "A reservation parent must already exist in the same root ledger."
                )
        old = self.get_reservation(reservation.reservation_id)
        if old is not None:
            self._immutable(
                old,
                reservation,
                (
                    "reservation_id",
                    "root_ledger_id",
                    "parent_reservation_id",
                    "run_id",
                    "task_id",
                    "attempt_id",
                    "generation",
                    "request_id",
                    "operation_id",
                    "kind",
                    "reserved_maximum",
                    "reserved_cost",
                    "created_at",
                ),
            )
            if old.currency != reservation.currency and not (
                old.currency is None
                and reservation.currency is not None
                and reservation.state in {"settled", "released"}
                and reservation.actual_cost is not None
            ):
                raise ConflictError(
                    "Currency can only be supplied once during monetary reconciliation."
                )
            if (
                old.state in {"settled", "released"}
                and reservation != old
                and not (
                    old.state == "settled"
                    and reservation.state == "released"
                    and old.model_copy(
                        update={
                            "state": "released",
                            "released_at": reservation.released_at,
                        }
                    )
                    == reservation
                )
            ):
                raise ConflictError(
                    "Reconciled charges cannot be rewritten or reopened."
                )
            self._update(
                "reservations",
                "reservation_id",
                reservation.reservation_id,
                reservation,
            )
        else:
            self._authority(task)
            if (
                reservation.parent_reservation_id is not None
                and parent.state != "reserved"
            ):
                raise ConflictError(
                    "A new child hold requires an unreconciled parent allocation."
                )
            if reservation.state != "reserved":
                raise InvalidTransitionError("New budget holds must start reserved.")
            if any(
                value is not None
                for value in (
                    reservation.actual_model_calls,
                    reservation.actual_tokens,
                    reservation.actual_cost,
                    reservation.reconciled_at,
                    reservation.released_at,
                )
            ):
                raise ConflictError(
                    "A new hold cannot contain unobserved charges or reconciliation."
                )
            for name in ("request_id", "operation_id"):
                value = getattr(reservation, name)
                if (
                    value is not None
                    and self._db.execute(
                        f"SELECT 1 FROM reservations WHERE {name} = ?",
                        (value,),
                    ).fetchone()
                    is not None
                ):
                    raise ConflictError(
                        "One request or operation cannot be allocated twice."
                    )
            if reservation.attempt_id is not None:
                self._fenced(
                    ExecutionFence(
                        task_id=task.task_id,
                        attempt_id=reservation.attempt_id,
                        generation=reservation.generation,
                    ),
                    require_active=True,
                )
            self._insert(
                "reservations",
                reservation,
                reservation_id=reservation.reservation_id,
                root_ledger_id=reservation.root_ledger_id,
                parent_reservation_id=reservation.parent_reservation_id,
                run_id=reservation.run_id,
                task_id=reservation.task_id,
                attempt_id=reservation.attempt_id,
                operation_id=reservation.operation_id,
                request_id=reservation.request_id,
            )
        if reservation.operation_id is not None:
            operation = self._required(self.get_operation(reservation.operation_id))
            if (
                operation.fence.task_id,
                operation.fence.attempt_id,
                operation.fence.generation,
            ) != (reservation.task_id, reservation.attempt_id, reservation.generation):
                raise ConflictError(
                    "An operation reservation must retain its execution fence."
                )
        if reservation.kind == "model_request" and reservation.state in {
            "settled",
            "released",
        }:
            observations = [
                Usage.model_validate_json(row["data"])
                for row in self._db.execute(
                    "SELECT data FROM usage WHERE reservation_id = ?",
                    (reservation.reservation_id,),
                )
            ]
            if not observations or any(
                item.total_tokens is None for item in observations
            ):
                raise ConflictError(
                    "Unknown request usage must retain its reservation hold."
                )
            if reservation.actual_model_calls != len(
                observations
            ) or reservation.actual_tokens != sum(
                item.total_tokens for item in observations
            ):
                raise ConflictError(
                    "Reconciled charges must equal all observed request attempts."
                )
            self._validate_cost_total(reservation, observations)

    @staticmethod
    def _validate_cost_total(
        reservation: BudgetReservation,
        observations: Sequence[Usage | BudgetReservation],
    ) -> None:
        """Reconcile complete same-currency charges without inventing unknown costs."""
        observed_costs = [
            item.actual_cost for item in observations if item.actual_cost is not None
        ]
        if len(observed_costs) != len(observations):
            if (
                reservation.actual_cost is not None
                or reservation.reserved_cost is not None
            ):
                raise ConflictError(
                    "Unknown monetary usage cannot become a measured total or release a cost hold."
                )
            return
        currencies = {item.currency for item in observations}
        if (
            len(currencies) != 1
            or reservation.currency not in currencies
            or reservation.actual_cost != sum(observed_costs)
        ):
            raise ConflictError(
                "Reconciled monetary charges must match every observation in one currency."
            )

    @_write
    def record_usage(self, usage: Usage) -> None:
        """Insert or supplement a complete observation snapshot without reattribution.

        Known fields and estimate provenance are immutable. Only previously null
        observations and unavailable usage provenance may advance before the hold
        is reconciled. Replays keep the first usage ID and never add a second row.
        """
        usage = Usage.model_validate(usage)
        by_id = self._read("usage", "usage_id", usage.usage_id, Usage)
        old = self._db.execute(
            "SELECT data FROM usage WHERE request_id = ? AND request_attempt_index = ?",
            (usage.request_id, usage.request_attempt_index),
        ).fetchone()
        previous = None if old is None else Usage.model_validate_json(old["data"])
        if by_id is not None and (
            previous is None or by_id.usage_id != previous.usage_id
        ):
            raise ConflictError(
                "A usage identity cannot be rebound to another request."
            )
        if previous is not None:
            self._immutable(
                previous,
                usage,
                tuple(
                    name
                    for name in Usage.model_fields
                    if name
                    not in _USAGE_OBSERVATION_FIELDS | {"usage_id", "usage_source"}
                ),
            )
            if any(
                getattr(previous, name) is not None
                and getattr(usage, name) != getattr(previous, name)
                for name in _USAGE_OBSERVATION_FIELDS
            ):
                raise ConflictError(
                    "Known usage observations cannot be changed or downgraded to null."
                )
            if (
                previous.usage_source != "unavailable"
                and usage.usage_source != previous.usage_source
            ):
                raise ConflictError("Observed usage provenance cannot be rewritten.")
            usage = usage.model_copy(update={"usage_id": previous.usage_id})
            if usage == previous:
                return
        reservation = self._required(self.get_reservation(usage.reservation_id))
        attempt = self._required(self.get_attempt(usage.attempt_id))
        session = self._required(self.get_session(usage.session_id))
        run = self._required(self.get_run(usage.run_id))
        if (
            reservation.run_id,
            reservation.task_id,
            reservation.attempt_id,
            reservation.generation,
            reservation.request_id,
            attempt.session_id,
            attempt.generation,
            session.agent_id,
            run.provider,
        ) != (
            usage.run_id,
            usage.task_id,
            usage.attempt_id,
            usage.generation,
            usage.request_id,
            usage.session_id,
            usage.generation,
            usage.agent_id,
            usage.provider,
        ) or reservation.state not in {"reserved", "uncertain"}:
            raise ConflictError(
                "Usage must retain the original request hold and producer scope."
            )
        # Late observed usage is accounting, not a new old-generation execution effect.
        if previous is not None:
            self._update("usage", "usage_id", previous.usage_id, usage)
            return
        self._insert(
            "usage",
            usage,
            usage_id=usage.usage_id,
            request_id=usage.request_id,
            request_attempt_index=usage.request_attempt_index,
            run_id=usage.run_id,
            attempt_id=usage.attempt_id,
            reservation_id=usage.reservation_id,
        )

    def _validate_graph(self) -> None:
        """Validate changed records after deferred initial graph construction."""
        for identity in self._changed.get("runs", ()):
            run = self._required(self.get_run(identity))
            task = self._required(self.get_task(run.root_task_id))
            if task.run_id != run.run_id or task.parent_task_id is not None:
                raise ConflictError("A run must reference its own root task.")
        for identity in self._changed.get("grants", ()):
            grant = self._required(self.get_grant(identity))
            run = self._required(self.get_run(grant.run_id))
            if (grant.project_id, grant.policy_version) != (
                run.project_id,
                run.policy_version,
            ):
                raise ConflictError(
                    "A grant must retain the run's project and pinned policy."
                )
            visited = {grant.grant_id}
            child = grant
            while child.parent_grant_id is not None:
                parent = self._required(self.get_grant(child.parent_grant_id))
                if parent.grant_id in visited:
                    raise ConflictError("Grant ancestry cannot contain a cycle.")
                visited.add(parent.grant_id)
                if (
                    parent.run_id != child.run_id
                    or child.expires_at > parent.expires_at
                    or child.issuer_id != parent.subject_id
                ):
                    raise ConflictError(
                        "A child grant cannot expand its parent scope or expiry."
                    )
                for name in (
                    "tool_capabilities",
                    "readable_resources",
                    "writable_resources",
                    "permitted_channels",
                ):
                    if not set(getattr(child, name)).issubset(
                        getattr(parent.delegable_subset, name)
                    ):
                        raise ConflictError(
                            "Child permissions cannot exceed the parent's delegable subset."
                        )
                child = parent
        for identity in self._changed.get("sessions", ()):
            session = self._required(self.get_session(identity))
            grant = self._required(self.get_grant(session.grant_id))
            if grant.run_id != session.run_id or grant.subject_id not in {
                session.agent_id,
                session.session_id,
            }:
                raise ConflictError("A session must bind its own effective grant.")
            if session.parent_agent_id is not None:
                parent = self._required(
                    self._read(
                        "sessions", "agent_id", session.parent_agent_id, AgentSession
                    )
                )
                if parent.run_id != session.run_id or session.depth != parent.depth + 1:
                    raise ConflictError(
                        "Session ancestry must remain within one run and advance depth by one."
                    )
        for identity in self._changed.get("tasks", ()):
            task = self._required(self.get_task(identity))
            session = self._required(self.get_session(task.assignee))
            if (session.run_id, session.grant_id) != (task.run_id, task.grant_id):
                raise ConflictError("Task, session, and grant bindings must agree.")
            if task.parent_task_id is not None:
                parent = self._required(self.get_task(task.parent_task_id))
                if parent.run_id != task.run_id:
                    raise ConflictError("Task ownership must remain in the same run.")
                visited = {task.task_id}
                while True:
                    if parent.task_id in visited:
                        raise ConflictError("Task ownership cannot contain a cycle.")
                    visited.add(parent.task_id)
                    if parent.parent_task_id is None:
                        break
                    parent = self._required(self.get_task(parent.parent_task_id))
            self._validate_dependencies(task)
        reservation_ids = set(self._changed.get("reservations", ()))
        for identity in tuple(reservation_ids):
            reservation = self._required(self.get_reservation(identity))
            visited = {identity}
            while reservation.parent_reservation_id is not None:
                parent_id = reservation.parent_reservation_id
                if parent_id in visited:
                    raise ConflictError("Reservation ancestry cannot contain a cycle.")
                visited.add(parent_id)
                reservation_ids.add(parent_id)
                reservation = self._required(self.get_reservation(parent_id))
        for identity in reservation_ids:
            reservation = self._required(self.get_reservation(identity))
            run = self._required(self.get_run(reservation.run_id))
            limit = run.budget
            if reservation.parent_reservation_id is not None:
                parent = self._required(
                    self.get_reservation(reservation.parent_reservation_id)
                )
                if (
                    parent.root_ledger_id != reservation.root_ledger_id
                    or parent.kind != "child_allocation"
                    or (
                        parent.state != "reserved"
                        and reservation.state in {"reserved", "uncertain"}
                    )
                ):
                    raise ConflictError(
                        "A nested reservation requires a live allocation in the same root ledger."
                    )
                if reservation.run_id != parent.run_id:
                    raise ConflictError(
                        "Nested reservations cannot cross run boundaries."
                    )
                limit = parent.reserved_maximum
                visited = {reservation.reservation_id}
                while True:
                    if parent.reservation_id in visited:
                        raise ConflictError(
                            "Reservation ancestry cannot contain a cycle."
                        )
                    visited.add(parent.reservation_id)
                    if (
                        reservation.state in {"settled", "released"}
                        and reservation.actual_cost is None
                        and parent.reserved_cost is not None
                    ):
                        raise ConflictError(
                            "Unknown child costs must remain open while an ancestor holds monetary capacity."
                        )
                    if parent.parent_reservation_id is None:
                        break
                    parent = self._required(
                        self.get_reservation(parent.parent_reservation_id)
                    )
            peers = [
                BudgetReservation.model_validate_json(row["data"])
                for row in self._db.execute(
                    "SELECT data FROM reservations WHERE root_ledger_id = ? AND parent_reservation_id IS ?",
                    (reservation.root_ledger_id, reservation.parent_reservation_id),
                )
            ]
            calls = sum(
                item.reserved_maximum.max_model_calls
                if item.state in {"reserved", "uncertain"}
                else item.actual_model_calls
                for item in peers
            )
            tokens = sum(
                item.reserved_maximum.max_tokens
                if item.state in {"reserved", "uncertain"}
                else item.actual_tokens
                for item in peers
            )
            if calls > limit.max_model_calls or tokens > limit.max_tokens:
                raise ConflictError(
                    "The root-ledger allocation would exceed available capacity."
                )
            if reservation.state in {"settled", "released"}:
                children = [
                    BudgetReservation.model_validate_json(row["data"])
                    for row in self._db.execute(
                        "SELECT data FROM reservations WHERE parent_reservation_id = ?",
                        (identity,),
                    )
                ]
                if any(child.state in {"reserved", "uncertain"} for child in children):
                    raise ConflictError(
                        "An allocation with unknown child usage cannot release its hold."
                    )
                if (children or reservation.kind == "child_allocation") and (
                    reservation.actual_model_calls
                    != sum(child.actual_model_calls for child in children)
                    or reservation.actual_tokens
                    != sum(child.actual_tokens for child in children)
                ):
                    raise ConflictError(
                        "Allocation settlement must retain every child charge."
                    )
                if children:
                    self._validate_cost_total(reservation, children)
                elif reservation.kind == "child_allocation" and (
                    reservation.actual_cost not in (None, 0)
                    or (
                        reservation.reserved_cost is not None
                        and reservation.actual_cost is None
                    )
                ):
                    raise ConflictError(
                        "An unused allocation has no monetary charge; a cost hold requires known zero."
                    )

    def _validate_dependencies(self, task: Task) -> None:
        visiting: set[str] = set()
        complete: set[str] = set()

        def visit(task_id: str) -> None:
            if task_id in visiting:
                raise ConflictError("Task dependencies cannot contain a cycle.")
            if task_id in complete:
                return
            dependency = self._required(self.get_task(task_id))
            if dependency.run_id != task.run_id:
                raise ConflictError(
                    "Task dependencies must remain within the same run."
                )
            visiting.add(task_id)
            for next_id in dependency.depends_on:
                visit(next_id)
            visiting.remove(task_id)
            complete.add(task_id)

        visit(task.task_id)
