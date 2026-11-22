"""Run C's generic Python tool for one prepared host export operation.

Only this operation's script is staged. C's path/content handles are checked
against its committed scratch files; they are not registered ArtifactIds.
The caller seals the returned bytes and registers its own IDs on the owner
thread. No container, registry entry, or control database is shared here.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from tempfile import TemporaryDirectory

from macp.contracts.domain import Grant
from macp.contracts.ports import ExecutionRequest
from macp.sandbox.docker import (
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    SandboxRunResult,
)
from macp.sandbox.policy import (
    SandboxLimits,
    SandboxSecurityError,
    validate_relative_path,
)
from macp.tools import ToolBroker, ToolRegistry, ToolResult, register_python_tool
from macp.tools.python_tool import default_artifact_id
from macp.tools.workspace import PrivateWorkspace, WorkspaceError

_MIB = 1024 * 1024
_MAX_FILE = 8 * _MIB  # C's per-export transfer cap.


class PythonExportUncertain(RuntimeError):
    """A container may have started, but its terminal evidence is unavailable."""


class _ObservedDocker(DockerExecutor):
    """Observe C's actual call even if its broker converts an exception to a result."""

    def __init__(
        self,
        backend: DockerExecutor,
        request: ExecutionRequest,
        authority: Callable[[], Grant | None],
    ) -> None:
        self.backend, self.request, self.authority = backend, request, authority
        self.entered = False
        self.outcome: SandboxRunResult | None = None

    def availability(self, *, refresh: bool = False) -> DockerAvailability:
        return (
            self.backend.availability(refresh=True)
            if refresh
            else self.backend.availability()
        )

    def run(
        self, request: SandboxRequest, *, cancellation: object | None = None
    ) -> SandboxRunResult:
        if self.authority() is None:
            return SandboxRunResult(
                False, None, "", "", False, 0, error_code="UNAUTHORIZED"
            )
        remaining = (self.request.deadline_at - datetime.now(UTC)).total_seconds()
        if remaining <= 0:
            # No backend call: this is a known pre-execution refusal.
            return SandboxRunResult(
                False, None, "", "", False, 0, error_code="DEADLINE_EXCEEDED"
            )
        if self.entered or request.limits is None:
            raise PythonExportUncertain("python_export_outcome_uncertain")
        request = replace(
            request,
            limits=replace(
                request.limits,
                timeout_seconds=min(remaining, request.limits.timeout_seconds),
            ),
        )
        self.entered = True
        # Week 3's C handler forwards its in-flight cancellation token. Do not
        # retry on a TypeError: submission may already have reached Docker.
        raw = (
            self.backend.run(request)
            if cancellation is None
            else self.backend.run(request, cancellation=cancellation)
        )
        if not isinstance(raw, SandboxRunResult):
            raise PythonExportUncertain("python_export_outcome_uncertain")
        cancelled = getattr(raw, "cancelled", False)
        if (
            raw.cleanup_ok is not True
            or type(raw.ok) is not bool
            or type(raw.timed_out) is not bool
            or type(cancelled) is not bool
            or type(raw.duration_ms) is not int
            or raw.duration_ms < 0
            or (raw.exit_code is not None and type(raw.exit_code) is not int)
            or (raw.error_code is not None and type(raw.error_code) is not str)
            or type(raw.stdout) is not str
            or type(raw.stderr) is not str
            or not isinstance(raw.artifacts, Mapping)
            or type(raw.missing_artifacts) is not tuple
            or (raw.timed_out and raw.exit_code is not None)
            or raw.ok
            != (
                raw.exit_code == 0
                and not raw.timed_out
                and not cancelled
                and raw.error_code is None
            )
            or (
                raw.exit_code is None
                and not raw.timed_out
                and not cancelled
                and raw.error_code is None
            )
        ):
            raise PythonExportUncertain("python_export_outcome_uncertain")
        self.outcome = raw
        return raw


def run_python_export(
    request: ExecutionRequest,
    grant: Grant,
    script: bytes,
    sandbox: DockerExecutor,
    *,
    current_grant: Callable[[], Grant | None],
    publication_lock: threading.RLock,
) -> tuple[ToolResult, dict[str, bytes]]:
    """Return a verified C result and its exact declared bytes, never partial evidence.

    ``current_grant`` is a host-owned reader scoped to this exact request,
    lease, generation and job; it must return None once any is superseded.
    """
    request = ExecutionRequest.model_validate(request)
    grant = Grant.model_validate(grant)
    operation_id = request.identity.operation_id

    def refuse(code: str) -> tuple[ToolResult, dict[str, bytes]]:
        return ToolResult(
            operation_id=operation_id,
            ok=False,
            error_code=code,
            safe_summary="Python export was not admitted.",
        ), {}

    params = request.arguments.model_dump(mode="python")
    resource = params.get("resource_id")
    path, paths = params.get("path"), params.get("artifact_paths")
    if (
        set(params) != {"resource_id", "path", "artifact_paths", "args"}
        or request.tool_name != "python.exec"
        or request.tool_name not in grant.tool_capabilities
        or grant.grant_id != request.grant_id
        or grant.run_id != request.run_id
        or grant.revocation_state != "active"
        or request.deadline_at > grant.expires_at
        or resource not in grant.readable_resources
        or resource not in grant.writable_resources
        or type(path) is not str
        or not path.endswith(".py")
        or type(paths) is not tuple
        or not 1 <= len(paths) <= 16
        or any(
            type(name) is not str or not name.endswith((".txt", ".md"))
            for name in paths
        )
        or len({os.path.normcase(name) for name in (path, *paths)}) != len(paths) + 1
        or type(script) is not bytes
        or len(script) > (request.max_workspace_bytes // _MIB) * _MIB
        or request.max_workspace_bytes < _MIB
    ):
        return refuse("PYTHON_EXPORT_DENIED")
    try:
        for name in (path, *paths):
            validate_relative_path(name)
    except SandboxSecurityError:
        return refuse("PYTHON_EXPORT_DENIED")

    def authority() -> Grant | None:
        try:
            live = current_grant()
        except Exception:  # noqa: BLE001 - unavailable live authority is a denial.
            return None
        return live if isinstance(live, Grant) and live == grant else None

    if authority() is None:
        return refuse("UNAUTHORIZED")
    remaining = (request.deadline_at - datetime.now(UTC)).total_seconds()
    if remaining <= 0:
        return refuse("DEADLINE_EXCEEDED")
    limits = SandboxLimits(
        timeout_seconds=min(request.timeout_seconds, remaining),
        workspace_mb=request.max_workspace_bytes // _MIB,
        max_output_chars=min(4000, max(1, request.max_output_bytes // 8)),
    )
    observed = _ObservedDocker(sandbox, request, authority)
    with TemporaryDirectory(prefix="macp-python-export-") as directory:
        workspace = PrivateWorkspace(
            directory,
            limits=limits,
            resource_ids=dict.fromkeys((path, *paths), resource),
        )
        workspace.write_bytes(path, script)
        registry = ToolRegistry()
        register_python_tool(
            registry, workspace, observed, limits=limits, name=request.tool_name
        )
        broker = ToolBroker(registry, limits=limits, publication_lock=publication_lock)
        generation = request.fence.generation
        result = broker.dispatch(
            operation_id,
            request.tool_name,
            {"path": path, "args": list(params["args"]), "artifact_paths": list(paths)},
            grant,
            generation=generation,
            expected_generation=generation,
            deadline_at=request.deadline_at,
            generation_source=lambda: generation if authority() is not None else None,
            cancellation_source=lambda: authority() is None,
            grant_source=authority,
        )
        raw = observed.outcome
        if (observed.entered and raw is None) or (
            result.ok and (raw is None or not raw.ok)
        ):
            raise PythonExportUncertain("python_export_outcome_uncertain")
        if not result.ok:
            # A cleanly terminated nonzero job can have produced bytes. C's
            # failed operation never publishes them, so keep just its status.
            return result.validated_copy({"artifact_ids": ()}), {}
        if result.exit_code != 0 or result.timed_out or result.error_code is not None:
            raise PythonExportUncertain("python_export_outcome_uncertain")

        def reject_batch() -> tuple[ToolResult, dict[str, bytes]]:
            return result.validated_copy(
                {
                    "ok": False,
                    "artifact_ids": (),
                    "error_code": "ARTIFACT_REJECTED",
                    "safe_summary": "The complete declared text export was not produced.",
                }
            ), {}

        # Read only the declared destinations after C's fenced write-back. A
        # missing artifact is a definite failed export, even when Python exited 0.
        missing = raw.missing_artifacts
        if len(missing) > len(paths) or any(
            type(name) is not str or name not in paths or name in raw.artifacts
            for name in missing
        ):
            raise PythonExportUncertain("python_export_outcome_uncertain")
        if missing or any(name not in raw.artifacts for name in paths):
            return reject_batch()
        if len(raw.artifacts) != len(paths):
            raise PythonExportUncertain("python_export_outcome_uncertain")
        files: dict[str, bytes] = {}
        handles: set[str] = set()
        remaining_bytes = request.max_workspace_bytes - len(script)
        for name in paths:
            try:
                data = workspace.read_bytes(
                    name, max_bytes=max(1, min(_MAX_FILE, remaining_bytes))
                )
                if len(data) > remaining_bytes:
                    return reject_batch()
                data.decode("utf-8", errors="strict")
            except (SandboxSecurityError, WorkspaceError, UnicodeError):
                return reject_batch()
            if data != raw.artifacts[name]:
                raise PythonExportUncertain("python_export_outcome_uncertain")
            handles.add(
                default_artifact_id(path=name, sha256=sha256(data).hexdigest(), size=len(data))
            )
            files[name] = data
            remaining_bytes -= len(data)
        if (
            len(result.artifact_ids) != len(files)
            or set(result.artifact_ids) != handles
        ):
            raise PythonExportUncertain("python_export_outcome_uncertain")
        return result, files
