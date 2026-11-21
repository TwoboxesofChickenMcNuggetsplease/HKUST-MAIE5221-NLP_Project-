"""The ``python.run`` tool: execute a workspace script in the Docker sandbox.

The script must already exist in the private workspace. The whole workspace is
streamed into a tmpfs, the interpreter runs with a read-only root and no
network, and only declared artifacts are exported back. When Docker is not
usable the tool refuses with ``SANDBOX_UNAVAILABLE``; it never runs the script
on the host.
"""

from __future__ import annotations

import hashlib

from macp.sandbox.docker import DockerExecutor, SandboxRequest
from macp.sandbox.policy import SandboxLimits, SandboxSecurityError
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult
from macp.tools.workspace import PrivateWorkspace, WorkspaceError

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

        # Validate every returned path before writing any of them: a rejection
        # halfway through would otherwise leave the workspace partially
        # rewritten by a job the caller is told did not succeed.
        returned = result.artifacts
        for relative in returned:
            try:
                workspace.resolve(relative)
            except SandboxSecurityError:
                return ToolResult(
                    operation_id="sandbox",
                    ok=False,
                    error_code="ARTIFACT_REJECTED",
                    stderr=result.stderr or None,
                    exit_code=result.exit_code,
                    duration_ms=result.duration_ms,
                    safe_summary="A returned artifact path was rejected.",
                )

        artifact_ids: list[str] = []
        for relative, content in returned.items():
            try:
                workspace.write_bytes(relative, content)
            except (SandboxSecurityError, WorkspaceError):
                return ToolResult(
                    operation_id="sandbox",
                    ok=False,
                    error_code="ARTIFACT_REJECTED",
                    stderr=result.stderr or None,
                    exit_code=result.exit_code,
                    duration_ms=result.duration_ms,
                    safe_summary=f"Returned artifact rejected: {relative!r}.",
                )
            artifact_ids.append(_artifact_id(relative, content))

        # A container that outlived teardown is a hygiene failure. The job's
        # output is still reported, but the call must not look like a clean
        # success while a container is left behind.
        # ``executor`` is a duck-typed dependency; a stand-in that predates
        # these fields must not turn a completed job into an AttributeError.
        cleanup_ok = getattr(result, "cleanup_ok", True)
        if cleanup_ok is not True:
            return ToolResult(
                operation_id="sandbox",
                ok=False,
                error_code="SANDBOX_CLEANUP_FAILED",
                stdout=result.stdout or None,
                stderr=result.stderr or None,
                exit_code=result.exit_code,
                duration_ms=result.duration_ms,
                artifact_ids=artifact_ids,
                safe_summary="The sandbox container could not be removed.",
            )

        missing = tuple(getattr(result, "missing_artifacts", ()))
        if missing:
            summary = (
                f"Sandbox job completed; {len(missing)} declared "
                "artifact(s) were not produced."
            )
        else:
            summary = "Sandbox job completed." if result.ok else "Sandbox job failed."

        return ToolResult(
            operation_id="sandbox",
            ok=result.ok,
            error_code=result.error_code,
            stdout=result.stdout or None,
            stderr=result.stderr or None,
            exit_code=result.exit_code,
            timed_out=result.timed_out,
            duration_ms=result.duration_ms,
            artifact_ids=artifact_ids,
            safe_summary=summary,
        )

    registry.register(
        ToolDefinition(
            name=name,
            description="Run a Python script from the workspace in an isolated container.",
            parameters=_SCHEMA,
            capability="execution",
            requires=("docker",),
        ),
        run_python,
        availability_probe=lambda: executor.availability().usable,
    )
