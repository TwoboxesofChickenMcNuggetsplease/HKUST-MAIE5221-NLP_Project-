"""Persistent, authenticated course groups for Mid Test."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from macp.workspace.midtest_contract import (
    HUMANS,
    AdapterReply,
    Answer,
    AuthorizedTurn,
    BReceipt,
    CreateGroup,
    FakeGroupAdapter,
    GroupAdapter,
    Message,
    Question,
    TextArtifact,
)
from macp.workspace.midtest_roles import COURSE_ROSTERS, ROLES, Role
from macp.workspace.service import (
    API_VERSION,
    MAX_REQUEST_BYTES,
    APIError,
    _open_private_token_file,
    read_member_tokens,
)

PREFIX = "/v1/midtest/"
APPLICATION_ID = 0x4D545354
LIVE_APPLICATION_ID = 0x4D544C56
COMPATIBLE_APPLICATION_ID = 0x4D544F43
SCHEMA = """
CREATE TABLE IF NOT EXISTS mt_meta(id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mt_humans(id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS mt_groups(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mt_members(
    group_id TEXT REFERENCES mt_groups, human TEXT REFERENCES mt_humans,
    PRIMARY KEY(group_id,human));
CREATE TABLE IF NOT EXISTS mt_roles(
    group_id TEXT REFERENCES mt_groups, role TEXT NOT NULL, role_id TEXT UNIQUE NOT NULL,
    PRIMARY KEY(group_id,role));
CREATE TABLE IF NOT EXISTS mt_messages(
    id TEXT PRIMARY KEY, group_id TEXT REFERENCES mt_groups, sequence INTEGER NOT NULL,
    question_id TEXT NOT NULL, question_number INTEGER NOT NULL, kind TEXT NOT NULL,
    data TEXT NOT NULL, UNIQUE(group_id,sequence));
CREATE TABLE IF NOT EXISTS mt_artifacts(
    id TEXT PRIMARY KEY, group_id TEXT REFERENCES mt_groups, message_id TEXT REFERENCES mt_messages,
    name TEXT NOT NULL, content TEXT NOT NULL, sha256 TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS mt_artifact_message ON mt_artifacts(message_id);
CREATE TABLE IF NOT EXISTS mt_actions(
    human TEXT REFERENCES mt_humans, command_key TEXT, group_id TEXT REFERENCES mt_groups,
    body_hash TEXT NOT NULL, state TEXT NOT NULL, response TEXT,
    PRIMARY KEY(human,command_key));
CREATE TABLE IF NOT EXISTS mt_b_turn_receipts(
    input_id TEXT PRIMARY KEY REFERENCES mt_messages(id),
    group_id TEXT NOT NULL REFERENCES mt_groups(id), receipt TEXT);
CREATE INDEX IF NOT EXISTS mt_b_receipts_group ON mt_b_turn_receipts(group_id);
"""


def _id(prefix: str) -> str:
    return prefix + "_" + uuid4().hex


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _denied():
    # A fabricated ID and an existing object outside the group look the same.
    raise APIError(HTTPStatus.FORBIDDEN, "group_scope_denied")


class MidTestHost:
    """One synchronous owner; independent state, member credentials and role identities."""

    def __init__(
        self,
        state: Path,
        *,
        adapter: GroupAdapter | None = None,
        roles: tuple[Role, ...] = ROLES,
    ) -> None:
        if type(roles) is not tuple or roles not in COURSE_ROSTERS:
            raise ValueError("Select an exact supported Mid Test course roster.")
        self._roles = roles
        self.adapter = FakeGroupAdapter() if adapter is None else adapter
        # A replaceable test double is not automatically B's transport or the shipped fake.
        self.provider = "fake"
        self._configurable = None
        if type(self.adapter) is not FakeGroupAdapter:
            from macp.workspace.midtest_b_bridge import (
                ConfigurableLiveBGroupAdapter,
                LiveBGroupAdapter,
                OfflineBGroupAdapter,
            )

            self.provider = {
                OfflineBGroupAdapter: "b-mock",
                LiveBGroupAdapter: "hkgai",
                ConfigurableLiveBGroupAdapter: "openai-compatible",
            }.get(type(self.adapter), "injected")
            if type(self.adapter) is ConfigurableLiveBGroupAdapter:
                self._configurable = self.adapter
        self.receipt_transport = {"b-mock": "httpx_mock", "hkgai": "https", "openai-compatible": "https"}.get(
            self.provider
        )
        self.hkgai = {"injected": "not_verified", "hkgai": "not_verified", "openai-compatible": None}.get(
            self.provider, "not_run"
        )
        application_id = {"hkgai": LIVE_APPLICATION_ID, "openai-compatible": COMPATIBLE_APPLICATION_ID}.get(
            self.provider, APPLICATION_ID
        )
        self.state = Path(state).absolute()
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        database = self.state / "midtest.sqlite3"
        self.token_file = self.state / "member-tokens.json"
        if self.state.is_symlink() or database.is_symlink() or self.token_file.is_symlink():
            raise ValueError("Use a trusted non-linked local Mid Test state directory.")
        exists = database.exists()
        if exists != self.token_file.exists():
            raise ValueError(
                "Incomplete Mid Test state; use the original database/token pair or a new directory."
            )
        self.db = sqlite3.connect(database, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            if exists and self.db.execute("PRAGMA application_id").fetchone()[0] != application_id:
                raise ValueError("Select a Mid Test state directory for the same live or offline mode and provider.")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript(SCHEMA)
            with self.transaction():
                if not exists:
                    self.db.execute(f"PRAGMA application_id={application_id}")
                    self.db.execute("CREATE TABLE mt_course_roster(roles_json TEXT NOT NULL)")
                    self.db.execute("INSERT INTO mt_course_roster VALUES (?)", (json.dumps(self._roles),))
                    self._provision()
                else:
                    saved = read_member_tokens(self.token_file)
                    host_id = self.db.execute("SELECT id FROM mt_meta").fetchone()
                    tokens = saved.get("tokens")
                    if (
                        not host_id
                        or saved.get("workspace_id") != host_id[0]
                        or not isinstance(tokens, dict)
                        or set(tokens) != set(HUMANS)
                        or any(self.authenticate(tokens[k]) != k for k in HUMANS)
                    ):
                        raise ValueError("The credential file does not belong to this Mid Test database.")
                    self._admit_roster()
        except BaseException:
            self.db.close()
            raise

    def _admit_roster(self) -> None:
        table = self.db.execute("SELECT type FROM sqlite_master WHERE name='mt_course_roster'").fetchone()
        if table is None:
            # The original host had no roster metadata and could only issue software roles.
            matches = self._roles == ROLES
        elif table[0] == "table":
            rows = self.db.execute("SELECT roles_json FROM mt_course_roster LIMIT 2").fetchall()
            matches = len(rows) == 1 and rows[0][0] == json.dumps(self._roles)
        else:
            matches = False
        if not matches:
            raise ValueError("Select a Mid Test state directory for the same course roster.")
        if self.db.execute(
            "SELECT 1 FROM mt_groups g LEFT JOIN mt_roles r ON r.group_id=g.id "
            "GROUP BY g.id HAVING count(r.role)<>4 "
            "OR count(CASE WHEN r.role IN (?,?,?,?) THEN 1 END)<>4 LIMIT 1",
            self._roles,
        ).fetchone():
            raise ValueError("Existing groups do not match the Mid Test course roster.")

    def _provision(self):
        host_id = _id("midtest")
        tokens = {human: secrets.token_urlsafe(32) for human in HUMANS}
        self.db.execute("INSERT INTO mt_meta VALUES (?)", (host_id,))
        self.db.executemany("INSERT INTO mt_humans VALUES (?,?)", ((u, _hash(t)) for u, t in tokens.items()))
        # The same no-follow/owner-only file and Windows DACL rules as the workspace.
        with _open_private_token_file(self.token_file, create=True) as stream:
            json.dump({"workspace_id": host_id, "tokens": tokens}, stream)
            stream.flush()
            os.fsync(stream.fileno())

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def authenticate(self, token: str) -> str:
        if isinstance(token, str) and 32 <= len(token) <= 256:
            who = self.db.execute("SELECT id FROM mt_humans WHERE token_hash=?", (_hash(token),)).fetchone()
            if who:
                return who[0]
        raise APIError(HTTPStatus.UNAUTHORIZED, "authentication_required")

    def _group(self, actor: str, group: str):
        row = self.db.execute(
            "SELECT g.id,g.name FROM mt_groups g JOIN mt_members m ON g.id=m.group_id "
            "WHERE g.id=? AND m.human=?",
            (group, actor),
        ).fetchone()
        if not row:
            _denied()
        roles = dict(self.db.execute("SELECT role,role_id FROM mt_roles WHERE group_id=?", (group,)))
        if roles.keys() != set(self._roles):
            raise APIError(HTTPStatus.SERVICE_UNAVAILABLE, "invalid_stored_roster")
        return {"group_id": row["id"], "name": row["name"], "roles": {r: roles[r] for r in self._roles}}

    def _replay(self, actor: str, key: str, fingerprint: str):
        row = self.db.execute(
            "SELECT * FROM mt_actions WHERE human=? AND command_key=?", (actor, key)
        ).fetchone()
        if row is None:
            return None
        self._group(actor, row["group_id"])
        if row["body_hash"] != fingerprint:
            raise APIError(HTTPStatus.CONFLICT, "idempotency_conflict")
        if row["state"] != "finished":
            raise APIError(HTTPStatus.CONFLICT, "adapter_outcome_unknown_no_replay")
        return json.loads(row["response"])

    def _create(self, actor: str, command: CreateGroup) -> dict:
        fingerprint = _hash("group:" + command.model_dump_json())
        with self.transaction():
            previous = self._replay(actor, command.idempotency_key, fingerprint)
            if previous is not None:
                return previous
            members = {actor, *command.members}
            if len(set(command.members)) != len(command.members) or not members.issubset(HUMANS):
                raise ValueError("Unknown or repeated invitee.")
            group = _id("group")
            self.db.execute("INSERT INTO mt_groups VALUES (?,?)", (group, command.name))
            self.db.executemany("INSERT INTO mt_members VALUES (?,?)", ((group, human) for human in members))
            self.db.executemany(
                "INSERT INTO mt_roles VALUES (?,?,?)", ((group, r, _id("role")) for r in self._roles)
            )
            result = self._group(actor, group)
            self.db.execute(
                "INSERT INTO mt_actions VALUES (?,?,?,?,?,?)",
                (actor, command.idempotency_key, group, fingerprint, "finished", json.dumps(result)),
            )
            return result

    def _append(self, group: str, **fields) -> Message:
        sequence = self.db.execute(
            "SELECT coalesce(max(sequence),0)+1 FROM mt_messages WHERE group_id=?",
            (group,),
        ).fetchone()[0]
        msg = Message(message_id=_id("msg"), sequence=sequence, **fields)
        self.db.execute(
            "INSERT INTO mt_messages VALUES (?,?,?,?,?,?,?)",
            (
                msg.message_id,
                group,
                sequence,
                msg.question_id,
                msg.question_number,
                msg.kind,
                msg.model_dump_json(),
            ),
        )
        return msg

    def _start(self, actor: str, cmd: Question | Answer):
        group = cmd.group_id
        info = self._group(actor, group)
        if isinstance(cmd, Question) and cmd.role not in info["roles"]:
            raise ValueError("Role is not in the course group.")
        fingerprint = _hash(type(cmd).__name__ + ":" + cmd.model_dump_json())
        previous = self._replay(actor, cmd.idempotency_key, fingerprint)
        if previous is not None:
            return previous
        # A crashed or uncertain non-idempotent adapter call is not silently retried.
        if self.db.execute(
            "SELECT 1 FROM mt_actions WHERE group_id=? AND state!='finished'", (group,)
        ).fetchone():
            raise APIError(HTTPStatus.CONFLICT, "group_turn_unresolved")
        if self._configurable is not None and not self._configurable.configured:
            raise APIError(HTTPStatus.SERVICE_UNAVAILABLE, "provider_not_configured")
        if isinstance(cmd, Question):
            number = self.db.execute(
                "SELECT coalesce(max(question_number),0)+1 FROM mt_messages WHERE group_id=?",
                (group,),
            ).fetchone()[0]
            role, parent, qid, kind = cmd.role, None, _id("question"), "question"
            if number == 1 and role != self._roles[0]:
                code = "first_question_requires_lead" if self._roles == ROLES else "first_question_requires_group_lead"
                raise APIError(HTTPStatus.CONFLICT, code)
        else:
            record = self.db.execute(
                "SELECT data FROM mt_messages WHERE group_id=? AND id=? AND kind='role_reply'",
                (group, cmd.reply_to),
            ).fetchone()
            if record is None:
                _denied()
            target = Message.model_validate_json(record[0])
            role, parent, qid, number, kind = (
                target.role,
                target.message_id,
                target.question_id,
                target.question_number,
                "answer",
            )
        message = self._append(
            group,
            question_id=qid,
            question_number=number,
            kind=kind,
            author_id=actor,
            role=role,
            role_id=info["roles"][role],
            reply_to=parent,
            text=cmd.text,
        )
        self.db.execute(
            "INSERT INTO mt_actions VALUES (?,?,?,?,?,NULL)",
            (actor, cmd.idempotency_key, group, fingerprint, "started"),
        )
        if self.receipt_transport is not None:
            # NULL means we have not durably observed the adapter result. It
            # must never be reconstructed as either 0 sends or 1 send on restart.
            self.db.execute("INSERT INTO mt_b_turn_receipts VALUES (?,?,NULL)", (message.message_id, group))
        latest = self.db.execute(
            "SELECT data FROM mt_messages WHERE group_id=? ORDER BY sequence DESC LIMIT 16",
            (group,),
        ).fetchall()
        # Pin the authenticated reply target and its original user question even when both
        # are older than the rolling window. Fill remaining slots with the newest group
        # messages, then sort in original order. Never look up a parent globally.
        selected = {message.message_id: message}
        if parent:
            original = self.db.execute(
                "SELECT data FROM mt_messages WHERE group_id=? AND question_id=? AND kind='question'",
                (group, qid),
            ).fetchone()
            if original is None:
                _denied()
            question = Message.model_validate_json(original[0])
            selected.update({target.message_id: target, question.message_id: question})
        for row in latest:
            if len(selected) == 16:
                break
            recent = Message.model_validate_json(row[0])
            selected.setdefault(recent.message_id, recent)
        history = tuple(sorted(selected.values(), key=lambda m: m.sequence))
        # An artifact is visible via its authorized, same-group parent. Do
        # not load its content (or accept a caller's path/ref) at this boundary.
        refs = self.db.execute(
            "SELECT a.id FROM mt_artifacts a JOIN mt_messages m ON m.group_id=a.group_id AND m.id=a.message_id "
            "WHERE m.group_id=? AND m.id IN (SELECT value FROM json_each(?)) "
            "ORDER BY m.sequence,a.rowid LIMIT 32",
            (group, json.dumps([m.message_id for m in history if m.message_id != message.message_id])),
        )
        return AuthorizedTurn(
            group_id=group,
            role=role,
            role_id=message.role_id,
            message=message,
            history=history,
            artifact_refs=tuple(row["id"] for row in refs),
        )

    def _turn(self, actor: str, cmd: Question | Answer) -> dict:
        with self.transaction():
            turn = self._start(actor, cmd)
        if not isinstance(turn, AuthorizedTurn):
            return turn
        # No SQLite write transaction, token, path, other group, or unauthenticated request crosses this seam.
        try:
            reply = AdapterReply.model_validate(self.adapter.reply(turn))
            self._admit_reply(turn, reply)
        except Exception:  # noqa: BLE001 - a dispatched unknown adapter effect cannot be replayed safely.
            raise APIError(HTTPStatus.SERVICE_UNAVAILABLE, "adapter_outcome_unknown_no_replay") from None
        with self.transaction():
            self._group(actor, turn.group_id)
            receipt = reply.receipt
            if receipt is not None:
                updated = self.db.execute(
                    "UPDATE mt_b_turn_receipts SET receipt=? WHERE input_id=? AND group_id=? AND receipt IS NULL",
                    (receipt.model_dump_json(), turn.message.message_id, turn.group_id),
                )
                if updated.rowcount != 1:
                    raise RuntimeError("Missing pending B receipt.")
            message, refs = None, []
            hkgai = self.hkgai
            if self.provider == "hkgai" and receipt is not None:
                if receipt.http_status is not None:
                    hkgai = "http_response"
                elif receipt.request_sent is False:
                    hkgai = "not_run"
            if reply.text is not None:
                message, refs = self._publish(turn, reply)
            result = {
                "group_id": turn.group_id,
                "input": turn.message.model_dump(),
                "reply": message.model_dump() if message else None,
                "artifacts": refs,
                "provider": self.provider,
                "hkgai": hkgai,
            }
            if receipt is not None:
                result["receipt"] = receipt.model_dump()
            unresolved = receipt is not None and receipt.outcome == "send_unknown"
            self.db.execute(
                "UPDATE mt_actions SET state=?,response=? WHERE human=? AND command_key=?",
                ("unknown" if unresolved else "finished", None if unresolved else json.dumps(result),
                 actor, cmd.idempotency_key),
            )
            return result

    def _admit_reply(self, turn: AuthorizedTurn, reply: AdapterReply) -> None:
        receipt = reply.receipt
        if self.receipt_transport is None:
            if receipt is not None or reply.text is None:
                raise ValueError("Unexpected receipt or missing reply.")
            return
        provider = "openai-compatible" if self._configurable is not None else "hkgai"
        if (receipt is None or receipt.transport != self.receipt_transport or receipt.provider != provider
                or receipt.target_role != turn.role or reply.artifacts
                or (reply.text is not None) != (receipt.outcome == "publishable_text")
                or (reply.text is not None and len(reply.text) != receipt.reply_chars)):
            raise ValueError("B did not return a matching text-only outcome.")
        if receipt.request_attempts:
            available = sum(m.message_id != turn.message.message_id for m in turn.history)
            required = 2 if turn.message.kind == "answer" else 0
            if (
                receipt.question_sha256 != _hash(turn.message.text)
                or receipt.artifact_ref_count > len(turn.artifact_refs)
                or not required <= receipt.history_count <= available
            ):
                raise ValueError("Receipt does not describe this admitted input.")

    def _publish(self, turn: AuthorizedTurn, reply: AdapterReply) -> tuple[Message, list[dict]]:
        message = self._append(
            turn.group_id, question_id=turn.message.question_id, question_number=turn.message.question_number,
            kind="role_reply", author_id=turn.role_id, role=turn.role, role_id=turn.role_id,
            reply_to=turn.message.message_id, text=reply.text, provider=self.provider,
            hkgai="http_response" if self.provider == "hkgai" else self.hkgai,
        )
        artifacts = reply.artifacts
        if self.receipt_transport is not None and turn.message.kind == "question":
            # A's publication policy: file the authenticated human question as a brief.
            # Provider text is group chat only: never parse it for tools, transfers, paths or artifact grants.
            artifacts = (TextArtifact(name=f"question-{turn.message.question_number}-brief.md", text=turn.message.text),)
        refs = []
        for item in artifacts:
            aid, digest = _id("artifact"), _hash(item.text)
            self.db.execute(
                "INSERT INTO mt_artifacts VALUES (?,?,?,?,?,?)",
                (aid, turn.group_id, message.message_id, item.name, item.text, digest),
            )
            refs.append({"artifact_id": aid, "name": item.name, "sha256": digest})
        return message, refs

    def _receipts(self, actor: str, group: str, after: int, limit: int) -> dict:
        self._group(actor, group)
        if not 0 <= after <= 2**63 - 1 or not 1 <= limit <= 32:
            raise ValueError("Invalid page.")
        rows = self.db.execute(
            "SELECT m.id,m.sequence,r.receipt FROM mt_b_turn_receipts r JOIN mt_messages m "
            "ON m.group_id=r.group_id AND m.id=r.input_id WHERE r.group_id=? AND m.sequence>? "
            "ORDER BY m.sequence LIMIT ?", (group, after, limit),
        )
        items = []
        for row in rows:
            raw = row["receipt"]
            try:
                metadata = BReceipt.model_validate_json(raw).model_dump() if raw is not None else None
            except ValueError:
                raise APIError(HTTPStatus.SERVICE_UNAVAILABLE, "invalid_stored_receipt") from None
            items.append({"input_message_id": row["id"], "sequence": row["sequence"],
                          "observation": "recorded" if metadata is not None else "no_adapter_receipt",
                          "receipt": metadata})
        return {"group_id": group, "receipts": items}

    def _history(self, actor, group, after, limit):
        self._group(actor, group)
        if not 0 <= after <= 2**63 - 1 or not 1 <= limit <= 32:
            raise ValueError("Invalid page.")
        messages = []
        for row in self.db.execute(
            "SELECT id,data FROM mt_messages WHERE group_id=? AND sequence>? ORDER BY sequence LIMIT ?",
            (group, after, limit),
        ):
            msg = json.loads(row["data"])
            msg["artifacts"] = [
                dict(a)
                for a in self.db.execute(
                    "SELECT id AS artifact_id,name,sha256 FROM mt_artifacts WHERE group_id=? AND message_id=? ORDER BY rowid",
                    (group, row["id"]),
                )
            ]
            messages.append(msg)
        return {"group_id": group, "messages": messages}

    def _artifact(self, actor, group, aid):
        self._group(actor, group)
        row = self.db.execute(
            "SELECT a.id AS artifact_id,a.group_id,a.message_id,a.name,a.content AS text,a.sha256,m.data AS message "
            "FROM mt_artifacts a JOIN mt_messages m ON m.id=a.message_id AND m.group_id=a.group_id "
            "WHERE a.group_id=? AND a.id=?",
            (group, aid),
        ).fetchone()
        if row is None:
            _denied()
        result = dict(row)
        msg = Message.model_validate_json(result.pop("message"))
        return {**result, "provider": msg.provider, "hkgai": msg.hkgai}

    def _provider_config(self, actor: str, body: bytes | None = None) -> dict:
        if actor != "owner":
            raise APIError(HTTPStatus.FORBIDDEN, "scope_denied")
        if self._configurable is None:
            raise APIError(HTTPStatus.CONFLICT, "provider_configuration_disabled")
        if body is None:
            return self._configurable.configuration()
        from macp.workspace.midtest_provider import ProviderConfig, ProviderOriginDenied

        try:
            return self._configurable.configure(ProviderConfig.model_validate_json(body))
        except ProviderOriginDenied:
            raise APIError(HTTPStatus.FORBIDDEN, "provider_origin_denied") from None

    def request(self, token: str, method: str, path: str, body: bytes = b"") -> dict:
        actor = self.authenticate(token)
        try:
            url = urlsplit(path)
            if url.scheme or url.netloc or url.fragment or not url.path.startswith(PREFIX):
                raise APIError(HTTPStatus.NOT_FOUND, "endpoint_not_found")
            route = url.path[len(PREFIX) :]
            if method == "POST":
                if url.query or not 0 < len(body) <= MAX_REQUEST_BYTES:
                    raise ValueError("Invalid POST.")
                if route == "groups":
                    value = self._create(actor, CreateGroup.model_validate_json(body))
                elif route == "provider-config":
                    value = self._provider_config(actor, body)
                elif route in ("questions", "answers"):
                    cls = Question if route == "questions" else Answer
                    value = self._turn(actor, cls.model_validate_json(body))
                else:
                    raise APIError(HTTPStatus.NOT_FOUND, "endpoint_not_found")
            elif method == "GET":
                parsed = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
                if body or any(len(vals) != 1 for vals in parsed.values()):
                    raise ValueError("Invalid GET.")
                args = {k: vals[0] for k, vals in parsed.items()}
                if route == "group" and set(args) == {"group_id"}:
                    value = self._group(actor, args["group_id"])
                elif route == "provider-config" and not args:
                    value = self._provider_config(actor)
                elif route in ("history", "receipts") and set(args) <= {"group_id", "after", "limit"}:
                    reader = self._history if route == "history" else self._receipts
                    value = reader(
                        actor, args["group_id"], int(args.get("after", "0")), int(args.get("limit", "32"))
                    )
                elif route == "artifact" and set(args) == {"group_id", "artifact_id"}:
                    value = self._artifact(actor, args["group_id"], args["artifact_id"])
                elif route in ("group", "history", "artifact", "receipts", "provider-config"):
                    raise ValueError("Invalid query.")
                else:
                    raise APIError(HTTPStatus.NOT_FOUND, "endpoint_not_found")
            else:
                raise APIError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed")
        except (ValueError, KeyError):
            raise APIError(HTTPStatus.BAD_REQUEST, "invalid_request") from None
        return {"api_version": API_VERSION, "host_schema": "midtest/1", "data": value}
