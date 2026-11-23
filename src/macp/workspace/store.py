"""Additive collaboration storage, with short SQL-only write transactions.

The host owns a v1 SQLiteStore lock and invokes both stores on its owner thread.
Each transaction here commits independently from v1 admission. The durable
command and stable intake key bridge that gap; no private v1 connection is used.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from macp.contracts.domain import ContractModel
from macp.workspace.models import (
    Assignment,
    CancelWorkItem,
    Channel,
    ClaimWorkItem,
    ExecutionBinding,
    Member,
    PostMessage,
    ProjectionReceipt,
    StartWorkItem,
    SubmitWorkItem,
    TeamAgent,
    Thread,
    WorkItem,
    Workspace,
    WorkspaceCommand,
    WorkspaceEvent,
    WorkspaceMessage,
    WorkspaceSetup,
    WorkspaceStartCommand,
    utc_now,
)
from macp.workspace.resume_control import (
    BOUNDARY_SCHEMA,
    RESUME_SCHEMA,
    ResumeStoreMixin,
)
from macp.workspace.review_control import (
    CONTROL_SCHEMA,
    TERMINAL_ROOT,
    ReviewControlMixin,
    RootState,
)
from macp.workspace.stage_store import STAGE_SCHEMA, StageStoreMixin


class WorkspaceError(RuntimeError):
    """Safe error text for local API clients."""


class WorkspaceAuthorizationError(WorkspaceError):
    pass


class WorkspaceConflictError(WorkspaceError):
    pass


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def canonical_hash(value: object) -> str:
    if isinstance(value, ContractModel):
        value = value.model_dump(mode="json")
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


_SCHEMA = (
    "CREATE TABLE collab_schema_migrations (version INTEGER PRIMARY KEY, sha256 TEXT NOT NULL)",
    "CREATE TABLE collab_workspaces (id TEXT PRIMARY KEY, data TEXT NOT NULL)",
    "CREATE TABLE collab_members (id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE collab_credentials (digest TEXT PRIMARY KEY, member_id TEXT NOT NULL REFERENCES collab_members(id))",
    "CREATE TABLE collab_teammates (id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE collab_channels (id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE collab_threads (id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE collab_thread_members (thread_id TEXT NOT NULL REFERENCES collab_threads(id), member_id TEXT NOT NULL REFERENCES collab_members(id), since_sequence INTEGER NOT NULL, enabled INTEGER NOT NULL, PRIMARY KEY(thread_id,member_id))",
    "CREATE TABLE collab_messages (id TEXT PRIMARY KEY, thread_id TEXT NOT NULL REFERENCES collab_threads(id), sequence INTEGER NOT NULL UNIQUE, data TEXT NOT NULL)",
    "CREATE TABLE collab_work_items (id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, thread_id TEXT NOT NULL REFERENCES collab_threads(id), source_id TEXT NOT NULL UNIQUE REFERENCES collab_messages(id), data TEXT NOT NULL)",
    "CREATE TABLE collab_assignments (id TEXT PRIMARY KEY, work_item_id TEXT NOT NULL UNIQUE REFERENCES collab_work_items(id), data TEXT NOT NULL)",
    "CREATE TABLE collab_commands (id TEXT PRIMARY KEY, work_item_id TEXT NOT NULL UNIQUE REFERENCES collab_work_items(id), state TEXT NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE collab_bindings (id TEXT PRIMARY KEY, work_item_id TEXT NOT NULL UNIQUE REFERENCES collab_work_items(id), command_id TEXT NOT NULL UNIQUE REFERENCES collab_commands(id), run_id TEXT NOT NULL UNIQUE, task_id TEXT NOT NULL UNIQUE, session_id TEXT NOT NULL UNIQUE, agent_id TEXT NOT NULL UNIQUE, grant_id TEXT NOT NULL UNIQUE, data TEXT NOT NULL)",
    "CREATE TABLE collab_requests (workspace_id TEXT NOT NULL, actor_id TEXT NOT NULL, request_key TEXT NOT NULL, payload_hash TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(workspace_id,actor_id,request_key))",
    "CREATE TABLE collab_events (sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, workspace_id TEXT NOT NULL, thread_id TEXT NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE collab_projection_receipts (binding_id TEXT NOT NULL REFERENCES collab_bindings(id), source_id TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(binding_id,source_id,kind))",
)
_SCHEMA_HASH = canonical_hash(_SCHEMA)
_START_SCHEMA = (
    "CREATE TABLE collab_start_commands (id TEXT PRIMARY KEY, work_item_id TEXT NOT NULL UNIQUE REFERENCES collab_work_items(id), state TEXT NOT NULL, data TEXT NOT NULL)",
)
_START_SCHEMA_HASH = canonical_hash(_START_SCHEMA)


class WorkspaceStore(ReviewControlMixin, ResumeStoreMixin, StageStoreMixin):
    def __init__(self, path: Path) -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread = threading.get_ident()
        self._in_transaction = False
        self._closed = False
        self._connection = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=FULL")
        try:
            with self._write():
                exists = self._connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_schema_migrations'"
                ).fetchone()
                if not exists:
                    for statement in _SCHEMA:
                        self._connection.execute(statement)
                    self._connection.execute(
                        "INSERT INTO collab_schema_migrations VALUES (1,?)",
                        (_SCHEMA_HASH,),
                    )
                versions = [tuple(row) for row in self._connection.execute(
                    "SELECT version,sha256 FROM collab_schema_migrations ORDER BY version"
                ).fetchall()]
                if versions == [(1, _SCHEMA_HASH)]:
                    for statement in _START_SCHEMA:
                        self._connection.execute(statement)
                    self._connection.execute(
                        "INSERT INTO collab_schema_migrations VALUES (2,?)",
                        (_START_SCHEMA_HASH,),
                    )
                elif not self._valid_migrations(versions):
                    raise WorkspaceConflictError("Unrecognized collaboration schema.")
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _week3_migrations() -> tuple[tuple[int, tuple[str, ...]], ...]:
        return ((3, CONTROL_SCHEMA), (4, RESUME_SCHEMA), (5, BOUNDARY_SCHEMA), (6, STAGE_SCHEMA))

    @classmethod
    def _valid_migrations(cls, actual: list[tuple[int, str]]) -> bool:
        ledger = [(1, _SCHEMA_HASH), (2, _START_SCHEMA_HASH)]
        ledger.extend((v, canonical_hash(sql)) for v, sql in cls._week3_migrations())
        return len(actual) >= 2 and actual == ledger[:len(actual)]

    def enable_week3(self) -> None:
        """Upgrade a Week 2 DB at its first Week 3 mutation; never touch v1.

        Existing Week 2 hosts/read-only views can still open an unmodified
        v2 store. Migrations and their integrity records commit together and
        serialize competing openers; a future or edited ledger fails closed.
        """
        with self._write():
            versions = [tuple(row) for row in self._connection.execute(
                "SELECT version,sha256 FROM collab_schema_migrations ORDER BY version"
            )]
            if not self._valid_migrations(versions):
                raise WorkspaceConflictError("Unrecognized collaboration schema.")
            for version, statements in self._week3_migrations():
                if version > versions[-1][0]:
                    for statement in statements:
                        self._connection.execute(statement)
                    self._connection.execute(
                        "INSERT INTO collab_schema_migrations VALUES (?,?)",
                        (version, canonical_hash(statements)),
                    )

    def _check(self) -> None:
        if self._closed or threading.get_ident() != self._thread:
            raise WorkspaceError(
                "Use the open workspace store on its host owner thread."
            )
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        raise WorkspaceError(
            "Storage work must be outside the asynchronous model loop."
        )

    @contextmanager
    def _write(self):
        self._check()
        if self._in_transaction:
            raise WorkspaceError("Nested collaboration transactions are not supported.")
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            self._in_transaction = True
            yield
            self._connection.commit()
        except BaseException as exc:
            self._connection.rollback()
            if isinstance(exc, sqlite3.IntegrityError):
                raise WorkspaceConflictError(
                    "The collaboration mutation conflicts."
                ) from exc
            raise
        finally:
            self._in_transaction = False

    def close(self) -> None:
        if not self._closed:
            self._check()
            self._connection.close()
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def _get(self, table: str, identity: str, model):
        self._check()
        row = self._connection.execute(
            f"SELECT data FROM collab_{table} WHERE id=?", (identity,)
        ).fetchone()
        return None if row is None else model.model_validate_json(row["data"])

    def _insert(self, table: str, identity: str, record, **columns) -> None:
        names = ("id", *columns, "data")
        placeholders = ",".join("?" for _ in names)
        self._connection.execute(
            f"INSERT INTO collab_{table} ({','.join(names)}) VALUES ({placeholders})",
            (identity, *columns.values(), record.model_dump_json()),
        )

    def _update(self, table: str, identity: str, record, **columns) -> None:
        assignments = ",".join(f"{name}=?" for name in (*columns, "data"))
        self._connection.execute(
            f"UPDATE collab_{table} SET {assignments} WHERE id=?",
            (*columns.values(), record.model_dump_json(), identity),
        )

    def workspace(self, identity: str) -> Workspace | None:
        return self._get("workspaces", identity, Workspace)

    def member(self, workspace_id: str, user_id: str) -> Member | None:
        member = self._get("members", user_id, Member)
        return (
            member
            if member is not None and member.workspace_id == workspace_id
            else None
        )

    def teammate(self, identity: str) -> TeamAgent | None:
        return self._get("teammates", identity, TeamAgent)

    def thread(self, identity: str) -> Thread | None:
        return self._get("threads", identity, Thread)

    def message(self, identity: str) -> WorkspaceMessage | None:
        return self._get("messages", identity, WorkspaceMessage)

    def work_item(self, identity: str) -> WorkItem | None:
        return self._get("work_items", identity, WorkItem)

    def command(self, identity: str) -> WorkspaceCommand | None:
        return self._get("commands", identity, WorkspaceCommand)

    def start_command(self, identity: str) -> WorkspaceStartCommand | None:
        return self._get("start_commands", identity, WorkspaceStartCommand)

    def start_for_item(self, work_item_id: str) -> WorkspaceStartCommand | None:
        self._check()
        row = self._connection.execute(
            "SELECT data FROM collab_start_commands WHERE work_item_id=?", (work_item_id,)
        ).fetchone()
        return WorkspaceStartCommand.model_validate_json(row[0]) if row else None

    def reconcile_starts(self) -> int:
        """A prior host's dispatched request is uncertain, never a retry ticket."""
        self._check()
        commands = tuple(
            WorkspaceStartCommand.model_validate_json(row[0])
            for row in self._connection.execute(
                "SELECT data FROM collab_start_commands WHERE state='dispatched'"
            )
        )
        for command in commands:
            self.finish_start(
                command.command_id, state="uncertain", model_requests=None,
                decision_kind=None, error_code="dispatch_outcome_unknown",
            )
        return len(commands)

    def command_for_item(self, work_item_id: str) -> WorkspaceCommand | None:
        self._check()
        row = self._connection.execute(
            "SELECT data FROM collab_commands WHERE work_item_id=?", (work_item_id,)
        ).fetchone()
        return None if row is None else WorkspaceCommand.model_validate_json(row[0])

    def bindings(self, work_item_id: str) -> tuple[ExecutionBinding, ...]:
        self._check()
        return tuple(
            ExecutionBinding.model_validate_json(row[0])
            for row in self._connection.execute(
                "SELECT data FROM collab_bindings WHERE work_item_id=?", (work_item_id,)
            )
        )

    def deadline_candidates(self, now: datetime) -> tuple[ExecutionBinding, ...]:
        """Prefilter due bindings in the shared database without loading run graphs."""
        self._check()
        rows = self._connection.execute(
            """SELECT binding.data FROM collab_bindings AS binding
               JOIN runs AS run ON run.run_id = binding.run_id
               WHERE json_extract(run.data, '$.state') = 'active'
                 AND julianday(json_extract(run.data, '$.wall_deadline_at')) <= julianday(?)""",
            (now.isoformat(),),
        )
        # RuntimeController still checks the exact deadline and all live state.
        return tuple(ExecutionBinding.model_validate_json(row[0]) for row in rows)

    def pending_commands(self) -> tuple[WorkspaceCommand, ...]:
        self._check()
        return tuple(
            WorkspaceCommand.model_validate_json(row[0])
            for row in self._connection.execute(
                "SELECT data FROM collab_commands WHERE state='pending' ORDER BY rowid"
            )
        )

    def all_commands(self) -> tuple[WorkspaceCommand, ...]:
        self._check()
        return tuple(
            WorkspaceCommand.model_validate_json(row[0])
            for row in self._connection.execute(
                "SELECT data FROM collab_commands ORDER BY rowid"
            )
        )

    def _member(self, member: Member) -> Member:
        current = self.member(member.workspace_id, member.user_id)
        if current is None or not current.enabled:
            raise WorkspaceAuthorizationError("Workspace membership is required.")
        return current

    def _thread_access(
        self, member: Member, thread_id: str, sequence: int | None = None
    ) -> Thread:
        current = self._member(member)
        thread = self.thread(thread_id)
        membership = self._connection.execute(
            "SELECT since_sequence,enabled FROM collab_thread_members WHERE thread_id=? AND member_id=?",
            (thread_id, current.user_id),
        ).fetchone()
        if (
            thread is None
            or thread.workspace_id != current.workspace_id
            or membership is None
            or not membership["enabled"]
            or (sequence is not None and sequence < membership["since_sequence"])
        ):
            raise WorkspaceAuthorizationError("Current thread access is required.")
        return thread

    def _workspace_access(self, member: Member, workspace_id: str) -> None:
        if self._member(member).workspace_id != workspace_id:
            raise WorkspaceAuthorizationError("Workspace access denied.")

    def _all(self, table: str, workspace_id: str, model) -> tuple:
        return tuple(
            model.model_validate_json(row[0])
            for row in self._connection.execute(
                f"SELECT data FROM collab_{table} WHERE workspace_id=? ORDER BY rowid",
                (workspace_id,),
            )
        )

    def bootstrap(self) -> WorkspaceSetup:
        """Provision exactly two humans; raw tokens are returned only once."""
        with self._write():
            row = self._connection.execute(
                "SELECT data FROM collab_workspaces"
            ).fetchone()
            if row is not None:
                return self._setup(Workspace.model_validate_json(row[0]))
            workspace = Workspace(
                workspace_id=new_id("workspace"),
                project_id=new_id("project"),
                name="Local repair workspace",
            )
            self._insert("workspaces", workspace.workspace_id, workspace)
            members, tokens = [], {}
            for name, role in (("Alice", "owner"), ("Bob", "member")):
                member = Member(
                    workspace_id=workspace.workspace_id,
                    user_id=new_id("user"),
                    display_name=name,
                    role=role,
                )
                self._insert(
                    "members",
                    member.user_id,
                    member,
                    workspace_id=workspace.workspace_id,
                )
                token = secrets.token_urlsafe(32)
                self._connection.execute(
                    "INSERT INTO collab_credentials VALUES (?,?)",
                    (hashlib.sha256(token.encode()).hexdigest(), member.user_id),
                )
                members.append(member)
                tokens[member.user_id] = token
            for role in ("coder", "reviewer"):
                teammate = TeamAgent(
                    workspace_id=workspace.workspace_id,
                    teammate_id=f"teammate_{role}",
                    name=role.title(),
                    role=role,
                    profile_id=f"{role}_v1",
                    profile_version=f"{role}_v1",
                )
                self._insert(
                    "teammates",
                    teammate.teammate_id,
                    teammate,
                    workspace_id=workspace.workspace_id,
                )
            channel = Channel(
                workspace_id=workspace.workspace_id,
                channel_id=new_id("wchannel"),
                name="development",
            )
            self._insert(
                "channels",
                channel.channel_id,
                channel,
                workspace_id=workspace.workspace_id,
            )
            thread = self._new_thread(
                workspace.workspace_id,
                channel.channel_id,
                "Repair discussion",
                tuple(member.user_id for member in members),
            )
            return WorkspaceSetup(
                workspace=workspace,
                channel=channel,
                thread=thread,
                members=tuple(members),
                tokens=tokens,
            )

    def _setup(self, workspace: Workspace) -> WorkspaceSetup:
        return WorkspaceSetup(
            workspace=workspace,
            channel=self._all("channels", workspace.workspace_id, Channel)[0],
            thread=self._all("threads", workspace.workspace_id, Thread)[0],
            members=self._all("members", workspace.workspace_id, Member),
        )

    def describe(self, member: Member) -> WorkspaceSetup:
        current = self._member(member)
        setup = self._setup(self.workspace(current.workspace_id))
        self._thread_access(current, setup.thread.thread_id)
        return setup

    def authenticate(self, token: str) -> Member:
        self._check()
        if not isinstance(token, str) or not 32 <= len(token) <= 256:
            raise WorkspaceAuthorizationError("Authentication required.")
        row = self._connection.execute(
            "SELECT m.data FROM collab_credentials c JOIN collab_members m ON m.id=c.member_id WHERE c.digest=?",
            (hashlib.sha256(token.encode()).hexdigest(),),
        ).fetchone()
        if row is None:
            raise WorkspaceAuthorizationError("Authentication required.")
        return self._member(Member.model_validate_json(row[0]))

    def _new_thread(
        self,
        workspace_id: str,
        channel_id: str,
        title: str,
        member_ids: tuple[str, ...],
    ) -> Thread:
        thread = Thread(
            workspace_id=workspace_id,
            channel_id=channel_id,
            thread_id=new_id("thread"),
            title=title,
        )
        self._insert("threads", thread.thread_id, thread, workspace_id=workspace_id)
        for user_id in set(member_ids):
            member = self.member(workspace_id, user_id)
            if member is None or not member.enabled:
                raise WorkspaceAuthorizationError("Unknown thread member.")
            self._connection.execute(
                "INSERT INTO collab_thread_members VALUES (?,?,0,1)",
                (thread.thread_id, user_id),
            )
        return thread

    def create_thread(
        self, member: Member, title: str, member_ids: tuple[str, ...] = ()
    ) -> Thread:
        with self._write():
            current = self._member(member)
            channel = self._all("channels", current.workspace_id, Channel)[0]
            return self._new_thread(
                current.workspace_id,
                channel.channel_id,
                title,
                (current.user_id, *member_ids),
            )

    def set_member_enabled(self, actor: Member, user_id: str, enabled: bool) -> Member:
        with self._write():
            current = self._member(actor)
            target = self.member(current.workspace_id, user_id)
            if current.role != "owner" or target is None:
                raise WorkspaceAuthorizationError(
                    "Only the workspace owner can change membership."
                )
            updated = target.model_copy(
                update={"enabled": enabled, "revision": target.revision + 1}
            )
            self._update("members", user_id, updated)
            return updated

    def set_thread_member(
        self, actor: Member, thread_id: str, user_id: str, enabled: bool
    ) -> None:
        with self._write():
            current = self._member(actor)
            self._thread_access(current, thread_id)
            if (
                current.role != "owner"
                or self.member(current.workspace_id, user_id) is None
                or type(enabled) is not bool
            ):
                raise WorkspaceAuthorizationError(
                    "Only the workspace owner can change thread membership."
                )
            floor = self._connection.execute(
                "SELECT COALESCE(MAX(sequence),0)+1 FROM collab_events"
            ).fetchone()[0]
            self._connection.execute(
                "INSERT INTO collab_thread_members VALUES (?,?,?,?) ON CONFLICT(thread_id,member_id) DO UPDATE SET since_sequence=excluded.since_sequence,enabled=excluded.enabled",
                (thread_id, user_id, floor, int(enabled)),
            )

    def _replay(self, actor: Member, request, kind: str, model):
        payload = request.model_dump(mode="json")
        if isinstance(request, SubmitWorkItem) and request.predecessor_id is None:
            # Preserve the hash of already admitted Week 2 submissions on replay.
            payload.pop("predecessor_id", None)
        digest = canonical_hash({"kind": kind, "request": payload})
        row = self._connection.execute(
            "SELECT payload_hash,result FROM collab_requests WHERE workspace_id=? AND actor_id=? AND request_key=?",
            (actor.workspace_id, actor.user_id, request.idempotency_key),
        ).fetchone()
        if row is None:
            return digest, None
        if row["payload_hash"] != digest:
            raise WorkspaceConflictError(
                "An idempotency key cannot be reused with different input."
            )
        return digest, model.model_validate_json(row["result"])

    def _remember(self, actor: Member, request, digest: str, result) -> None:
        self._connection.execute(
            "INSERT INTO collab_requests VALUES (?,?,?,?,?)",
            (
                actor.workspace_id,
                actor.user_id,
                request.idempotency_key,
                digest,
                result.model_dump_json(),
            ),
        )

    def _event(
        self, thread: Thread, kind: str, payload: dict, work_item_id: str | None = None
    ) -> WorkspaceEvent:
        event_id = new_id("wevent")
        cursor = self._connection.execute(
            "INSERT INTO collab_events (id,workspace_id,thread_id,data) VALUES (?,?,?,'')",
            (event_id, thread.workspace_id, thread.thread_id),
        )
        event = WorkspaceEvent(
            event_id=event_id,
            workspace_id=thread.workspace_id,
            thread_id=thread.thread_id,
            work_item_id=work_item_id,
            sequence=cursor.lastrowid,
            kind=kind,
            created_at=utc_now(),
            payload=payload,
        )
        self._connection.execute(
            "UPDATE collab_events SET data=? WHERE id=?",
            (event.model_dump_json(), event_id),
        )
        return event

    def post(self, member: Member, request: PostMessage) -> WorkspaceMessage:
        request = PostMessage.model_validate(request)
        with self._write():
            current = self._member(member)
            thread = self._thread_access(current, request.thread_id)
            if not request.body.strip() or len(set(request.mentions)) != len(
                request.mentions
            ):
                raise ValueError("Message body and mentions are invalid.")
            for mention in request.mentions:
                teammate = self.teammate(mention)
                if (
                    teammate is None
                    or teammate.workspace_id != current.workspace_id
                    or not teammate.enabled
                ):
                    raise WorkspaceAuthorizationError(
                        "Mention is outside this workspace."
                    )
            if request.reply_to:
                reply = self.message(request.reply_to)
                if reply is None or reply.thread_id != thread.thread_id:
                    raise WorkspaceAuthorizationError("Reply target is unavailable.")
                self._thread_access(current, reply.thread_id, reply.sequence)
            digest, previous = self._replay(current, request, "post", WorkspaceMessage)
            if previous is not None:
                self._thread_access(current, previous.thread_id, previous.sequence)
                return previous
            message_id = new_id("wmsg")
            event = self._event(thread, "message_posted", {"message_id": message_id})
            message = WorkspaceMessage(
                workspace_id=current.workspace_id,
                thread_id=thread.thread_id,
                message_id=message_id,
                sender_id=current.user_id,
                body=request.body,
                sequence=event.sequence,
                created_at=event.created_at,
                reply_to=request.reply_to,
                mentions=request.mentions,
            )
            self._insert(
                "messages",
                message_id,
                message,
                thread_id=thread.thread_id,
                sequence=message.sequence,
            )
            self._remember(current, request, digest, message)
            return message

    def _visible_message(self, member: Member, identity: str) -> WorkspaceMessage:
        message = self.message(identity)
        if message is None:
            raise WorkspaceAuthorizationError("Source message is unavailable.")
        self._thread_access(member, message.thread_id, message.sequence)
        return message

    def submit(
        self, member: Member, request: SubmitWorkItem, *, root_state: RootState | None = None
    ) -> WorkItem:
        request = SubmitWorkItem.model_validate(request)
        terminal = None
        if request.predecessor_id is not None:
            predecessor = self.get_item(member, request.predecessor_id)
            terminal = self._root_for_control(member, predecessor, root_state)
        with self._write():
            current = self._member(member)
            source = self._visible_message(current, request.source_message_id)
            teammate = self.teammate(request.teammate_id)
            if (
                teammate is None
                or teammate.workspace_id != current.workspace_id
                or not teammate.enabled
                or teammate.role != "coder"
            ):
                raise WorkspaceAuthorizationError(
                    "Week 2 admits only the configured Coder."
                )
            if not request.objective.strip() or any(
                not item.strip() for item in request.acceptance_criteria
            ):
                raise ValueError("Objective and acceptance criteria cannot be blank.")
            digest, previous = self._replay(current, request, "submit", WorkItem)
            if previous is not None:
                return previous
            if request.predecessor_id is not None:
                predecessor = self.get_item(current, request.predecessor_id)
                if predecessor.thread_id != source.thread_id:
                    raise WorkspaceAuthorizationError("A successor must remain in its source thread.")
                if (
                    predecessor.cleanup_status in {"pending", "blocked"}
                    or (predecessor.cancel_requested and predecessor.cleanup_status != "acknowledged")
                    or (
                        terminal not in TERMINAL_ROOT and predecessor.root_state not in TERMINAL_ROOT
                        and not (predecessor.cancel_requested and predecessor.cleanup_status == "acknowledged")
                    )
                ):
                    raise WorkspaceConflictError("A successor requires terminal work and settled cleanup.")
            item = WorkItem(
                workspace_id=current.workspace_id,
                work_item_id=new_id("workitem"),
                thread_id=source.thread_id,
                source_message_id=source.message_id,
                teammate_id=teammate.teammate_id,
                objective=request.objective,
                acceptance_criteria=request.acceptance_criteria,
                predecessor_id=request.predecessor_id,
            )
            self._insert(
                "work_items",
                item.work_item_id,
                item,
                workspace_id=item.workspace_id,
                thread_id=item.thread_id,
                source_id=item.source_message_id,
            )
            self._event(
                self.thread(item.thread_id),
                "work_item_submitted",
                {"revision": item.revision, **({"predecessor_id": item.predecessor_id} if item.predecessor_id else {})},
                item.work_item_id,
            )
            self._remember(current, request, digest, item)
            return item

    def get_item(self, member: Member, identity: str) -> WorkItem:
        self._member(member)
        item = self.work_item(identity)
        if item is None:
            raise WorkspaceAuthorizationError("Work item is unavailable.")
        self._visible_message(member, item.source_message_id)
        return item

    def claim(self, member: Member, request: ClaimWorkItem) -> WorkspaceCommand:
        request = ClaimWorkItem.model_validate(request)
        with self._write():
            current = self._member(member)
            item = self.get_item(current, request.work_item_id)
            digest, previous = self._replay(current, request, "claim", WorkspaceCommand)
            if previous is not None:
                return self.command(previous.command_id)
            if (
                item.revision != request.expected_revision
                or item.owner_id is not None
                or item.cancel_requested
                or item.delivery_state != "todo"
            ):
                raise WorkspaceConflictError(
                    "Work item has already changed or been claimed."
                )
            teammate = self.teammate(item.teammate_id)
            if teammate is None or not teammate.enabled:
                raise WorkspaceAuthorizationError("Teammate is disabled.")
            now = utc_now()
            command = WorkspaceCommand(
                command_id=new_id("wcmd"),
                workspace_id=item.workspace_id,
                work_item_id=item.work_item_id,
                actor_id=current.user_id,
                idempotency_key=request.idempotency_key,
                payload_hash=digest,
                intake_key=new_id("intake"),
                expected_revision=item.revision,
                claim_revision=1,
                input_revision=item.input_revision,
                budget=request.budget,
                deadline_at=now + timedelta(seconds=request.deadline_seconds),
                created_at=now,
            )
            claimed = item.model_copy(
                update={
                    "revision": item.revision + 1,
                    "claim_revision": 1,
                    "owner_id": current.user_id,
                    "delivery_state": "in_progress",
                    "stage": "coder",
                    "waiting_reason": "binding_pending",
                }
            )
            assignment = Assignment(
                assignment_id=new_id("assignment"),
                workspace_id=item.workspace_id,
                work_item_id=item.work_item_id,
                owner_id=current.user_id,
                teammate_id=item.teammate_id,
                claim_revision=1,
                input_revision=item.input_revision,
                created_at=now,
            )
            self._update("work_items", item.work_item_id, claimed)
            self._insert(
                "assignments",
                assignment.assignment_id,
                assignment,
                work_item_id=item.work_item_id,
            )
            self._insert(
                "commands",
                command.command_id,
                command,
                work_item_id=item.work_item_id,
                state=command.state,
            )
            self._event(
                self.thread(item.thread_id),
                "work_item_claimed",
                {
                    "owner_id": current.user_id,
                    "claim_revision": 1,
                    "input_revision": item.input_revision,
                },
                item.work_item_id,
            )
            self._remember(current, request, digest, command)
            return command

    def authorize_command(
        self, command_id: str, *, for_dispatch: bool = True, input_revision: int | None = None
    ) -> bool:
        command = self.command(command_id)
        if (
            command is None
            or command.state not in {"pending", "applied", "reconciled"}
            or (for_dispatch and command.deadline_at <= utc_now())
        ):
            return False
        actor = self.member(command.workspace_id, command.actor_id)
        try:
            if actor is None:
                return False
            item = self.get_item(actor, command.work_item_id)
        except WorkspaceAuthorizationError:
            return False
        teammate = self.teammate(item.teammate_id)
        return bool(
            teammate is not None
            and teammate.enabled
            and teammate.workspace_id == command.workspace_id
            and not item.cancel_requested
            and item.owner_id == command.actor_id
            and item.claim_revision == command.claim_revision
            and item.input_revision == (command.input_revision if input_revision is None else input_revision)
            and (
                item.input_revision == command.input_revision
                or (item.input_revision > command.input_revision and command.state != "pending"
                    and bool(self.bindings(item.work_item_id)))
            )
            and item.delivery_state in {"in_progress", "in_review"}
        )

    def authorize_input(self, command_id: str, *, for_dispatch: bool = True, input_revision: int | None = None) -> bool:
        """Preserve the original host authorization hook on unchanged intakes.

        Hosts can narrow the v2 hook at dispatch time (e.g. revoke a prepared
        request). Never bypass that hook or retry a newer input as the old one.
        """
        if input_revision is None:
            return self.authorize_command(command_id, for_dispatch=for_dispatch)
        cmd = self.command(command_id)
        if cmd is None:
            return False
        if input_revision == cmd.input_revision:
            return self.authorize_command(command_id, for_dispatch=for_dispatch)
        try:
            return self.authorize_command(command_id, for_dispatch=for_dispatch, input_revision=input_revision)
        except TypeError:
            # An older host hook does not vouch for an input it cannot identify.
            return False

    def bind(self, command_id: str, binding: ExecutionBinding) -> ExecutionBinding:
        binding = ExecutionBinding.model_validate(binding)
        with self._write():
            command = self.command(command_id)
            if command is None or not self.authorize_command(command_id):
                raise WorkspaceAuthorizationError(
                    "Execution binding is no longer authorized."
                )
            item = self.work_item(command.work_item_id)
            if (
                binding.command_id,
                binding.workspace_id,
                binding.work_item_id,
                binding.teammate_id,
                binding.claim_revision,
                binding.input_revision,
                binding.intake_key,
            ) != (
                command.command_id,
                command.workspace_id,
                item.work_item_id,
                item.teammate_id,
                command.claim_revision,
                command.input_revision,
                command.intake_key,
            ):
                raise WorkspaceConflictError(
                    "Execution binding does not match the claimed command."
                )
            previous = self.bindings(item.work_item_id)
            if previous:
                if previous[0] != binding:
                    raise WorkspaceConflictError("An execution binding is immutable.")
                return previous[0]
            self._insert(
                "bindings",
                binding.binding_id,
                binding,
                work_item_id=item.work_item_id,
                command_id=command_id,
                run_id=binding.run_id,
                task_id=binding.task_id,
                session_id=binding.session_id,
                agent_id=binding.agent_id,
                grant_id=binding.grant_id,
            )
            applied = command.model_copy(update={"state": "applied"})
            self._update("commands", command_id, applied, state=applied.state)
            queued = item.model_copy(update={
                "revision": item.revision + 1,
                "execution_outcome": "queued",
                "waiting_reason": "explicit_start_required",
            })
            self._update("work_items", item.work_item_id, queued)
            self._event(
                self.thread(item.thread_id),
                "execution_bound",
                {
                    "binding_id": binding.binding_id,
                    "run_id": binding.run_id,
                    "task_id": binding.task_id,
                    "revision": queued.revision,
                    "execution_outcome": "queued",
                    "waiting_reason": "explicit_start_required",
                },
                item.work_item_id,
            )
            return binding

    def begin_start(
        self, member: Member, request: StartWorkItem
    ) -> tuple[WorkspaceStartCommand, bool]:
        """Commit one dispatch intent before a provider call, never inside it."""
        request = StartWorkItem.model_validate(request)
        with self._write():
            current = self._member(member)
            item = self.get_item(current, request.work_item_id)
            if item.owner_id != current.user_id:
                raise WorkspaceAuthorizationError("Only the current claimant can start work.")
            digest, previous = self._replay(current, request, "start", WorkspaceStartCommand)
            if previous is not None:
                return self.start_command(previous.command_id), False
            if self.start_for_item(item.work_item_id) is not None:
                raise WorkspaceConflictError("A work item has only one explicit start.")
            command = self.command_for_item(item.work_item_id)
            if command is None or not self.authorize_input(command.command_id, input_revision=item.input_revision):
                raise WorkspaceAuthorizationError("The claimed work is no longer runnable.")
            if (
                item.revision != request.expected_revision
                or not self.bindings(item.work_item_id)
                or item.execution_outcome != "queued"
            ):
                raise WorkspaceConflictError("The queued work item changed before start.")
            start = WorkspaceStartCommand(
                command_id=new_id("wcmd"), workspace_id=item.workspace_id,
                work_item_id=item.work_item_id, actor_id=current.user_id,
                idempotency_key=request.idempotency_key, payload_hash=digest,
                expected_revision=request.expected_revision,
                claim_revision=item.claim_revision, input_revision=item.input_revision,
                created_at=utc_now(),
            )
            self._insert(
                "start_commands", start.command_id, start,
                work_item_id=start.work_item_id, state=start.state,
            )
            pending = item.model_copy(update={
                "revision": item.revision + 1, "waiting_reason": "dispatch_pending",
            })
            self._update("work_items", item.work_item_id, pending)
            self._event(self.thread(item.thread_id), "execution_start_requested", {
                "command_id": start.command_id, "revision": pending.revision,
                "claim_revision": item.claim_revision, "input_revision": item.input_revision,
            }, item.work_item_id)
            self._remember(current, request, digest, start)
            return start, True

    def finish_start(
        self, command_id: str, *, state: str,
        model_requests: int | None, decision_kind: str | None, error_code: str | None,
    ) -> WorkspaceStartCommand:
        """Host observation only; raw model output is not an API dispatch input."""
        with self._write():
            start = self.start_command(command_id)
            if start is None:
                raise WorkspaceConflictError("The start command is unavailable.")
            observed = start.model_copy(update={
                "state": state, "model_requests": model_requests,
                "decision_kind": decision_kind, "error_code": error_code,
            })
            if start.state != "dispatched":
                if start != observed:
                    raise WorkspaceConflictError("The start observation is immutable.")
                return start
            self._update("start_commands", command_id, observed, state=observed.state)
            item = self.work_item(start.work_item_id)
            self._event(self.thread(item.thread_id), "execution_start_observed", {
                "command_id": command_id, "state": observed.state,
                "model_requests": model_requests, "decision_kind": decision_kind,
                "error_code": error_code,
            }, item.work_item_id)
            if (state == "uncertain" and not item.cancel_requested
                and not (item.waiting_reason or "").startswith("input_superseded_")):
                self._update("work_items", item.work_item_id, item.model_copy(update={
                    "revision": item.revision + 1, "stage": "blocked",
                    "waiting_reason": "dispatch_outcome_unknown",
                }))
            return observed

    def cancel(self, member: Member, request: CancelWorkItem) -> WorkItem:
        request = CancelWorkItem.model_validate(request)
        with self._write():
            current = self._member(member)
            item = self.get_item(current, request.work_item_id)
            if current.role != "owner" and item.owner_id not in (None, current.user_id):
                raise WorkspaceAuthorizationError(
                    "Only the claimant or workspace owner can cancel."
                )
            digest, previous = self._replay(current, request, "cancel", WorkItem)
            if previous is not None:
                return self.work_item(item.work_item_id)
            if item.revision != request.expected_revision or item.cancel_requested or item.delivery_accepted:
                raise WorkspaceConflictError("Work item changed before cancellation.")
            cancelled = item.model_copy(
                update={
                    "revision": item.revision + 1,
                    "cancel_requested": True,
                    "stage": "blocked",
                    "waiting_reason": "cancellation_pending",
                    "cleanup_status": "pending",
                }
            )
            self._update("work_items", item.work_item_id, cancelled)
            row = self._connection.execute(
                "SELECT data FROM collab_commands WHERE work_item_id=?",
                (item.work_item_id,),
            ).fetchone()
            if row is not None:
                command = WorkspaceCommand.model_validate_json(row[0]).model_copy(
                    update={"state": "cancelled"}
                )
                self._update(
                    "commands", command.command_id, command, state=command.state
                )
            self._event(
                self.thread(item.thread_id),
                "cancel_requested",
                {"reason": request.reason, "cleanup_status": "pending"},
                item.work_item_id,
            )
            self._remember(current, request, digest, cancelled)
            return cancelled

    def acknowledge_cleanup(
        self,
        work_item_id: str,
        *,
        run_id: str | None,
        execution_outcome: str = "cancelled",
    ) -> WorkItem:
        """Host-only receipt after observing v1 cancellation and zero live jobs.

        This API is not exposed as a client control. Merely asking for cancel is
        insufficient; the bridge is responsible for checking the runtime graph.
        """
        with self._write():
            if execution_outcome not in {"cancelled", "failed", "succeeded"}:
                raise WorkspaceConflictError(
                    "Cleanup requires an observed terminal outcome."
                )
            item = self.work_item(work_item_id)
            bindings = self.bindings(work_item_id)
            if item is None or not item.cancel_requested:
                raise WorkspaceConflictError(
                    "Cleanup requires a recorded cancellation."
                )
            if (bindings and bindings[0].run_id != run_id) or (
                not bindings and run_id is not None
            ):
                raise WorkspaceConflictError(
                    "Cleanup run does not match the execution binding."
                )
            if item.cleanup_status == "acknowledged":
                return item
            updated = item.model_copy(
                update={
                    "revision": item.revision + 1,
                    "cleanup_status": "acknowledged",
                    "delivery_state": "closed",
                    "execution_outcome": execution_outcome,
                    "root_state": execution_outcome,
                    "waiting_reason": None,
                }
            )
            self._update("work_items", work_item_id, updated)
            self._event(
                self.thread(item.thread_id),
                "cleanup_acknowledged",
                {"run_id": run_id, "cleanup_status": "acknowledged"},
                work_item_id,
            )
            return updated

    def project(
        self,
        binding: ExecutionBinding,
        event_id: str,
        kind: str,
        payload: dict,
        *,
        execution_outcome: str | None = None,
        waiting_reason: str | None = None,
        cleanup_status: str | None = None,
        root_stage_complete: bool = False,
        source_input_revision: int | None = None,
        stage: str | None = None,
        delivery_state: str | None = None,
    ) -> bool:
        """Project only host-committed observations, never a worker completion claim.

        The caller supplies its own durable event/outbox references because v1
        has no public generic event reader. Arbitrary historical scans are deferred.
        """
        from macp.workspace.host_notes import public_note_event

        fingerprint = {
            "outcome": execution_outcome,
            "waiting_reason": waiting_reason,
            "cleanup_status": cleanup_status,
            **({"root_stage_complete": True} if root_stage_complete else {}),
            **({"source_input_revision": source_input_revision} if source_input_revision is not None else {}),
            **({"stage": stage} if stage is not None else {}),
            **({"delivery_state": delivery_state} if delivery_state is not None else {}),
        }
        with self._write():
            existing = self.bindings(binding.work_item_id)
            if existing != (binding,) or not self.authorize_input(
                binding.command_id, for_dispatch=False,
                input_revision=binding.input_revision if source_input_revision is None else source_input_revision,
            ):
                raise WorkspaceAuthorizationError(
                    "Projection is cancelled or outside current authority."
                )
            raw = payload
            payload = public_note_event(self, binding.work_item_id, kind, raw, source_id=event_id)
            digest = canonical_hash({**fingerprint, "payload": payload})
            row = self._connection.execute(
                "SELECT data FROM collab_projection_receipts WHERE binding_id=? AND source_id=? AND kind=?",
                (binding.binding_id, event_id, kind),
            ).fetchone()
            if row is not None:
                stored = ProjectionReceipt.model_validate_json(row[0]).payload_hash
                # Older versions hashed and persisted the exact raw owner-only
                # message. Recognize its immutable replay; the shared reader
                # masks that old row without changing events, receipts or cursors.
                if stored != digest and not (
                    raw is not payload and stored == canonical_hash({**fingerprint, "payload": raw})
                ):
                    raise WorkspaceConflictError(
                        "A source event cannot change its projection."
                    )
                return False
            item = self.work_item(binding.work_item_id)
            update = {"revision": item.revision + 1}
            if stage is not None:
                if stage not in {"coder", "reviewer", "rework_coder", "rework_reviewer", "complete", "blocked"}:
                    raise WorkspaceConflictError("Unknown collaboration stage.")
                update["stage"] = stage
            if delivery_state is not None:
                if delivery_state not in {"in_progress", "in_review"}:
                    raise WorkspaceConflictError("A runtime projection cannot accept or close a delivery.")
                update["delivery_state"] = delivery_state
            if kind == "runtime_state" and payload.get("run_state") is not None:
                update["root_state"] = payload["run_state"]
            if any(
                value is not None
                for value in (execution_outcome, waiting_reason, cleanup_status)
            ):
                update["waiting_reason"] = waiting_reason
            if execution_outcome is not None:
                update["execution_outcome"] = execution_outcome
            if cleanup_status is not None:
                update["cleanup_status"] = cleanup_status
            if waiting_reason is not None:
                update["stage"] = "blocked"
            if root_stage_complete:
                if execution_outcome != "succeeded" or waiting_reason is not None:
                    raise WorkspaceConflictError("Only a successful root check can complete the execution stage.")
                update["stage"] = "complete"  # Delivery remains in progress pending human acceptance.
            updated = item.model_copy(update=update)
            self._update("work_items", item.work_item_id, updated)
            event = self._event(
                self.thread(item.thread_id), kind, payload, item.work_item_id
            )
            receipt = ProjectionReceipt(
                binding_id=binding.binding_id,
                source_event_id=event_id,
                projection_kind=kind,
                payload_hash=digest,
                event_id=event.event_id,
            )
            self._connection.execute(
                "INSERT INTO collab_projection_receipts VALUES (?,?,?,?)",
                (binding.binding_id, event_id, kind, receipt.model_dump_json()),
            )
            return True

    def roster(self, member: Member, workspace_id: str) -> tuple[TeamAgent, ...]:
        self._workspace_access(member, workspace_id)
        return self._all("teammates", workspace_id, TeamAgent)

    def list_items(self, member: Member, workspace_id: str) -> tuple[WorkItem, ...]:
        self._workspace_access(member, workspace_id)
        visible = []
        for item in self._all("work_items", workspace_id, WorkItem):
            try:
                self.get_item(member, item.work_item_id)
            except WorkspaceAuthorizationError:
                continue
            visible.append(item)
        return tuple(visible)

    @staticmethod
    def _bounds(after: int, limit: int) -> None:
        if (
            type(after) is not int
            or after < 0
            or type(limit) is not int
            or not 1 <= limit <= 100
        ):
            raise ValueError(
                "Polling requires a nonnegative cursor and a limit of 1..100."
            )

    def list_messages(
        self, member: Member, thread_id: str, after: int = 0, limit: int = 100
    ) -> tuple[WorkspaceMessage, ...]:
        self._bounds(after, limit)
        self._thread_access(member, thread_id)
        floor = self._connection.execute(
            "SELECT since_sequence FROM collab_thread_members WHERE thread_id=? AND member_id=?",
            (thread_id, member.user_id),
        ).fetchone()[0]
        return tuple(
            WorkspaceMessage.model_validate_json(row[0])
            for row in self._connection.execute(
                "SELECT data FROM collab_messages WHERE thread_id=? AND sequence>? AND sequence>=? ORDER BY sequence LIMIT ?",
                (thread_id, after, floor, limit),
            )
        )

    def list_events(
        self, member: Member, workspace_id: str, after: int = 0, limit: int = 100
    ) -> dict:
        from macp.workspace.host_notes import public_note_event

        self._bounds(after, limit)
        self._workspace_access(member, workspace_id)
        rows = self._connection.execute(
            "SELECT e.data FROM collab_events e JOIN collab_thread_members m ON m.thread_id=e.thread_id WHERE e.workspace_id=? AND m.member_id=? AND m.enabled=1 AND e.sequence>=m.since_sequence AND e.sequence>? ORDER BY e.sequence LIMIT ?",
            (workspace_id, member.user_id, after, limit),
        ).fetchall()
        scanned = tuple(WorkspaceEvent.model_validate_json(row[0]) for row in rows)
        visible = []
        for event in scanned:
            if event.work_item_id is not None:
                try:
                    self.get_item(member, event.work_item_id)
                except WorkspaceAuthorizationError:
                    # A fresh event for an old private task does not grant its
                    # input history to a member who joined the thread later.
                    continue
            payload = public_note_event(self, event.work_item_id, event.kind, event.payload)
            visible.append(event if payload is event.payload else event.model_copy(update={"payload": payload}))
        events = tuple(visible)
        return {
            "schema_version": "collab/1",
            "events": events,
            "next_cursor": scanned[-1].sequence if scanned else after,
        }
