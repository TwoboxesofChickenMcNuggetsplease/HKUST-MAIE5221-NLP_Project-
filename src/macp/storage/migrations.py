"""Apply the versioned SQLite schema atomically without running external effects."""

from __future__ import annotations

import hashlib
import sqlite3

SCHEMA_VERSION = 1

_SCHEMA_V1 = (
    """CREATE TABLE runs (
        run_id TEXT NOT NULL PRIMARY KEY,
        project_id TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        root_task_id TEXT NOT NULL UNIQUE,
        root_ledger_id TEXT NOT NULL UNIQUE,
        data TEXT NOT NULL,
        FOREIGN KEY (root_task_id) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE grants (
        grant_id TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        parent_grant_id TEXT,
        data TEXT NOT NULL,
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (parent_grant_id) REFERENCES grants(grant_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE sessions (
        session_id TEXT NOT NULL PRIMARY KEY,
        agent_id TEXT NOT NULL UNIQUE,
        run_id TEXT NOT NULL,
        grant_id TEXT NOT NULL,
        parent_agent_id TEXT,
        data TEXT NOT NULL,
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (grant_id) REFERENCES grants(grant_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (parent_agent_id) REFERENCES sessions(agent_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE tasks (
        task_id TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        parent_task_id TEXT,
        assignee TEXT NOT NULL,
        grant_id TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK (revision >= 0),
        current_generation INTEGER NOT NULL CHECK (current_generation >= 0),
        state TEXT NOT NULL CHECK (state IN (
            'queued', 'running', 'waiting_for_children', 'waiting_for_message',
            'waiting_for_tool', 'waiting_for_human', 'validating', 'paused',
            'cancelling', 'succeeded', 'failed', 'cancelled'
        )),
        data TEXT NOT NULL,
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (parent_task_id) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (assignee) REFERENCES sessions(session_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (grant_id) REFERENCES grants(grant_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE task_dependencies (
        task_id TEXT NOT NULL,
        depends_on TEXT NOT NULL,
        PRIMARY KEY (task_id, depends_on),
        CHECK (task_id != depends_on),
        FOREIGN KEY (task_id) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (depends_on) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE attempts (
        attempt_id TEXT NOT NULL PRIMARY KEY,
        task_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK (generation >= 0),
        state TEXT NOT NULL CHECK (state IN ('pending', 'running', 'ended')),
        data TEXT NOT NULL,
        UNIQUE (task_id, generation),
        UNIQUE (attempt_id, task_id, generation),
        FOREIGN KEY (task_id) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (session_id) REFERENCES sessions(session_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE intake (
        project_id TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        client_request_id TEXT NOT NULL,
        request_hash TEXT NOT NULL,
        run_id TEXT NOT NULL,
        root_task_id TEXT NOT NULL,
        data TEXT NOT NULL,
        PRIMARY KEY (project_id, owner_id, client_request_id),
        UNIQUE (run_id, client_request_id),
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (root_task_id) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE ingress (
        source TEXT NOT NULL,
        external_event_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        client_request_id TEXT NOT NULL,
        PRIMARY KEY (source, external_event_id),
        FOREIGN KEY (project_id, owner_id, client_request_id)
            REFERENCES intake(project_id, owner_id, client_request_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE turns (
        attempt_id TEXT NOT NULL,
        turn_index INTEGER NOT NULL CHECK (turn_index >= 0),
        data TEXT NOT NULL,
        cursor TEXT NOT NULL,
        PRIMARY KEY (attempt_id, turn_index),
        FOREIGN KEY (attempt_id) REFERENCES attempts(attempt_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE operations (
        operation_id TEXT NOT NULL PRIMARY KEY,
        attempt_id TEXT NOT NULL,
        turn_index INTEGER NOT NULL CHECK (turn_index >= 0),
        command_index INTEGER NOT NULL CHECK (command_index >= 0),
        arguments_hash TEXT NOT NULL,
        task_id TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK (generation >= 0),
        data TEXT NOT NULL,
        UNIQUE (attempt_id, turn_index, command_index),
        FOREIGN KEY (attempt_id, turn_index) REFERENCES turns(attempt_id, turn_index)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (attempt_id, task_id, generation)
            REFERENCES attempts(attempt_id, task_id, generation)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE events (
        event_id TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        attempt_id TEXT,
        generation INTEGER CHECK (generation >= 0),
        aggregate_revision INTEGER NOT NULL CHECK (aggregate_revision >= 0),
        sequence INTEGER NOT NULL CHECK (sequence > 0),
        data TEXT NOT NULL,
        UNIQUE (run_id, sequence),
        CHECK ((attempt_id IS NULL) = (generation IS NULL)),
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (task_id) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (attempt_id, task_id, generation)
            REFERENCES attempts(attempt_id, task_id, generation)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE messages (
        message_id TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        task_id TEXT,
        channel_id TEXT NOT NULL,
        channel_sequence INTEGER NOT NULL CHECK (channel_sequence > 0),
        reply_to TEXT,
        data TEXT NOT NULL,
        UNIQUE (channel_id, channel_sequence),
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (task_id) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (reply_to) REFERENCES messages(message_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE outbox (
        dispatch_id TEXT NOT NULL PRIMARY KEY,
        event_id TEXT NOT NULL,
        operation_id TEXT NOT NULL,
        originating_attempt_id TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK (generation >= 0),
        run_id TEXT NOT NULL,
        destination_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN (
            'execute', 'deliver_message', 'deliver_handoff'
        )),
        state TEXT NOT NULL CHECK (state IN (
            'pending', 'claimed', 'delivered', 'withdrawn'
        )),
        claim_owner TEXT,
        claim_expires_at TEXT,
        claim_revision INTEGER NOT NULL CHECK (claim_revision >= 0),
        data TEXT NOT NULL,
        CHECK ((claim_owner IS NULL) = (claim_expires_at IS NULL)),
        CHECK (state != 'claimed' OR claim_owner IS NOT NULL),
        FOREIGN KEY (event_id) REFERENCES events(event_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (operation_id) REFERENCES operations(operation_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (originating_attempt_id) REFERENCES attempts(attempt_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE consumptions (
        consumer_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        data TEXT NOT NULL,
        PRIMARY KEY (consumer_id, message_id),
        FOREIGN KEY (message_id) REFERENCES messages(message_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE artifacts (
        artifact_id TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        creation_attempt_id TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK (generation >= 0),
        data TEXT NOT NULL,
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (creation_attempt_id) REFERENCES attempts(attempt_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE handoffs (
        handoff_id TEXT NOT NULL PRIMARY KEY,
        task_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK (generation >= 0),
        data TEXT NOT NULL,
        FOREIGN KEY (task_id) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (attempt_id) REFERENCES attempts(attempt_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE reservations (
        reservation_id TEXT NOT NULL PRIMARY KEY,
        root_ledger_id TEXT NOT NULL,
        parent_reservation_id TEXT,
        run_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        attempt_id TEXT,
        operation_id TEXT,
        request_id TEXT,
        data TEXT NOT NULL,
        FOREIGN KEY (root_ledger_id) REFERENCES runs(root_ledger_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (parent_reservation_id) REFERENCES reservations(reservation_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (task_id) REFERENCES tasks(task_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (attempt_id) REFERENCES attempts(attempt_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (operation_id) REFERENCES operations(operation_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE usage (
        usage_id TEXT NOT NULL PRIMARY KEY,
        request_id TEXT NOT NULL,
        request_attempt_index INTEGER NOT NULL CHECK (request_attempt_index >= 0),
        run_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL,
        reservation_id TEXT NOT NULL,
        data TEXT NOT NULL,
        UNIQUE (request_id, request_attempt_index),
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (attempt_id) REFERENCES attempts(attempt_id)
            DEFERRABLE INITIALLY DEFERRED,
        FOREIGN KEY (reservation_id) REFERENCES reservations(reservation_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    """CREATE TABLE commits (
        operation_id TEXT NOT NULL PRIMARY KEY,
        command_hash TEXT NOT NULL,
        data TEXT NOT NULL,
        FOREIGN KEY (operation_id) REFERENCES operations(operation_id)
            DEFERRABLE INITIALLY DEFERRED
    )""",
    "CREATE INDEX tasks_runnable ON tasks(state, run_id)",
    "CREATE INDEX outbox_pending ON outbox(run_id, state, claim_expires_at)",
    "CREATE INDEX events_by_task ON events(task_id, aggregate_revision)",
    "CREATE INDEX reservations_by_ledger ON reservations(root_ledger_id)",
)

_MIGRATIONS = {1: _SCHEMA_V1}


def _checksum(statements: tuple[str, ...]) -> str:
    """Fingerprint the immutable SQL associated with one migration version."""
    return hashlib.sha256("\n".join(statements).encode("utf-8")).hexdigest()


def migrate(connection: sqlite3.Connection) -> None:
    """Verify migration history and atomically apply all supported versions.

    The caller owns the serialized connection and configures foreign keys, WAL,
    and its bounded busy timeout before calling. A failed statement or commit
    rolls back the schema and version ledger together. No callbacks or external
    operations run inside this transaction.
    """
    if connection.in_transaction:
        raise sqlite3.DatabaseError("Migration cannot run inside another transaction.")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise sqlite3.DatabaseError("Migration requires foreign key enforcement.")

    connection.execute("BEGIN IMMEDIATE")
    try:
        current = connection.execute("PRAGMA user_version").fetchone()[0]
        if current < 0 or current > SCHEMA_VERSION:
            raise sqlite3.DatabaseError("The database schema version is unsupported.")
        history_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            ("schema_migrations",),
        ).fetchone()
        if current and not history_exists:
            raise sqlite3.DatabaseError("The database migration history is missing.")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER NOT NULL PRIMARY KEY CHECK (version > 0), "
            "checksum TEXT NOT NULL)"
        )
        history = connection.execute(
            "SELECT version, checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
        if [row[0] for row in history] != list(range(1, current + 1)):
            raise sqlite3.DatabaseError(
                "The database migration history is inconsistent."
            )
        for version, checksum in history:
            if checksum != _checksum(_MIGRATIONS[version]):
                raise sqlite3.DatabaseError("The database migration checksum differs.")
        for version in range(current + 1, SCHEMA_VERSION + 1):
            statements = _MIGRATIONS[version]
            for statement in statements:
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations(version, checksum) VALUES (?, ?)",
                (version, _checksum(statements)),
            )
            connection.execute(f"PRAGMA user_version = {version}")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


__all__ = ["SCHEMA_VERSION", "migrate"]
