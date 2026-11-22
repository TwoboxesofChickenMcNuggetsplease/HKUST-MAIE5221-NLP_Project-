"""Host-private durable jobs and immutable bytes for the opt-in Python exporter.

The host chooses a database *outside* every tool workspace. Output names are SQL
keys, never filenames to open. The journal does not publish v1 artifacts or
touch control-plane SQLite; only ExportRuntimeConfig's owner may do that.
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
from typing import NamedTuple

from pydantic import TypeAdapter

from macp.contracts.domain import AgentId, ContractModel, Grant, NonNegativeInt, RunId
from macp.contracts.ports import ExecutionFence, ExecutionRequest, JobObservation
from macp.sandbox.policy import validate_relative_path

_APP = 0x4D50584A  # MPXJ; refuse to adopt a control DB or unrelated SQLite file.
_META = 512 * 1024
_FILE = 8 * 1024 * 1024
_COUNT = 16


class PythonExportPlan(NamedTuple):
    grant: Grant
    root_agent_id: str
    source_claim_revision: int
    source_input_revision: int


class _Plan(ContractModel):
    grant: Grant
    root_agent_id: AgentId
    source_claim_revision: NonNegativeInt
    source_input_revision: NonNegativeInt


def _json(model: ContractModel) -> str:
    data = json.dumps(
        model.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    if len(data) > _META:
        raise ValueError("python_export_metadata_limit")
    return data


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _scope(run_id: str, fence: ExecutionFence) -> str:
    return f"{run_id}:{fence.task_id}:{fence.attempt_id}:{fence.generation}"


def _job_id(operation_id: str) -> str:
    from macp.runtime.engine import stable_id

    return stable_id("job", "python-export/1:" + operation_id)


def _paths(request: ExecutionRequest) -> tuple[str, ...]:
    paths = getattr(request.arguments, "artifact_paths", None)
    if (
        type(paths) is not tuple
        or len(paths) > _COUNT
        or any(type(p) is not str or "/".join(validate_relative_path(p)) != p for p in paths)
        or len({os.path.normcase(p) for p in paths}) != len(paths)
    ):
        raise ValueError("python_export_declared_paths")
    return paths


def _plain(path: Path) -> None:
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("python_export_linked_path")
        if part == path and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError("python_export_database_type")


class PythonExportJournal:
    """One connection per transaction: execution and owner inspection can use different threads."""

    def __init__(self, path: Path):
        self._path = Path(path).absolute()
        if ".." in self._path.parts or not self._path.name:
            raise ValueError("python_export_private_file_required")
        _plain(self._path)
        self._path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        _plain(self._path)
        try:
            fd = os.open(
                self._path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
        except FileExistsError:
            pass
        else:
            os.close(fd)
        with self._tx(write=True, initialize=True) as db:
            app = db.execute("PRAGMA application_id").fetchone()[0]
            if app == _APP and db.execute("PRAGMA user_version").fetchone()[0] == 1:
                return
            if app or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("python_export_database_identity")
            db.execute(f"PRAGMA application_id={_APP}")
            db.execute("PRAGMA user_version=1")
            db.execute("CREATE TABLE revoked(scope TEXT PRIMARY KEY)")
            db.execute(
                "CREATE TABLE requests(op TEXT PRIMARY KEY, run TEXT NOT NULL, scope TEXT NOT NULL, "
                "request TEXT NOT NULL, plan TEXT NOT NULL, seal TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE jobs(job TEXT PRIMARY KEY, op TEXT UNIQUE NOT NULL REFERENCES requests(op), "
                "observation TEXT NOT NULL, seal TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE files(job TEXT NOT NULL REFERENCES jobs(job), path TEXT NOT NULL, "
                "content BLOB NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(job,path))"
            )

    @contextmanager
    def _tx(self, *, write: bool = False, initialize: bool = False) -> Iterator[sqlite3.Connection]:
        _plain(self._path)
        if os.name != "nt" and self._path.stat().st_mode & 0o077:
            raise ValueError("python_export_database_not_private")
        for suffix in ("-journal", "-wal", "-shm"):
            _plain(Path(str(self._path) + suffix))
        db = sqlite3.connect(
            self._path.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None
        )
        try:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _FILE + _META)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if not initialize and (
                db.execute("PRAGMA application_id").fetchone()[0] != _APP
                or db.execute("PRAGMA user_version").fetchone()[0] != 1
            ):
                raise ValueError("python_export_database_identity")
            yield db
            db.commit()
        finally:
            db.close()  # an uncommitted transaction is rolled back

    @staticmethod
    def _revoked(db, scope: str) -> bool:
        return db.execute("SELECT 1 FROM revoked WHERE scope=?", (scope,)).fetchone() is not None

    @staticmethod
    def _plan(db, request: ExecutionRequest) -> _Plan | None:
        raw = _json(request)
        row = db.execute(
            "SELECT plan,seal FROM requests WHERE op=? AND run=? AND scope=? AND request=? "
            "AND length(CAST(plan AS BLOB))<=? AND length(seal)=64",
            (
                request.identity.operation_id,
                request.run_id,
                _scope(request.run_id, request.fence),
                raw,
                _META,
            ),
        ).fetchone()
        if row is None:
            return None
        if _digest((raw + "\0" + row[0]).encode("ascii")) != row[1]:
            raise ValueError("python_export_request_integrity")
        return _Plan.model_validate_json(row[0])

    def prepare(
        self,
        request: ExecutionRequest,
        grant: Grant,
        root_agent_id: str,
        *,
        source_claim_revision: int,
        source_input_revision: int,
    ) -> None:
        request = ExecutionRequest.model_validate(request)
        _paths(request)
        plan = _Plan(
            grant=grant,
            root_agent_id=root_agent_id,
            source_claim_revision=source_claim_revision,
            source_input_revision=source_input_revision,
        )
        if (
            request.grant_id != grant.grant_id
            or request.run_id != grant.run_id
            or grant.revocation_state != "active"
            or request.tool_name not in grant.tool_capabilities
            or request.deadline_at > grant.expires_at
        ):
            raise ValueError("python_export_plan_scope")
        scope = _scope(request.run_id, request.fence)
        raw, policy = _json(request), _json(plan)
        with self._tx(write=True) as db:
            if self._revoked(db, scope):
                raise ValueError("python_export_revoked")
            db.execute(
                "INSERT INTO requests VALUES(?,?,?,?,?,?) ON CONFLICT(op) DO NOTHING",
                (
                    request.identity.operation_id,
                    request.run_id,
                    scope,
                    raw,
                    policy,
                    _digest((raw + "\0" + policy).encode("ascii")),
                ),
            )
            if self._plan(db, request) != plan:
                raise ValueError("python_export_request_conflict")

    def plan(self, request: ExecutionRequest) -> PythonExportPlan | None:
        with self._tx() as db:
            if self._revoked(db, _scope(request.run_id, request.fence)):
                return None
            row = self._plan(db, request)
            return (
                None
                if row is None
                else PythonExportPlan(
                    row.grant,
                    row.root_agent_id,
                    row.source_claim_revision,
                    row.source_input_revision,
                )
            )

    @staticmethod
    def _job(db, job_id: str) -> tuple[JobObservation, str] | None:
        row = db.execute(
            "SELECT j.observation,j.seal,r.op,r.run,r.scope FROM jobs j JOIN requests r ON j.op=r.op "
            "WHERE j.job=? AND length(CAST(j.observation AS BLOB))<=? AND length(j.seal)=64",
            (job_id, _META),
        ).fetchone()
        if row is None:
            return None
        raw, seal, op, run, scope = row
        if _digest(raw.encode("ascii")) != seal:
            raise ValueError("python_export_observation_integrity")
        obs = JobObservation.model_validate_json(raw)
        if (
            obs.operation_id != op
            or obs.job_id != job_id
            or job_id != _job_id(op)
            or _scope(run, obs.fence) != scope
        ):
            raise ValueError("python_export_observation_scope")
        return obs, scope

    def claim(self, request: ExecutionRequest) -> tuple[JobObservation, bool]:
        op = request.identity.operation_id
        job = _job_id(op)
        with self._tx(write=True) as db:
            if (
                self._revoked(db, _scope(request.run_id, request.fence))
                or self._plan(db, request) is None
            ):
                raise ValueError("python_export_unprepared_or_revoked")
            existing = self._job(db, job)
            if existing is not None:
                return existing[0], False
            unknown = JobObservation(
                job_id=job,
                operation_id=op,
                fence=request.fence,
                state="unknown",
                termination_confirmed=False,
                observed_at=datetime.now(UTC),
                result=None,
            )
            raw = _json(unknown)
            db.execute(
                "INSERT INTO jobs VALUES(?,?,?,?)", (job, op, raw, _digest(raw.encode("ascii")))
            )
            return unknown, True

    @staticmethod
    def _files(db, request, obs) -> dict[str, bytes]:
        expected = _paths(request) if obs.result is not None and obs.result.ok else ()
        rows = db.execute(
            "SELECT substr(path,1,4097),length(content) FROM files WHERE job=? LIMIT ?",
            (obs.job_id, _COUNT + 1),
        ).fetchall()
        if (
            len(rows) != len(expected)
            or set(expected) != {p for p, _ in rows}
            or any(size > _FILE for _, size in rows)
            or sum(size for _, size in rows) > request.max_workspace_bytes
        ):
            raise ValueError("python_export_file_manifest")
        result = {}
        for path in expected:
            data, digest = db.execute(
                "SELECT content,substr(digest,1,65) FROM files WHERE job=? AND path=?",
                (obs.job_id, path),
            ).fetchone()
            if type(data) is not bytes or _digest(data) != digest:
                raise ValueError("python_export_file_integrity")
            result[path] = data
        return result

    def finish(
        self, request: ExecutionRequest, observed: JobObservation, outputs: dict[str, bytes]
    ) -> JobObservation:
        observed = JobObservation.model_validate(observed)
        if (
            observed.operation_id != request.identity.operation_id
            or observed.fence != request.fence
            or observed.job_id != _job_id(observed.operation_id)
            or observed.state != "ended"
            or type(outputs) is not dict
            or len(outputs) > _COUNT
        ):
            raise ValueError("python_export_terminal_scope")
        files = outputs.copy()
        success = observed.result is not None and observed.result.ok
        paths = _paths(request) if success else ()
        ids = observed.result.artifact_ids if observed.result is not None else ()
        if (
            any(type(path) is not str for path in files)
            or set(files) != set(paths)
            or len(files) != len(ids)
            or any(type(b) is not bytes or len(b) > _FILE for b in files.values())
            or sum(map(len, files.values())) > request.max_workspace_bytes
        ):
            raise ValueError("python_export_terminal_manifest")
        with self._tx(write=True) as db:
            existing = self._job(db, observed.job_id)
            if existing is None or self._plan(db, request) is None:
                raise ValueError("python_export_job_not_claimed")
            prior, scope = existing
            if prior.state == "ended":
                if prior != observed or self._files(db, request, prior) != files:
                    raise ValueError("python_export_terminal_conflict")
                return prior
            if self._revoked(db, scope) and success:
                return prior  # never turn a revoked result into a successful export
            raw = _json(observed)
            db.executemany(
                "INSERT INTO files VALUES(?,?,?,?)",
                ((observed.job_id, p, b, _digest(b)) for p, b in files.items()),
            )
            db.execute(
                "UPDATE jobs SET observation=?,seal=? WHERE job=?",
                (raw, _digest(raw.encode("ascii")), observed.job_id),
            )
            return observed

    def inspect(self, job_id: str) -> JobObservation:
        with self._tx() as db:
            result = self._job(db, job_id)
            if result is None:
                raise ValueError("python_export_job_unknown")
            return result[0]

    def read(self, request: ExecutionRequest, observed: JobObservation) -> dict[str, bytes] | None:
        with self._tx() as db:
            if (
                observed.state != "ended"
                or observed.result is None
                or not observed.result.ok
                or observed.operation_id != request.identity.operation_id
                or observed.fence != request.fence
                or self._revoked(db, _scope(request.run_id, request.fence))
                or self._plan(db, request) is None
            ):
                return None
            result = self._job(db, observed.job_id)
            return (
                None
                if result is None or result[0] != observed
                else self._files(db, request, observed)
            )

    def revoke(self, run_id: str, fence: ExecutionFence) -> None:
        scope = _scope(
            TypeAdapter(RunId).validate_python(run_id), ExecutionFence.model_validate(fence)
        )
        with self._tx(write=True) as db:
            db.execute("INSERT OR IGNORE INTO revoked VALUES(?)", (scope,))

    def cancel(self, job_id: str) -> JobObservation:
        with self._tx(write=True) as db:
            result = self._job(db, job_id)
            if result is None:
                raise ValueError("python_export_job_unknown")
            obs, scope = result
            if obs.state != "ended":
                db.execute("INSERT OR IGNORE INTO revoked VALUES(?)", (scope,))
            return obs  # a revocation request alone never proves process termination
