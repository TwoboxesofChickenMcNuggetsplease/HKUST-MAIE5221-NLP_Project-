"""The ``python.run`` tool: execute a workspace script in the Docker sandbox.

The script must already exist in the private workspace. The whole workspace is
streamed into a tmpfs, the interpreter runs with a read-only root and no
network, and only declared artifacts are exported back. When Docker is not
usable the tool refuses with ``SANDBOX_UNAVAILABLE``; it never runs the script
on the host.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from macp.sandbox.docker import DockerExecutor, SandboxRequest
from macp.sandbox.policy import SandboxLimits, SandboxSecurityError
from macp.tools.registry import ResourceBinding, ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult
from macp.tools.workspace import (
    PrivateWorkspace,
    WorkspaceError,
    WorkspaceQuotaError,
)

__all__ = ["register_python_tool"]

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
    ) -> ToolResult:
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

        try:
            files = workspace.snapshot()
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
        result = executor.run(request)

        # Publication is gated on the outcome, then on the whole batch. Three
        # separate rules, because each failure mode is different:
        #
        # 1. a failed job publishes nothing — a rejected artifact must not
        #    leave the workspace rewritten by a call reported as failed;
        # 2. a leaked container publishes nothing — the evidence is not trusted;
        # 3. every destination is validated before the first write, and each
        #    write is atomic, so a bad path cannot leave a half-published set.
        cleanup_ok = getattr(result, "cleanup_ok", True)
        returned = result.artifacts

        if not result.ok:
            return _tool_result(result, artifact_ids=(), summary="Sandbox job failed.")

        if cleanup_ok is not True:
            return _tool_result(
                result,
                artifact_ids=(),
                summary="The sandbox container could not be removed.",
                error_code="SANDBOX_CLEANUP_FAILED",
            )

        rejection = _validate_artifacts(workspace, returned)
        if rejection is not None:
            return _tool_result(
                result,
                artifact_ids=(),
                summary=rejection,
                error_code="ARTIFACT_REJECTED",
            )

        artifact_ids: list[str] = []
        for relative, content in returned.items():
            try:
                workspace.write_bytes_atomic(relative, content)
            except (SandboxSecurityError, WorkspaceQuotaError):
                return _tool_result(
                    result,
                    artifact_ids=(),
                    summary=f"Returned artifact rejected: {relative!r}.",
                    error_code="ARTIFACT_REJECTED",
                )
            except WorkspaceError:
                return _tool_result(
                    result,
                    artifact_ids=(),
                    summary=f"Returned artifact could not be written: {relative!r}.",
                    error_code="ARTIFACT_REJECTED",
                )
            artifact_ids.append(_artifact_id(relative, content))

        missing = tuple(getattr(result, "missing_artifacts", ()))
        summary = (
            f"Sandbox job completed; {len(missing)} declared artifact(s) were "
            "not produced."
            if missing
            else "Sandbox job completed."
        )
        return _tool_result(result, artifact_ids=tuple(artifact_ids), summary=summary)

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
                ResourceBinding(parameter="path", access="read", kind="file"),
                ResourceBinding(
                    parameter="artifact_paths",
                    access="write",
                    kind="artifact",
                    optional=True,
                ),
            ),
        ),
        run_python,
        availability_probe=lambda: executor.availability().usable,
    )
