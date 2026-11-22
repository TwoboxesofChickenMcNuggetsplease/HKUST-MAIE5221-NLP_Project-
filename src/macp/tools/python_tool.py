"""The ``python.run`` tool: execute a workspace script in the Docker sandbox.

The script must already exist in the private workspace. Only that explicitly
authorized input is streamed into a tmpfs, the interpreter runs with a
read-only root and no network, and only declared artifacts are exported back.
When Docker is not usable the tool refuses with ``SANDBOX_UNAVAILABLE``; it
never runs the script on the host.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from typing import Any

from macp.sandbox.cancel import current_token, is_cancelled
from macp.sandbox.docker import DockerExecutor, SandboxRequest
from macp.sandbox.policy import SandboxLimits, SandboxSecurityError
from macp.tools.broker import PublicationCandidate
from macp.tools.registry import ResourceBinding, ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult
from macp.tools.workspace import (
    PrivateWorkspace,
    WorkspaceError,
    WorkspaceQuotaError,
)

__all__ = ["register_python_tool"]

_MAX_ARTIFACT_BYTES = 8 * 1024 * 1024

_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1, "maxLength": 256},
        "args": {
            "type": "array",
            "items": {"type": "string", "maxLength": 4096},
            "maxItems": 64,
        },
        "artifact_paths": {
            "type": "array",
            "items": {"type": "string", "maxLength": 256},
            "maxItems": 32,
        },
    },
    "required": ["path"],
    "additionalProperties": False,
}


def _artifact_id(relative: str, content: bytes) -> str:
    """Deterministic identifier for an exported artifact.

    The id is derived from the path and content, so re-running the same job
    produces the same reference and the evaluator can de-duplicate without a
    registry lookup.
    """

    digest = hashlib.sha256(
        relative.encode("utf-8") + b"\x00" + content
    ).hexdigest()
    return f"artifact_{digest[:32]}"


def _tool_result(
    result: Any,
    *,
    artifact_ids: tuple[str, ...],
    summary: str,
    error_code: str | None = None,
) -> ToolResult:
    """Project a sandbox result into the broker's contract."""

    return ToolResult(
        operation_id="sandbox",
        ok=error_code is None and result.ok,
        error_code=error_code if error_code is not None else result.error_code,
        stdout=result.stdout or None,
        stderr=result.stderr or None,
        exit_code=result.exit_code,
        timed_out=result.timed_out,
        duration_ms=result.duration_ms,
        artifact_ids=artifact_ids,
        safe_summary=summary,
    )


def _validate_artifacts(
    workspace: PrivateWorkspace, returned: Mapping[str, bytes]
) -> str | None:
    """Validate every destination before the first write.

    Returns a summary describing the rejection, or ``None`` when the batch can
    be published. The checks mirror what the atomic write will enforce, so a
    rejection happens before any file is replaced rather than halfway through.
    """

    quota = workspace.limits.workspace_mb * 1024 * 1024
    for relative in returned:
        try:
            target = workspace.resolve(relative)
        except SandboxSecurityError:
            return f"Returned artifact path rejected: {relative!r}."
        if target.is_dir():
            return f"Returned artifact destination is a directory: {relative!r}."
    pending = sum(len(content) for content in returned.values())
    if pending > quota:
        return "Returned artifacts exceed the workspace quota."
    return None


def _snapshot_artifacts(
    workspace: PrivateWorkspace,
    declared_paths: tuple[str, ...],
    returned: Any,
) -> tuple[dict[str, bytes] | None, str | None]:
    """Copy and scope-check executor output before it becomes a candidate.

    Executor implementations are adapters, not an authority source. Keep only
    immutable bytes under canonical names, and require every returned path to
    match a destination declared by this call. This snapshot is then reused for
    validation, artifact IDs, and the eventual commit.
    """

    if not isinstance(returned, Mapping):
        return None, "The sandbox returned an invalid artifact mapping."

    def identity(path: str) -> tuple[str, str] | None:
        try:
            target = workspace.resolve(path)
            relative = target.relative_to(workspace.root).as_posix()
        except (SandboxSecurityError, ValueError, OSError, RuntimeError):
            return None
        return os.path.normcase(str(target)), relative

    allowed: dict[str, str] = {}
    for path in declared_paths:
        resolved = identity(path)
        if resolved is None:
            return None, f"Declared artifact path rejected: {path!r}."
        key, canonical = resolved
        if key in allowed:
            return None, "Declared artifact destinations are ambiguous."
        allowed[key] = canonical

    snapshot: dict[str, bytes] = {}
    seen: set[str] = set()
    try:
        for index, item in enumerate(returned.items()):
            # Stop after one extra entry instead of materialising an untrusted
            # mapping without a bound.
            if index >= len(allowed):
                return None, "The sandbox returned an undeclared artifact."
            try:
                relative, raw = item
            except (TypeError, ValueError):
                return None, "The sandbox returned an invalid artifact entry."
            if type(relative) is not str or type(raw) not in (bytes, bytearray):
                return None, "The sandbox returned an invalid artifact entry."
            resolved = identity(relative)
            if resolved is None:
                return None, f"Returned artifact path rejected: {relative!r}."
            key, _ = resolved
            if key not in allowed:
                return None, f"Returned artifact was not declared: {relative!r}."
            if key in seen:
                return None, "The sandbox returned duplicate artifact destinations."
            if len(raw) > _MAX_ARTIFACT_BYTES:
                return None, f"Returned artifact exceeds the size limit: {relative!r}."
            seen.add(key)
            snapshot[allowed[key]] = bytes(raw)
    except Exception:  # noqa: BLE001 - executor adapter output is untrusted
        return None, "The sandbox returned an unreadable artifact mapping."

    return snapshot, None


def register_python_tool(
    registry: ToolRegistry,
    workspace: PrivateWorkspace,
    executor: DockerExecutor,
    *,
    limits: SandboxLimits | None = None,
    name: str = "python.run",
) -> None:
    """Register a tool that runs one workspace script in the sandbox."""

    effective = limits or workspace.limits

    def run_python(
        path: str,
        args: list[str] | None = None,
        artifact_paths: list[str] | None = None,
    ) -> ToolResult | PublicationCandidate:
        # The broker installs the caller's token for the duration of this
        # handler. Reading it here is what turns a host-side "stop" into a
        # container kill; the broker's own fence cannot reach inside the run.
        token = current_token()
        if is_cancelled(token):
            return ToolResult(
                operation_id="sandbox",
                ok=False,
                error_code="CANCELLED",
                safe_summary="The operation was cancelled before the sandbox started.",
            )

        availability = executor.availability()
        if not availability.usable:
            return ToolResult(
                operation_id="sandbox",
                ok=False,
                error_code="SANDBOX_UNAVAILABLE",
                safe_summary="Docker is unavailable; refusing host execution.",
            )

        try:
            target = workspace.resolve(path)
        except SandboxSecurityError:
            return ToolResult(
                operation_id="sandbox",
                ok=False,
                error_code="PATH_REJECTED",
                safe_summary=f"Path rejected: {path!r}.",
            )
        if not target.is_file():
            return ToolResult(
                operation_id="sandbox",
                ok=False,
                error_code="WORKSPACE_ERROR",
                safe_summary=f"Script not found: {path!r}.",
            )

        # Only the explicitly requested script is an input to this tool.  A
        # full workspace snapshot would hand an executor private files that
        # were not named in the grant.  Imports/dependencies must be granted
        # through separate tools or an explicitly staged tool in a future
        # version; least privilege is the safe default here.
        relative_script = target.relative_to(workspace.root).as_posix()
        try:
            files = {
                relative_script: workspace.read_bytes(
                    relative_script,
                    max_bytes=effective.workspace_mb * 1024 * 1024,
                )
            }
        except WorkspaceError:
            return ToolResult(
                operation_id="sandbox",
                ok=False,
                error_code="WORKSPACE_ERROR",
                safe_summary="The workspace cannot be snapshotted.",
            )

        container_path = "/workspace/" + target.relative_to(workspace.root).as_posix()
        request = SandboxRequest(
            command=("python", "-I", "-B", container_path, *(args or ())),
            files=files,
            limits=effective,
            artifact_paths=tuple(artifact_paths or ()),
        )
        result = executor.run(request, cancellation=token)

        # Publication is gated on the outcome, then on the whole batch. Three
        # separate rules, because each failure mode is different:
        #
        # 1. a failed job publishes nothing — a rejected artifact must not
        #    leave the workspace rewritten by a call reported as failed;
        # 2. a leaked container publishes nothing — the evidence is not trusted;
        # 3. every destination is validated before the first write, and each
        #    write is atomic, so a bad path cannot leave a half-published set.
        cleanup_ok = getattr(result, "cleanup_ok", True)

        if getattr(result, "cancelled", False):
            # The executor says what happened to the container; the tool layer
            # speaks the broker's vocabulary. One cancellation code reaches the
            # caller, whichever layer noticed first.
            return _tool_result(
                result,
                artifact_ids=(),
                summary="The sandbox job was cancelled.",
                error_code="CANCELLED",
            )

        if not result.ok:
            return _tool_result(result, artifact_ids=(), summary="Sandbox job failed.")

        if cleanup_ok is not True:
            return _tool_result(
                result,
                artifact_ids=(),
                summary="The sandbox container could not be removed.",
                error_code="SANDBOX_CLEANUP_FAILED",
            )

        returned, rejection = _snapshot_artifacts(
            workspace,
            tuple(artifact_paths or ()),
            result.artifacts,
        )
        if rejection is not None or returned is None:
            return _tool_result(
                result,
                artifact_ids=(),
                summary=rejection or "The sandbox returned invalid artifacts.",
                error_code="ARTIFACT_REJECTED",
            )

        rejection = _validate_artifacts(workspace, returned)
        if rejection is not None:
            return _tool_result(
                result,
                artifact_ids=(),
                summary=rejection,
                error_code="ARTIFACT_REJECTED",
            )

        artifact_ids = tuple(
            _artifact_id(relative, content) for relative, content in returned.items()
        )
        missing = tuple(getattr(result, "missing_artifacts", ()))
        summary = (
            f"Sandbox job completed; {len(missing)} declared artifact(s) were "
            "not produced."
            if missing
            else "Sandbox job completed."
        )
        candidate = _tool_result(
            result,
            artifact_ids=artifact_ids,
            summary=summary,
        )

        def commit() -> ToolResult:
            # All destinations have already been checked above.  The workspace
            # transaction stages and atomically commits the whole mapping, so
            # a late failure cannot leave an earlier artifact overwritten.
            try:
                workspace.write_bytes_atomic_batch(returned)
            except (SandboxSecurityError, WorkspaceQuotaError, WorkspaceError):
                return _tool_result(
                    result,
                    artifact_ids=(),
                    summary="Returned artifacts could not be published.",
                    error_code="ARTIFACT_REJECTED",
                )
            return candidate

        return PublicationCandidate(result=candidate, commit=commit)

    registry.register(
        ToolDefinition(
            name=name,
            description="Run a Python script from the workspace in an isolated container.",
            parameters=_SCHEMA,
            capability="execution",
            requires=("docker",),
            # The script is read; the declared destinations are written. Two
            # different authorities, so two bindings: a grant that may write
            # ``out.txt`` does not thereby may read ``main.py``.
            resources=(
                ResourceBinding(
                    parameter="path",
                    access="read",
                    kind="file",
                    resolver=workspace.resource_id,
                ),
                ResourceBinding(
                    parameter="artifact_paths",
                    access="write",
                    kind="artifact",
                    optional=True,
                    resolver=workspace.resource_id,
                ),
            ),
        ),
        run_python,
        availability_probe=lambda: executor.availability().usable,
    )
