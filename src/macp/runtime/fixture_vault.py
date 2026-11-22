"""Host-only immutable fixture bytes and durable isolated-job receipts.

This is a separate SQLite file, never the runtime/control database and never a
container mount. Only the two pinned public fixture files can enter a snapshot.
Checksums detect corruption; they do not defend against a hostile host that can
rewrite this private database. Current authorization remains the owner's job.
An execution claim is uncertain *before* any external effect. Reopening this
vault never retries a claim or infers that its container has stopped.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from pydantic import model_validator

from macp.contracts.domain import (
    AgentId,
    ArtifactId,
    AttemptId,
    ContractModel,
    Grant,
    GrantId,
    HostRecord,
    JobId,
    NonNegativeInt,
    OperationId,
    OwnerId,
    ProjectId,
    RunId,
    SessionId,
    Sha256,
    SnapshotRef,
    TaskId,
)
from macp.contracts.ports import (
    ExecutionFence,
    ExecutionRequest,
    JobObservation,
    OperationIdentity,
)
from macp.runtime.publication import ExportEvidence

if TYPE_CHECKING:
    from macp.workspace.teammates import TeammateBinding


CALCULATOR_PATH = "calculator.py"
PUBLIC_TEST_PATH = "public_tests/test_calculator.py"
INITIAL_SHA256 = "48a4d15b1fddd2409c6dc9f1ad1d021d7965397248ef39b2f6ef41facf760c35"
PUBLIC_TEST_SHA256 = "e69bbbf478e4033256cca0a61f33813488659ee2eb2310d6d42f9dd1e08f3efc"
MAX_FILE_BYTES = 256 * 1024
MAX_METADATA_BYTES = 128 * 1024
MAX_JOBS_PER_SCOPE = 64
MAX_SNAPSHOTS_PER_SCOPE = 65
_REVISION = "inclusive_sum_vault_v1"
_APPLICATION_ID = 0x4D564631


class VaultError(RuntimeError):
    """A bounded private-store refusal; no execution is authorized by it."""


class VaultConflict(VaultError):
    """An immutable identity was reused with changed content or metadata."""


class VaultIntegrityError(VaultError):
    """Stored bytes or scope metadata no longer match their sealed identity."""


class VaultScope(ContractModel):
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId
    generation: NonNegativeInt

    @classmethod
    def from_request(cls, request: ExecutionRequest) -> VaultScope:
        return cls(run_id=request.run_id, **request.fence.model_dump(exclude={"schema_version"}))

    @classmethod
    def from_binding(cls, binding: TeammateBinding) -> VaultScope:
        return cls(
            run_id=binding.run.run_id, task_id=binding.task.task_id,
            attempt_id=binding.attempt.attempt_id, generation=binding.attempt.generation,
        )


class VaultPlan(ContractModel):
    """Owner-prepared authority snapshot, not a substitute for live admission."""

    project_id: ProjectId
    owner_id: OwnerId
    root_agent_id: AgentId
    worker_agent_id: AgentId | None = None
    grant: Grant
    source_claim_revision: NonNegativeInt
    source_input_revision: NonNegativeInt


class VaultCandidate(ContractModel):
    scope: VaultScope
    operation_id: OperationId
    snapshot: SnapshotRef
    artifact_id: ArtifactId
    content_hash: Sha256
    size_bytes: NonNegativeInt
    workspace_bytes: NonNegativeInt


class VaultJob(ContractModel):
    scope: VaultScope
    job_id: JobId
    identity: OperationIdentity
    fence: ExecutionFence
    run_id: RunId
    session_id: SessionId
    grant_id: GrantId
    snapshot: SnapshotRef
    request_hash: Sha256
    plan: VaultPlan
    state: Literal["uncertain", "terminal"]
    observation: JobObservation
    cleanup_ok: bool | None = None
    export: ExportEvidence | None = None
    cancel_requested: bool = False
    check_executed: bool = False

    @model_validator(mode="after")
    def consistent_identity(self) -> VaultJob:
        if (
            self.scope.run_id != self.run_id
            or self.scope.task_id != self.fence.task_id
            or self.scope.attempt_id != self.fence.attempt_id
            or self.scope.generation != self.fence.generation
            or self.identity.attempt_id != self.fence.attempt_id
            or self.observation.job_id != self.job_id
            or self.observation.operation_id != self.identity.operation_id
            or self.observation.fence != self.fence
            or (self.state == "terminal") != (self.observation.state == "ended")
        ):
            raise ValueError("Vault job identity or termination is inconsistent.")
        if self.state != "terminal" and (self.export is not None or self.check_executed):
            raise ValueError("Uncertain work cannot publish an export or check.")
        return self


class _StoredRequest(HostRecord):
    """Private parsing shape; never accepted as new execution authority."""

    identity: OperationIdentity
    fence: ExecutionFence
    run_id: RunId
    session_id: SessionId
    grant_id: GrantId
    tool_name: Literal["fs.read", "fs.write", "python.exec"]
    arguments: dict[str, Any]
    snapshot: SnapshotRef
    deadline_at: datetime
    timeout_seconds: int
    max_output_bytes: int
    max_workspace_bytes: int

    @property
    def scope(self) -> VaultScope:
        return VaultScope(run_id=self.run_id, **self.fence.model_dump(exclude={"schema_version"}))


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _json(value: Any) -> str:
    if isinstance(value, ContractModel):
        value = value.model_dump(mode="json")
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if len(text.encode("ascii")) > MAX_METADATA_BYTES:
        raise VaultError("vault_metadata_limit")
    return text


def _scope_key(scope: VaultScope) -> str:
    return _digest(_json(scope).encode("ascii"))


def _id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256(_json(["fixture-vault/1", prefix, *parts]).encode("ascii")).digest()
    return f"{prefix}_{UUID(bytes=digest[:16], version=4).hex}"


def _plain_path(path: Path) -> None:
    """Reject symlinks/reparse points, including any existing parent directory."""
    for candidate in (path, *path.parents):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise VaultError("vault_link_path_rejected")


def _read_fixed(path: Path, limit: int) -> bytes:
    _plain_path(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise VaultError("vault_fixture_size_or_type")
        content = handle.read(limit + 1)
    if len(content) > limit:
        raise VaultError("vault_fixture_size_or_type")
    return content


class FixtureVault:
    """A host-private, multi-thread-safe vault using one connection per call.

    ``root`` must be outside every execution workspace. The owner chooses it;
    no API/model parameter selects this path. Consumers receive byte copies, not
    database paths. Source files are read once and never modified. SQLite FULL
    synchronous commits keep claim intent and outcome records durable.
    """

    def __init__(self, root: Path, *, manifest_path: Path | None = None) -> None:
        manifest = manifest_path or (
            Path(__file__).resolve().parents[3] / "tests/data/repair_fixtures/manifest.json"
        )
        manifest = manifest.absolute()
        payload = json.loads(_read_fixed(manifest, MAX_METADATA_BYTES))
        entries = [entry for entry in payload["fixtures"] if entry.get("id") == "inclusive-sum"]
        expected = {
            "initial/calculator.py": INITIAL_SHA256,
            PUBLIC_TEST_PATH: PUBLIC_TEST_SHA256,
        }
        if len(entries) != 1 or any(entries[0].get("sha256", {}).get(name) != sha for name, sha in expected.items()):
            raise VaultIntegrityError("vault_fixture_manifest_mismatch")
        fixture = manifest.parent / "inclusive-sum"
        self._initial = _read_fixed(fixture / "initial/calculator.py", MAX_FILE_BYTES)
        self._public_test = _read_fixed(fixture / PUBLIC_TEST_PATH, MAX_FILE_BYTES)
        if _digest(self._initial) != INITIAL_SHA256 or _digest(self._public_test) != PUBLIC_TEST_SHA256:
            raise VaultIntegrityError("vault_fixture_hash_mismatch")
        self.root = Path(root).absolute()
        if (
            self.root == Path(self.root.anchor) or self.root == Path.cwd().absolute()
            or self.root.is_relative_to(manifest.parent)
        ):
            raise VaultError("vault_requires_private_directory")
        _plain_path(self.root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _plain_path(self.root)
        if not self.root.is_dir():
            raise VaultError("vault_requires_private_directory")
        self._path = self.root / "fixture-vault.sqlite3"
        try:
            descriptor = os.open(
                self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600,
            )
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
        with self._transaction(write=True, initialize=True) as connection:
            application_id = connection.execute("PRAGMA application_id").fetchone()[0]
            if application_id not in (0, _APPLICATION_ID):
                raise VaultIntegrityError("vault_database_identity")
            if application_id == 0:
                if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                    raise VaultIntegrityError("vault_database_not_empty")
                connection.execute(f"PRAGMA application_id={_APPLICATION_ID}")
                connection.execute("PRAGMA user_version=1")
            elif connection.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise VaultIntegrityError("vault_database_version")
            for statement in (
                "CREATE TABLE IF NOT EXISTS scopes (scope_key TEXT PRIMARY KEY, attempt_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS revoked_scopes (scope_key TEXT PRIMARY KEY REFERENCES scopes(scope_key), revoked_at TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS snapshots (snapshot_id TEXT PRIMARY KEY, scope_key TEXT NOT NULL REFERENCES scopes(scope_key), content_hash TEXT NOT NULL, calculator BLOB NOT NULL, public_test BLOB NOT NULL)",
                "CREATE TABLE IF NOT EXISTS requests (operation_id TEXT PRIMARY KEY, scope_key TEXT NOT NULL REFERENCES scopes(scope_key), payload TEXT NOT NULL, digest TEXT NOT NULL, plan TEXT NOT NULL, plan_digest TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS candidates (operation_id TEXT PRIMARY KEY REFERENCES requests(operation_id), scope_key TEXT NOT NULL REFERENCES scopes(scope_key), artifact_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL, digest TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS jobs (sequence INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT UNIQUE NOT NULL, operation_id TEXT UNIQUE NOT NULL REFERENCES requests(operation_id), scope_key TEXT NOT NULL REFERENCES scopes(scope_key), payload TEXT NOT NULL, digest TEXT NOT NULL)",
            ):
                connection.execute(statement)

    @contextmanager
    def _transaction(self, *, write: bool = False, initialize: bool = False) -> Iterator[sqlite3.Connection]:
        _plain_path(self._path)
        info = self._path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise VaultError("vault_database_type")
        for suffix in ("-journal", "-wal", "-shm"):
            _plain_path(Path(str(self._path) + suffix))
        connection = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("PRAGMA synchronous=FULL")
            if not initialize and (
                connection.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID
                or connection.execute("PRAGMA user_version").fetchone()[0] != 1
            ):
                raise VaultIntegrityError("vault_database_identity")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _scope(connection: sqlite3.Connection, scope: VaultScope, *, create: bool = False) -> str:
        scope = VaultScope.model_validate(scope)
        key, payload = _scope_key(scope), _json(scope)
        row = connection.execute("SELECT * FROM scopes WHERE attempt_id=?", (scope.attempt_id,)).fetchone()
        if row is None:
            if not create:
                raise VaultError("vault_scope_missing")
            connection.execute("INSERT INTO scopes VALUES (?, ?, ?)", (key, scope.attempt_id, payload))
        elif row["scope_key"] != key or row["payload"] != payload:
            raise VaultIntegrityError("vault_scope_mismatch")
        return key

    @staticmethod
    def _bounded_row(
        connection: sqlite3.Connection, table: str, key: str, value: str,
        text_columns: tuple[str, ...],
    ) -> sqlite3.Row | None:
        # All SQL identifiers here are fixed internal call-site constants.
        sizes = connection.execute(
            f"SELECT {', '.join('length(CAST(' + name + ' AS BLOB))' for name in text_columns)} FROM {table} WHERE {key}=?",
            (value,),
        ).fetchone()
        if sizes is None:
            return None
        if any(type(size) is not int or not 1 <= size <= MAX_METADATA_BYTES for size in sizes):
            raise VaultIntegrityError("vault_metadata_size")
        row = connection.execute(f"SELECT * FROM {table} WHERE {key}=?", (value,)).fetchone()
        if any(not isinstance(row[name], str) or not row[name].isascii() for name in text_columns):
            raise VaultIntegrityError("vault_metadata_encoding")
        return row

    @staticmethod
    def _snapshot_ref(scope: VaultScope, calculator: bytes, public_test: bytes) -> SnapshotRef:
        content_hash = _digest(_json({
            CALCULATOR_PATH: _digest(calculator), PUBLIC_TEST_PATH: _digest(public_test),
        }).encode("ascii"))
        return SnapshotRef(
            snapshot_id=_id("snapshot", _scope_key(scope), content_hash),
            content_hash=content_hash, revision=_REVISION,
        )

    def _seal(self, connection: sqlite3.Connection, scope: VaultScope, calculator: bytes) -> SnapshotRef:
        if type(calculator) is not bytes or not calculator or len(calculator) > MAX_FILE_BYTES:
            raise VaultError("vault_candidate_size_or_type")
        key = self._scope(connection, scope)
        snapshot = self._snapshot_ref(scope, calculator, self._public_test)
        row = connection.execute("SELECT 1 FROM snapshots WHERE snapshot_id=?", (snapshot.snapshot_id,)).fetchone()
        if row is None:
            count = connection.execute("SELECT COUNT(*) FROM snapshots WHERE scope_key=?", (key,)).fetchone()[0]
            if count >= MAX_SNAPSHOTS_PER_SCOPE:
                raise VaultError("vault_snapshot_limit")
            connection.execute(
                "INSERT INTO snapshots VALUES (?, ?, ?, ?, ?)",
                (snapshot.snapshot_id, key, snapshot.content_hash, calculator, self._public_test),
            )
        self._read_snapshot(connection, scope, snapshot)
        return snapshot

    def ensure_base(self, scope: VaultScope) -> SnapshotRef:
        with self._transaction(write=True) as connection:
            self._scope(connection, scope, create=True)
            self._not_revoked(connection, scope)
            return self._seal(connection, scope, self._initial)

    def _read_snapshot(self, connection: sqlite3.Connection, scope: VaultScope, snapshot: SnapshotRef) -> dict[str, bytes]:
        key = self._scope(connection, scope)
        snapshot = SnapshotRef.model_validate(snapshot)
        row = connection.execute(
            "SELECT scope_key, content_hash, length(calculator) AS code_size, length(public_test) AS test_size FROM snapshots WHERE snapshot_id=?", (snapshot.snapshot_id,),
        ).fetchone()
        if row is None or row["scope_key"] != key:
            raise VaultError("vault_snapshot_scope_or_missing")
        if not 1 <= row["code_size"] <= MAX_FILE_BYTES or not 1 <= row["test_size"] <= MAX_FILE_BYTES:
            raise VaultIntegrityError("vault_snapshot_size")
        calculator, public_test = connection.execute(
            "SELECT calculator, public_test FROM snapshots WHERE snapshot_id=?", (snapshot.snapshot_id,),
        ).fetchone()
        if (
            type(calculator) is not bytes or type(public_test) is not bytes
            or _digest(public_test) != PUBLIC_TEST_SHA256
            or self._snapshot_ref(scope, calculator, public_test) != snapshot
            or row["content_hash"] != snapshot.content_hash
        ):
            raise VaultIntegrityError("vault_snapshot_hash")
        return {CALCULATOR_PATH: calculator, PUBLIC_TEST_PATH: public_test}

    def read_snapshot(self, scope: VaultScope, snapshot: SnapshotRef) -> dict[str, bytes]:
        with self._transaction() as connection:
            return self._read_snapshot(connection, scope, snapshot)

    def read_file(self, scope: VaultScope, snapshot: SnapshotRef, path: str) -> bytes:
        if path not in (CALCULATOR_PATH, PUBLIC_TEST_PATH):
            raise VaultError("vault_path_not_allowed")
        return self.read_snapshot(scope, snapshot)[path]

    @staticmethod
    def _validate_plan(request: _StoredRequest, plan: VaultPlan) -> None:
        if (
            request.identity.attempt_id != request.fence.attempt_id
            or plan.grant.run_id != request.run_id
            or plan.grant.project_id != plan.project_id
            or plan.grant.subject_id not in (request.session_id, plan.worker_agent_id)
            or plan.grant.grant_id != request.grant_id
            or plan.grant.revocation_state != "active"
            or request.tool_name not in plan.grant.tool_capabilities
            or request.deadline_at > plan.grant.expires_at
        ):
            raise VaultError("vault_plan_scope_mismatch")
        arguments_hash = _digest(_json({
            "tool_name": request.tool_name, "arguments": request.arguments,
        }).encode("ascii"))
        if request.identity.arguments_hash != arguments_hash:
            raise VaultIntegrityError("vault_request_arguments_hash")

    def _prepared(self, connection: sqlite3.Connection, operation_id: str) -> tuple[_StoredRequest, VaultPlan, str]:
        row = self._bounded_row(connection, "requests", "operation_id", operation_id, ("payload", "plan"))
        if row is None:
            raise VaultError("vault_request_not_prepared")
        for name, hash_name in (("payload", "digest"), ("plan", "plan_digest")):
            if len(row[name].encode("utf-8")) > MAX_METADATA_BYTES or _digest(row[name].encode("ascii")) != row[hash_name]:
                raise VaultIntegrityError("vault_request_metadata_hash")
        try:
            request = _StoredRequest.model_validate_json(row["payload"])
            plan = VaultPlan.model_validate_json(row["plan"])
            self._validate_plan(request, plan)
        except (ValueError, TypeError) as exc:
            raise VaultIntegrityError("vault_request_metadata") from exc
        if request.identity.operation_id != operation_id or row["scope_key"] != self._scope(connection, request.scope):
            raise VaultIntegrityError("vault_request_scope")
        self._read_snapshot(connection, request.scope, request.snapshot)
        return request, plan, row["digest"]

    def prepare_request(self, request: ExecutionRequest, plan: VaultPlan) -> None:
        request = ExecutionRequest.model_validate(request)
        plan = VaultPlan.model_validate(plan)
        payload, plan_json = _json(request), _json(plan)
        stored = _StoredRequest.model_validate_json(payload)
        self._validate_plan(stored, plan)
        with self._transaction(write=True) as connection:
            key = self._scope(connection, stored.scope)
            self._not_revoked(connection, stored.scope)
            files = self._read_snapshot(connection, stored.scope, stored.snapshot)
            if sum(map(len, files.values())) > stored.max_workspace_bytes:
                raise VaultError("vault_workspace_limit")
            row = self._bounded_row(connection, "requests", "operation_id", stored.identity.operation_id, ("payload", "plan"))
            if row is not None:
                self._prepared(connection, stored.identity.operation_id)
                if row["payload"] != payload or row["plan"] != plan_json:
                    raise VaultConflict("vault_request_replay_conflict")
                return
            if connection.execute("SELECT COUNT(*) FROM requests WHERE scope_key=?", (key,)).fetchone()[0] >= MAX_JOBS_PER_SCOPE:
                raise VaultError("vault_request_limit")
            connection.execute(
                "INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?)",
                (stored.identity.operation_id, key, payload, _digest(payload.encode("ascii")), plan_json, _digest(plan_json.encode("ascii"))),
            )

    def _exact_request(self, connection: sqlite3.Connection, request: ExecutionRequest) -> tuple[_StoredRequest, VaultPlan, str]:
        request = ExecutionRequest.model_validate(request)
        stored, plan, digest = self._prepared(connection, request.identity.operation_id)
        if _digest(_json(request).encode("ascii")) != digest:
            raise VaultConflict("vault_request_replay_conflict")
        return stored, plan, digest

    def _candidate(self, connection: sqlite3.Connection, scope: VaultScope, operation_id: str) -> VaultCandidate:
        row = self._bounded_row(connection, "candidates", "operation_id", operation_id, ("payload",))
        if row is None or row["scope_key"] != self._scope(connection, scope):
            raise VaultError("vault_candidate_scope_or_missing")
        if len(row["payload"].encode("ascii")) > MAX_METADATA_BYTES or _digest(row["payload"].encode("ascii")) != row["digest"]:
            raise VaultIntegrityError("vault_candidate_metadata")
        candidate = VaultCandidate.model_validate_json(row["payload"])
        files = self._read_snapshot(connection, scope, candidate.snapshot)
        if (
            candidate.scope != scope or candidate.operation_id != operation_id
            or candidate.content_hash != _digest(files[CALCULATOR_PATH])
            or candidate.artifact_id != _id("artifact", _scope_key(scope), operation_id, candidate.content_hash)
            or row["artifact_id"] != candidate.artifact_id
            or candidate.size_bytes != len(files[CALCULATOR_PATH])
            or candidate.workspace_bytes != sum(map(len, files.values()))
        ):
            raise VaultIntegrityError("vault_candidate_identity")
        return candidate

    def seal_candidate(self, scope: VaultScope, operation_id: str, calculator: bytes) -> VaultCandidate:
        with self._transaction(write=True) as connection:
            request, _plan, _hash = self._prepared(connection, operation_id)
            if request.scope != scope or request.tool_name != "fs.write":
                raise VaultError("vault_candidate_origin")
            self._not_revoked(connection, scope)
            job = self._find_job(connection, _id("job", _scope_key(scope), operation_id))
            if job is None:
                raise VaultError("vault_job_not_claimed")
            existing = connection.execute("SELECT 1 FROM candidates WHERE operation_id=?", (operation_id,)).fetchone()
            if existing:
                candidate = self._candidate(connection, scope, operation_id)
                if type(calculator) is not bytes or _digest(calculator) != candidate.content_hash:
                    raise VaultConflict("vault_candidate_replay_conflict")
                return candidate
            if job.state != "uncertain" or job.cancel_requested:
                raise VaultError("vault_candidate_job_closed")
            snapshot = self._seal(connection, scope, calculator)
            if len(calculator) + len(self._public_test) > request.max_workspace_bytes:
                raise VaultError("vault_workspace_limit")
            candidate = VaultCandidate(
                scope=scope, operation_id=operation_id, snapshot=snapshot,
                artifact_id=_id("artifact", _scope_key(scope), operation_id, _digest(calculator)),
                content_hash=_digest(calculator), size_bytes=len(calculator),
                workspace_bytes=len(calculator) + len(self._public_test),
            )
            payload = _json(candidate)
            connection.execute("INSERT INTO candidates VALUES (?, ?, ?, ?, ?)", (
                operation_id, _scope_key(scope), candidate.artifact_id, payload, _digest(payload.encode("ascii")),
            ))
            return candidate

    def _verify_export(self, connection: sqlite3.Connection, job: VaultJob) -> None:
        if job.export is None:
            return
        evidence = job.export
        candidate = self._candidate(connection, job.scope, job.identity.operation_id)
        result = job.observation.result
        if (
            job.state != "terminal" or job.cleanup_ok is not True or job.cancel_requested
            or result is None or not result.ok
            or result.artifact_ids != (candidate.artifact_id,)
            or evidence.identity != job.identity or evidence.fence != job.fence
            or evidence.job_id != job.job_id or evidence.run_id != job.run_id
            or evidence.session_id != job.session_id or evidence.grant_id != job.grant_id
            or evidence.input_snapshot != job.snapshot or evidence.output_snapshot != candidate.snapshot
            or evidence.workspace_bytes != candidate.workspace_bytes
            or evidence.source_claim_revision != job.plan.source_claim_revision
            or evidence.source_input_revision != job.plan.source_input_revision
            or len(evidence.artifacts) != 1
        ):
            raise VaultIntegrityError("vault_export_identity")
        entry = evidence.artifacts[0]
        artifact = entry.artifact
        if (
            artifact.artifact_id != candidate.artifact_id or artifact.content_hash != candidate.content_hash
            or entry.size_bytes != candidate.size_bytes
            or artifact.run_id != job.run_id or artifact.creation_attempt_id != job.scope.attempt_id
            or artifact.generation != job.scope.generation or artifact.project_id != job.plan.project_id
            or artifact.owner_id != job.plan.owner_id or artifact.base_revision != job.snapshot
        ):
            raise VaultIntegrityError("vault_export_artifact")

    def _find_job(self, connection: sqlite3.Connection, job_id: str) -> VaultJob | None:
        row = self._bounded_row(connection, "jobs", "job_id", job_id, ("payload",))
        if row is None:
            return None
        if len(row["payload"].encode("ascii")) > MAX_METADATA_BYTES or _digest(row["payload"].encode("ascii")) != row["digest"]:
            raise VaultIntegrityError("vault_job_metadata_hash")
        job = VaultJob.model_validate_json(row["payload"])
        request, plan, digest = self._prepared(connection, row["operation_id"])
        if (
            job.job_id != job_id or job.job_id != _id("job", _scope_key(request.scope), request.identity.operation_id)
            or row["scope_key"] != _scope_key(request.scope) or job.scope != request.scope
            or job.identity != request.identity or job.fence != request.fence or job.run_id != request.run_id
            or job.session_id != request.session_id or job.grant_id != request.grant_id
            or job.snapshot != request.snapshot or job.plan != plan or job.request_hash != digest
        ):
            raise VaultIntegrityError("vault_job_scope")
        self._validate_outcome(job, request)
        self._verify_export(connection, job)
        return job

    @staticmethod
    def _validate_outcome(job: VaultJob, request: _StoredRequest) -> None:
        result = job.observation.result
        if result is not None:
            if result.ok and (job.cleanup_ok is not True or job.cancel_requested):
                raise VaultError("vault_success_without_cleanup_or_authority")
            if result.artifact_ids and job.export is None:
                raise VaultError("vault_artifacts_without_export")
            if len((result.stdout or "").encode("utf-8")) + len((result.stderr or "").encode("utf-8")) > request.max_output_bytes:
                raise VaultError("vault_output_limit")
        if job.check_executed and (
            request.tool_name != "python.exec" or job.state != "terminal"
            or job.cleanup_ok is not True or result is None or result.exit_code is None
            or result.timed_out is True
        ):
            raise VaultError("vault_check_without_observed_exit")

    @staticmethod
    def _save_job(connection: sqlite3.Connection, job: VaultJob, *, create: bool = False) -> None:
        payload = _json(job)
        digest = _digest(payload.encode("ascii"))
        if create:
            connection.execute(
                "INSERT INTO jobs(job_id, operation_id, scope_key, payload, digest) VALUES (?, ?, ?, ?, ?)",
                (job.job_id, job.identity.operation_id, _scope_key(job.scope), payload, digest),
            )
        else:
            connection.execute("UPDATE jobs SET payload=?, digest=? WHERE job_id=?", (payload, digest, job.job_id))

    def claim_job(self, request: ExecutionRequest) -> tuple[VaultJob, bool]:
        with self._transaction(write=True) as connection:
            stored, plan, digest = self._exact_request(connection, request)
            job_id = _id("job", _scope_key(stored.scope), stored.identity.operation_id)
            existing = self._find_job(connection, job_id)
            if existing is not None:
                return existing, False
            self._not_revoked(connection, stored.scope)
            job = VaultJob(
                scope=stored.scope, job_id=job_id, identity=stored.identity, fence=stored.fence,
                run_id=stored.run_id, session_id=stored.session_id, grant_id=stored.grant_id,
                snapshot=stored.snapshot, request_hash=digest, plan=plan, state="uncertain",
                observation=JobObservation(
                    job_id=job_id, operation_id=stored.identity.operation_id, fence=stored.fence,
                    state="unknown", termination_confirmed=False, observed_at=datetime.now(UTC), result=None,
                ),
            )
            self._save_job(connection, job, create=True)
            return job, True

    def lookup_request(self, request: ExecutionRequest) -> VaultJob | None:
        with self._transaction() as connection:
            stored, _plan, _digest_value = self._exact_request(connection, request)
            return self._find_job(connection, _id("job", _scope_key(stored.scope), stored.identity.operation_id))

    def find_job(self, job_id: str) -> VaultJob | None:
        """Host-private ExecutorPort inspection; never expose as an API lookup."""
        with self._transaction() as connection:
            return self._find_job(connection, job_id)

    def get_job(self, scope: VaultScope, job_id: str) -> VaultJob | None:
        with self._transaction() as connection:
            self._scope(connection, scope)
            job = self._find_job(connection, job_id)
            if job is not None and job.scope != scope:
                raise VaultError("vault_job_scope_mismatch")
            return job

    def request_cancel(self, job_id: str) -> VaultJob:
        with self._transaction(write=True) as connection:
            job = self._find_job(connection, job_id)
            if job is None:
                raise VaultError("vault_job_missing")
            if job.state == "terminal" or job.cancel_requested:
                return job
            job = job.model_copy(update={"cancel_requested": True})
            self._save_job(connection, job)
            return job

    @staticmethod
    def _not_revoked(connection: sqlite3.Connection, scope: VaultScope) -> None:
        if connection.execute("SELECT 1 FROM revoked_scopes WHERE scope_key=?", (_scope_key(scope),)).fetchone():
            raise VaultError("vault_scope_revoked")

    def scope_revoked(self, scope: VaultScope) -> bool:
        with self._transaction() as connection:
            key = self._scope(connection, scope)
            return connection.execute("SELECT 1 FROM revoked_scopes WHERE scope_key=?", (key,)).fetchone() is not None

    def revoke_scope(self, scope: VaultScope) -> None:
        """Persist denial and cancellation intent; never invent termination."""
        with self._transaction(write=True) as connection:
            key = self._scope(connection, scope, create=True)
            connection.execute(
                "INSERT OR IGNORE INTO revoked_scopes VALUES (?, ?)", (key, datetime.now(UTC).isoformat()),
            )
            for row in connection.execute("SELECT job_id FROM jobs WHERE scope_key=?", (key,)).fetchall():
                job = self._find_job(connection, row["job_id"])
                if job is not None and job.state != "terminal" and not job.cancel_requested:
                    self._save_job(connection, job.model_copy(update={"cancel_requested": True}))

    def commit_job(
        self, request: ExecutionRequest, observation: JobObservation, *,
        cleanup_ok: bool | None, export: ExportEvidence | None = None,
        check_executed: bool = False,
    ) -> VaultJob:
        with self._transaction(write=True) as connection:
            stored, _plan, _digest_value = self._exact_request(connection, request)
            job = self._find_job(connection, _id("job", _scope_key(stored.scope), stored.identity.operation_id))
            if job is None:
                raise VaultError("vault_job_not_claimed")
            updated = job.model_copy(update={
                "observation": observation, "state": "terminal" if observation.state == "ended" else "uncertain",
                "cleanup_ok": cleanup_ok, "export": export, "check_executed": check_executed,
            })
            self._validate_outcome(updated, stored)
            self._verify_export(connection, updated)
            if job.state == "terminal":
                if updated != job:
                    raise VaultConflict("vault_terminal_replay_conflict")
                return job
            self._save_job(connection, updated)
            return updated

    def get_export(self, scope: VaultScope, job_id: str) -> ExportEvidence | None:
        job = self.get_job(scope, job_id)
        return None if job is None else job.export

    def current_snapshot(self, scope: VaultScope) -> SnapshotRef:
        """Only a successful committed export advances the execution input."""
        with self._transaction() as connection:
            key = self._scope(connection, scope)
            rows = connection.execute("SELECT job_id FROM jobs WHERE scope_key=? ORDER BY sequence DESC", (key,)).fetchall()
            for row in rows:
                job = self._find_job(connection, row["job_id"])
                if job is not None and job.export is not None:
                    return job.export.output_snapshot
            base = self._snapshot_ref(scope, self._initial, self._public_test)
            self._read_snapshot(connection, scope, base)
            return base
