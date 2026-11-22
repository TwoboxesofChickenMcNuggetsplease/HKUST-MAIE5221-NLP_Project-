"""``python.run`` with declared inputs, and where artifact ids come from.

Two requests from the week-3 review live here:

* a run must be able to carry the candidate's own files (a public test next to
  the script), not just the entry point — otherwise ``pytest`` finds no tests;
* the artifact id the tool returns has to be one the host can accept, so the
  minter is injectable rather than hard-coded to a content hash.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

from macp.sandbox.cancel import CancelToken
from macp.sandbox.docker import DockerAvailability, SandboxRequest, SandboxRunResult
from macp.tools.broker import ToolBroker
from macp.tools.python_tool import (
    ArtifactMinter,
    ArtifactRegistrar,
    default_artifact_id,
    register_python_tool,
)
from macp.tools.registry import ToolRegistry
from macp.tools.workspace import PrivateWorkspace, WorkspaceError

OPERATION_ID = "operation_" + "7" * 64
USABLE = DockerAvailability("test", "test", "1.0", True, "")

_ARTIFACT_GRAMMAR = re.compile(r"artifact_[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")


class _Executor:
    """Captures the request and reports success with fixed artifacts."""

    def __init__(
        self,
        artifacts: dict[str, bytes] | None = None,
        *,
        cancelled: bool = False,
        cleanup_ok: bool = True,
    ) -> None:
        self.artifacts = artifacts or {}
        self.requests: list[SandboxRequest] = []
        self.cancelled = cancelled
        self.cleanup_ok = cleanup_ok

    def availability(self) -> DockerAvailability:
        return USABLE

    def run(
        self, request: SandboxRequest, *, cancellation: object = None
    ) -> SandboxRunResult:
        self.requests.append(request)
        return SandboxRunResult(
            ok=True,
            exit_code=0,
            stdout="",
            stderr="",
            timed_out=False,
            duration_ms=1,
            artifacts=self.artifacts,
            cancelled=self.cancelled,
            cleanup_ok=self.cleanup_ok,
        )


def _workspace(tmp_path: Path) -> PrivateWorkspace:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("main.py", b"import sys\n")
    workspace.write_bytes("public_tests/test_main.py", b"def test_ok():\n    assert True\n")
    return workspace


def _dispatch(
    workspace: PrivateWorkspace,
    executor: _Executor,
    params: dict[str, Any],
    *,
    readable: tuple[str, ...],
    writable: tuple[str, ...] = (),
    minter: ArtifactMinter = default_artifact_id,
    registrar: ArtifactRegistrar | None = None,
    rollback: ArtifactRegistrar | None = None,
    cancellation: CancelToken | None = None,
):
    registry = ToolRegistry()
    register_python_tool(
        registry, workspace, executor, artifact_minter=minter,
        artifact_registrar=registrar, artifact_registration_rollback=rollback,
    )
    return ToolBroker(registry).dispatch(
        OPERATION_ID,
        "python.run",
        params,
        {
            "allowed_tools": ("python.run",),
            "readable_resources": readable,
            "writable_resources": writable,
        },
        cancellation=cancellation,
    )


def _publish(workspace: PrivateWorkspace, files: dict[str, bytes], **options: Any):
    return _dispatch(
        workspace, _Executor(artifacts=files),
        {"path": "main.py", "artifact_paths": list(files)},
        readable=("main.py",), writable=tuple(files), **options,
    )


def test_declared_inputs_are_staged_with_the_script(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "input_paths": ["public_tests/test_main.py"]},
        readable=("main.py", "public_tests/test_main.py"),
    )

    assert result.ok is True
    assert executor.requests, "the executor was never called"
    assert set(executor.requests[0].files) == {"main.py", "public_tests/test_main.py"}
    assert executor.requests[0].files["public_tests/test_main.py"].startswith(b"def test_ok")


def test_the_single_script_contract_is_unchanged(tmp_path: Path) -> None:
    """Callers that name no inputs keep the week-2 behaviour exactly."""

    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(workspace, executor, {"path": "main.py"}, readable=("main.py",))

    assert result.ok is True
    assert set(executor.requests[0].files) == {"main.py"}


def test_an_input_outside_the_grant_is_refused_before_execution(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "input_paths": ["public_tests/test_main.py"]},
        readable=("main.py",),
    )

    assert result.ok is False
    assert result.error_code == "UNAUTHORIZED"
    assert executor.requests == []


def test_a_traversing_input_is_refused(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "input_paths": ["../outside.py"]},
        readable=("main.py", "../outside.py"),
    )

    assert result.ok is False
    assert result.error_code in {"PATH_REJECTED", "UNAUTHORIZED"}
    assert executor.requests == []


def test_a_missing_input_is_a_typed_failure(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "input_paths": ["missing.py"]},
        readable=("main.py", "missing.py"),
    )

    assert result.ok is False
    assert result.error_code == "WORKSPACE_ERROR"
    assert executor.requests == []


def test_the_same_input_twice_is_staged_once(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {
            "path": "main.py",
            # The same canonical name twice: the broker compares the
            # requested value literally, so an alias would be a different
            # resource and be refused (covered by the traversal case).
            "input_paths": ["public_tests/test_main.py", "public_tests/test_main.py"],
        },
        readable=("main.py", "public_tests/test_main.py"),
    )

    assert result.ok is True
    assert set(executor.requests[0].files) == {"main.py", "public_tests/test_main.py"}


def test_the_default_artifact_id_is_host_shaped() -> None:
    """A's ``ArtifactId`` is a UUID4-shaped string, not an arbitrary hash."""

    value = default_artifact_id(path="out.txt", sha256="a" * 64, size=3)

    assert _ARTIFACT_GRAMMAR.fullmatch(value) is not None
    # Stable across calls, so a re-run can be de-duplicated.
    assert value == default_artifact_id(path="out.txt", sha256="a" * 64, size=3)


def test_a_host_minter_decides_the_artifact_id(tmp_path: Path) -> None:
    """The id the tool returns is the one the host registered."""

    workspace = _workspace(tmp_path)
    registered = "artifact_" + "b" * 12 + "4" + "c" * 3 + "a" + "d" * 15
    executor = _Executor(artifacts={"out.txt": b"body"})

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        readable=("main.py",),
        writable=("out.txt",),
        minter=lambda **_: registered,
    )

    assert result.ok is True
    assert result.artifact_ids == (registered,)


@pytest.mark.parametrize("cleanup_ok", [True, False])
def test_a_cancelled_run_reports_whether_cleanup_was_confirmed(
    tmp_path: Path, cleanup_ok: bool
) -> None:
    """A stop does not prove the process tree is gone.

    Both outcomes must be distinguishable at the caller: a confirmed cleanup is
    a plain cancellation, an unconfirmed one is a cleanup failure the host can
    use to block replacement work.
    """

    workspace = _workspace(tmp_path)
    executor = _Executor(cancelled=True, cleanup_ok=cleanup_ok)

    result = _dispatch(workspace, executor, {"path": "main.py"}, readable=("main.py",))

    assert result.ok is False
    if cleanup_ok:
        assert result.error_code == "CANCELLED"
    else:
        assert result.error_code == "SANDBOX_CLEANUP_FAILED"
        assert "could not be confirmed removed" in (result.safe_summary or "")


def test_artifact_ids_are_prepared_before_write_and_registered_after_install(tmp_path: Path) -> None:
    """Only the registrar records effects; the minter just computes an ID."""

    workspace = _workspace(tmp_path)
    order: list[str] = []
    executor = _Executor(artifacts={"out.txt": b"payload"})

    def minter(*, path: str, sha256: str, size: int) -> str:
        order.append("mint")
        return default_artifact_id(path=path, sha256=sha256, size=size)

    original_write = workspace.write_bytes_atomic_batch

    def write(contents, **kwargs):
        order.append("write")
        return original_write(contents, **kwargs)

    def register(artifacts):
        assert workspace.read_bytes("out.txt") == b"payload"
        assert artifacts[0].path == "out.txt"
        order.append("register")

    workspace.write_bytes_atomic_batch = write  # type: ignore[method-assign]

    registry = ToolRegistry()
    register_python_tool(
        registry,
        workspace,
        executor,
        artifact_minter=minter,
        artifact_registrar=register,
    )
    result = ToolBroker(registry).dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("main.py",),
            "writable_resources": ("out.txt",),
        },
    )

    assert result.ok is True, result.safe_summary
    assert order == ["mint", "write", "register"]
    assert result.artifact_ids
    assert workspace.read_bytes("out.txt", max_bytes=1024) == b"payload"


def test_a_failed_publication_registers_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(tmp_path)
    registered: list[Any] = []
    minted: list[str] = []
    executor = _Executor(artifacts={"out.txt": b"payload"})

    def boom(_contents, **kwargs):
        raise WorkspaceError("simulated publish failure")

    monkeypatch.setattr(workspace, "write_bytes_atomic_batch", boom)

    registry = ToolRegistry()
    register_python_tool(
        registry,
        workspace,
        executor,
        artifact_minter=lambda **kwargs: (
            minted.append("called") or default_artifact_id(**kwargs)
        ),
        artifact_registrar=lambda artifacts: registered.append(artifacts),
    )
    result = ToolBroker(registry).dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("main.py",),
            "writable_resources": ("out.txt",),
        },
    )

    assert result.ok is False
    assert result.error_code == "ARTIFACT_REJECTED"
    assert result.artifact_ids == ()
    assert minted == ["called"]
    assert registered == []
    assert not (tmp_path / "out.txt").exists()


@pytest.mark.parametrize("when", ["quota", "staging"])
def test_stop_during_publication_preparation_changes_no_file_or_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str,
) -> None:
    workspace = _workspace(tmp_path)
    workspace.write_bytes("a.txt", b"old")
    before = workspace.snapshot(strict=True)
    token = CancelToken()
    registered = []
    if when == "quota":
        usage_bytes = workspace.usage_bytes

        def cancel_during_scan():
            token.cancel()
            return usage_bytes()

        monkeypatch.setattr(workspace, "usage_bytes", cancel_during_scan)
    else:
        fdopen = os.fdopen

        def cancel_while_staging(descriptor, mode, *args, **kwargs):
            if mode == "wb":
                token.cancel()
            return fdopen(descriptor, mode, *args, **kwargs)

        monkeypatch.setattr(os, "fdopen", cancel_while_staging)

    result = _publish(
        workspace, {"a.txt": b"replacement", "b.txt": b"new"},
        cancellation=token, registrar=registered.append,
    )

    assert token.is_cancelled()
    assert not result.ok and result.error_code == "CANCELLED"
    assert result.artifact_ids == () and registered == []
    assert workspace.snapshot(strict=True) == before


@pytest.mark.parametrize("failure", ["exception", "malformed", "wrong type", "duplicate"])
def test_invalid_artifact_ids_never_reach_disk_or_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    workspace = _workspace(tmp_path)
    workspace.write_bytes("a.txt", b"old")
    before = workspace.snapshot(strict=True)
    attempted_writes = []
    registered = []

    def minter(**parts):
        if failure == "duplicate":
            return default_artifact_id(path="same", sha256="same", size=0)
        if parts["path"] == "b.txt":
            if failure == "exception":
                raise RuntimeError("The identity service is unavailable.")
            return 123 if failure == "wrong type" else "not_an_artifact_id"
        return default_artifact_id(**parts)

    monkeypatch.setattr(workspace, "write_bytes_atomic_batch", lambda *args, **kwargs: attempted_writes.append(args))
    result = _publish(
        workspace, {"a.txt": b"replacement", "b.txt": b"new"},
        minter=minter, registrar=registered.append,
    )

    assert not result.ok and result.error_code == "ARTIFACT_ID_INVALID"
    assert result.artifact_ids == () and attempted_writes == registered == []
    assert workspace.snapshot(strict=True) == before


@pytest.mark.parametrize("compensation", ["confirmed", "missing", "failed"])
def test_partial_registration_failure_restores_files_and_reports_registry_state(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, compensation: str,
) -> None:
    workspace = _workspace(tmp_path)
    workspace.write_bytes("a.txt", b"old")
    before = workspace.snapshot(strict=True)
    records = {"a.txt": "previous-a", "unrelated.txt": "previous-unrelated"}
    original_records = records.copy()
    attempted = []

    def register(artifacts):
        assert {artifact.path for artifact in artifacts} == {"a.txt", "b.txt"}
        assert workspace.read_bytes("a.txt") == b"replacement"
        assert workspace.read_bytes("b.txt") == b"new"
        attempted.extend(artifact.artifact_id for artifact in artifacts)
        for artifact in artifacts:
            if artifact.path == "a.txt":
                records[artifact.path] = artifact.artifact_id
        raise RuntimeError("The registry failed after its first update.")

    def rollback(artifacts):
        assert tuple(artifact.artifact_id for artifact in artifacts) == tuple(attempted)
        if compensation == "failed":
            raise RuntimeError("Cannot undo the partial update.")
        records["a.txt"] = original_records["a.txt"]

    result = _publish(
        workspace, {"a.txt": b"replacement", "b.txt": b"new"},
        registrar=register, rollback=None if compensation == "missing" else rollback,
    )

    assert len(attempted) == 2
    assert not result.ok and result.artifact_ids == ()
    assert workspace.snapshot(strict=True) == before
    if compensation == "confirmed":
        assert result.error_code == "ARTIFACT_REGISTRATION_FAILED"
        assert records == original_records
    else:
        assert result.error_code == "ARTIFACT_REGISTRATION_UNCERTAIN"
        assert records["a.txt"] != original_records["a.txt"]
        assert "a.txt" in result.safe_summary and "b.txt" in result.safe_summary
        evidence = next(record for record in caplog.records if hasattr(record, "candidate_artifact_ids"))
        assert evidence.candidate_artifact_ids == tuple(attempted)
        assert evidence.artifact_paths == ("a.txt", "b.txt")
    assert records["unrelated.txt"] == original_records["unrelated.txt"]


def test_failed_file_restore_retains_the_backup_and_reports_uncertainty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = _workspace(tmp_path)
    workspace.write_bytes("a.txt", b"old")
    replace = os.replace

    def refuse_backup_restore(src, dst):
        if Path(src).suffix == ".bak" and Path(dst).name == "a.txt":
            raise OSError("Cannot restore the original file.")
        replace(src, dst)

    def reject(_artifacts):
        raise RuntimeError("Registry unavailable.")

    monkeypatch.setattr(os, "replace", refuse_backup_restore)
    result = _publish(workspace, {"a.txt": b"replacement", "b.txt": b"new"}, registrar=reject)

    assert not result.ok and result.error_code == "ARTIFACT_ROLLBACK_FAILED"
    assert result.artifact_ids == ()
    assert not (tmp_path / "b.txt").exists()
    assert [path.read_bytes() for path in tmp_path.glob(".a.txt.*.bak")] == [b"old"]


def test_a_cancelled_publication_registers_nothing(tmp_path: Path) -> None:
    """CANCELLED, no file, and — the point — no registry entry."""

    workspace = _workspace(tmp_path)
    token = CancelToken()
    registered: list[Any] = []
    minted: list[str] = []

    class CancelDuringRun(_Executor):
        def run(self, request, *, cancellation=None):
            token.cancel()
            return super().run(request, cancellation=cancellation)

    executor = CancelDuringRun(artifacts={"out.txt": b"payload"})
    registry = ToolRegistry()
    register_python_tool(
        registry,
        workspace,
        executor,
        artifact_minter=lambda **kwargs: (
            minted.append("called") or default_artifact_id(**kwargs)
        ),
        artifact_registrar=lambda artifacts: registered.append(artifacts),
    )
    result = ToolBroker(registry).dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("main.py",),
            "writable_resources": ("out.txt",),
        },
        cancellation=token,
    )

    assert result.ok is False
    assert result.error_code == "CANCELLED"
    assert result.artifact_ids == ()
    assert minted == []
    assert registered == []
    assert not (tmp_path / "out.txt").exists()


def test_a_timed_out_job_with_unconfirmed_cleanup_is_not_an_ordinary_timeout(
    tmp_path: Path,
) -> None:
    """A possible orphan outranks the timeout code, but stays a timeout."""

    workspace = _workspace(tmp_path)

    class TimeoutWithoutCleanup(_Executor):
        def run(self, request, *, cancellation=None):
            return SandboxRunResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                timed_out=True,
                duration_ms=1,
                error_code="SANDBOX_TIMEOUT",
                cleanup_ok=False,
            )

    registry = ToolRegistry()
    register_python_tool(registry, workspace, TimeoutWithoutCleanup())
    result = ToolBroker(registry).dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py"},
        {"allowed_tools": ("python.run",), "readable_resources": ("main.py",)},
    )

    assert result.ok is False
    assert result.error_code == "SANDBOX_CLEANUP_FAILED"
    assert result.timed_out is True


def test_the_commit_refuses_on_its_own_after_a_stop(tmp_path: Path) -> None:
    """The decisive check must live in the commit, not only in the broker.

    Driving the handler directly bypasses the broker's fence, so this pins the
    second line of defence: whatever calls ``commit`` must still observe the
    stop immediately before the write. Without it a caller that publishes
    outside the broker would write bytes and register them after a cancel.
    """

    from macp.sandbox.cancel import cancellation_scope
    from macp.tools.broker import PublicationCandidate

    workspace = _workspace(tmp_path)
    token = CancelToken()
    registered: list[Any] = []
    minted: list[str] = []
    registry = ToolRegistry()
    register_python_tool(
        registry,
        workspace,
        _Executor(artifacts={"out.txt": b"payload"}),
        artifact_minter=lambda **kwargs: (
            minted.append("called") or default_artifact_id(**kwargs)
        ),
        artifact_registrar=lambda artifacts: registered.append(artifacts),
    )
    handler = registry.get_handler("python.run")

    with cancellation_scope(token):
        candidate = handler(path="main.py", artifact_paths=["out.txt"])
        assert isinstance(candidate, PublicationCandidate)
        token.cancel()
        committed = candidate.commit()

    assert committed.ok is False
    assert committed.error_code == "CANCELLED"
    assert minted == []
    assert registered == []
    assert not (tmp_path / "out.txt").exists()
