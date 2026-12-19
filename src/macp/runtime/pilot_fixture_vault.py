"""Fixture-specific overlay on the frozen Week 2 vault and its evidence journal.

The SQLite row formats and job logic are inherited. A distinct application ID
prevents a display-name vault from being reopened as an inclusive-sum vault.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from macp.contracts.domain import SnapshotRef
from macp.runtime.fixture_catalog import fixture_spec
from macp.runtime.fixture_vault import (
    MAX_FILE_BYTES,
    MAX_METADATA_BYTES,
    VaultCandidate,
    VaultConflict,
    VaultError,
    VaultIntegrityError,
    VaultScope,
    _digest,
    _id,
    _json,
    _plain_path,
    _read_fixed,
    _scope_key,
)
from macp.runtime.fixture_vault import (
    FixtureVault as LegacyVault,
)


def snapshot_ref(scope: VaultScope, source: bytes, public_test: bytes, *, fixture_id: str) -> SnapshotRef:
    spec = fixture_spec(fixture_id)
    content_hash = _digest(_json({
        spec.source_path: _digest(source), spec.public_test: _digest(public_test),
    }).encode("ascii"))
    return SnapshotRef(
        snapshot_id=_id("snapshot", _scope_key(scope), content_hash),
        content_hash=content_hash, revision=spec.revision,
    )


class FixtureVault(LegacyVault):
    """A vault has one immutable fixture identity, including across restarts."""

    def __init__(
        self, root: Path, *, fixture_id: str = "inclusive-sum", manifest_path: Path | None = None,
    ) -> None:
        self.spec = spec = fixture_spec(fixture_id)
        manifest = manifest_path or (
            Path(__file__).resolve().parents[3] / "tests/data/repair_fixtures/manifest.json"
        )
        manifest = manifest.absolute()
        payload = json.loads(_read_fixed(manifest, MAX_METADATA_BYTES))
        entries = [entry for entry in payload["fixtures"] if entry.get("id") == spec.fixture_id]
        expected = {
            "initial/" + spec.source_path: spec.initial_sha256,
            spec.public_test: spec.test_sha256,
        }
        if (len(entries) != 1 or entries[0].get("public_test") != spec.public_test
                or entries[0].get("objective") != spec.objective
                or any(entries[0].get("sha256", {}).get(name) != sha for name, sha in expected.items())):
            raise VaultIntegrityError("vault_fixture_manifest_mismatch")
        fixture = manifest.parent / spec.fixture_id
        self._initial = _read_fixed(fixture / "initial" / spec.source_path, MAX_FILE_BYTES)
        self._public_test = _read_fixed(fixture / spec.public_test, MAX_FILE_BYTES)
        if _digest(self._initial) != spec.initial_sha256 or _digest(self._public_test) != spec.test_sha256:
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
            if application_id not in (0, spec.vault_application_id):
                raise VaultIntegrityError("vault_database_identity")
            if application_id == 0:
                if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                    raise VaultIntegrityError("vault_database_not_empty")
                connection.execute(f"PRAGMA application_id={spec.vault_application_id}")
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
                "CREATE TABLE IF NOT EXISTS review_bases (scope_key TEXT PRIMARY KEY REFERENCES scopes(scope_key), source_job TEXT NOT NULL REFERENCES jobs(job_id), snapshot_id TEXT NOT NULL REFERENCES snapshots(snapshot_id))",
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
                connection.execute("PRAGMA application_id").fetchone()[0] != self.spec.vault_application_id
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


    def _snapshot_ref(self, scope: VaultScope, source: bytes, public_test: bytes) -> SnapshotRef:
        return snapshot_ref(scope, source, public_test, fixture_id=self.spec.fixture_id)

    def _reviewed(self, db: sqlite3.Connection, scope: VaultScope) -> tuple[SnapshotRef, str] | None:
        row = db.execute("SELECT source_job,snapshot_id FROM review_bases WHERE scope_key=?",
                         (self._scope(db, scope),)).fetchone()
        if row is None:
            return None
        old = self._find_job(db, row["source_job"])
        if (old is None or old.scope.run_id != scope.run_id or old.scope.task_id == scope.task_id
                or old.scope.attempt_id == scope.attempt_id or old.export is None or old.cancel_requested):
            raise VaultIntegrityError("vault_review_source_mismatch")
        original = self._read_snapshot(db, old.scope, old.export.output_snapshot)
        ref = self._snapshot_ref(scope, original[self.spec.source_path], self._public_test)
        if (ref.snapshot_id != row["snapshot_id"] or ref.content_hash != old.export.output_snapshot.content_hash
                or self._read_snapshot(db, scope, ref) != original):
            raise VaultIntegrityError("vault_review_base_mismatch")
        return ref, old.export.artifacts[0].artifact.content_hash

    def seed_reviewed_candidate(
        self, new_scope: VaultScope, previous_scope: VaultScope, previous_snapshot: SnapshotRef,
    ) -> SnapshotRef:
        """Start the authorized rework from the prior committed write export, never a caller's bytes."""
        if (new_scope.run_id != previous_scope.run_id or new_scope.task_id == previous_scope.task_id
                or new_scope.attempt_id == previous_scope.attempt_id):
            raise VaultError("vault_review_scope_mismatch")
        with self._transaction(write=True) as db:
            old_key = self._scope(db, previous_scope)
            key = self._scope(db, new_scope, create=True)
            self._not_revoked(db, new_scope)
            self._not_revoked(db, previous_scope)
            for row in db.execute("SELECT job_id FROM jobs WHERE scope_key=?", (old_key,)):
                old = self._find_job(db, row["job_id"])
                if (old.export is not None and not old.cancel_requested
                        and old.export.output_snapshot == previous_snapshot):
                    break
            else:
                raise VaultError("vault_review_candidate_not_exported")
            stored = db.execute("SELECT source_job FROM review_bases WHERE scope_key=?", (key,)).fetchone()
            if stored is None:
                if db.execute("SELECT 1 FROM snapshots WHERE scope_key=? LIMIT 1", (key,)).fetchone():
                    raise VaultConflict("vault_review_base_already_admitted")
                files = self._read_snapshot(db, previous_scope, previous_snapshot)
                ref = self._seal(db, new_scope, files[self.spec.source_path])
                db.execute("INSERT INTO review_bases VALUES (?, ?, ?)", (key, old.job_id, ref.snapshot_id))
            elif stored["source_job"] != old.job_id:
                raise VaultConflict("vault_review_base_already_admitted")
            return self._reviewed(db, new_scope)[0]

    def reviewed_base_sha256(self, scope: VaultScope, snapshot: SnapshotRef) -> str | None:
        with self._transaction() as db:
            reviewed = self._reviewed(db, scope)
            if reviewed is None:
                return None
            if reviewed[0] != snapshot:
                raise VaultError("vault_review_snapshot_mismatch")
            return reviewed[1]

    def ensure_base(self, scope: VaultScope) -> SnapshotRef:
        with self._transaction(write=True) as db:
            self._scope(db, scope, create=True)
            self._not_revoked(db, scope)
            reviewed = self._reviewed(db, scope)
            return reviewed[0] if reviewed else self._seal(db, scope, self._initial)

    def current_snapshot(self, scope: VaultScope) -> SnapshotRef:
        with self._transaction() as db:
            key = self._scope(db, scope)
            for row in db.execute("SELECT job_id FROM jobs WHERE scope_key=? ORDER BY sequence DESC", (key,)):
                job = self._find_job(db, row["job_id"])
                if job.export is not None:
                    return job.export.output_snapshot
            reviewed = self._reviewed(db, scope)
            if reviewed:
                return reviewed[0]
            base = self._snapshot_ref(scope, self._initial, self._public_test)
            self._read_snapshot(db, scope, base)
            return base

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
            or _digest(public_test) != self.spec.test_sha256
            or self._snapshot_ref(scope, calculator, public_test) != snapshot
            or row["content_hash"] != snapshot.content_hash
        ):
            raise VaultIntegrityError("vault_snapshot_hash")
        return {self.spec.source_path: calculator, self.spec.public_test: public_test}


    def read_file(self, scope: VaultScope, snapshot: SnapshotRef, path: str) -> bytes:
        if path not in (self.spec.source_path, self.spec.public_test):
            raise VaultError("vault_path_not_allowed")
        return self.read_snapshot(scope, snapshot)[path]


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
            or candidate.content_hash != _digest(files[self.spec.source_path])
            or candidate.artifact_id != _id("artifact", _scope_key(scope), operation_id, candidate.content_hash)
            or row["artifact_id"] != candidate.artifact_id
            or candidate.size_bytes != len(files[self.spec.source_path])
            or candidate.workspace_bytes != sum(map(len, files.values()))
        ):
            raise VaultIntegrityError("vault_candidate_identity")
        return candidate
