"""File tools backed by a private workspace.

Every handler validates its path through
:class:`~macp.tools.workspace.PrivateWorkspace`, returns a bounded
``ToolResult``, and never raises for a caller mistake: a rejected path or a
missing file is a typed failure the broker can pass upstream.

The tools operate on the host-side private workspace, not on the repository and
not inside the container. The container only receives a snapshot for the
``python.run`` tool; see :mod:`macp.tools.python_tool`.
"""

from __future__ import annotations

from macp.sandbox.cancel import current_token, is_cancelled
from macp.sandbox.policy import SandboxLimits, SandboxSecurityError
from macp.tools.broker import PublicationCandidate
from macp.tools.registry import ResourceBinding, ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult
from macp.tools.workspace import PrivateWorkspace, WorkspaceError, WorkspaceQuotaError

__all__ = ["register_file_tools"]

_READ_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1, "maxLength": 4096}
    },
    "required": ["path"],
    "additionalProperties": False,
}

_WRITE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1, "maxLength": 4096},
        "content": {"type": "string", "maxLength": 8388608},
    },
    "required": ["path", "content"],
    "additionalProperties": False,
}

_LIST_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1, "maxLength": 4096}
    },
    "required": ["path"],
    "additionalProperties": False,
}


def _failure(code: str, summary: str) -> ToolResult:
    return ToolResult(
        operation_id="workspace",
        ok=False,
        error_code=code,
        safe_summary=summary,
    )


def register_file_tools(
    registry: ToolRegistry,
    workspace: PrivateWorkspace,
    *,
    limits: SandboxLimits | None = None,
) -> None:
    """Register ``file.read``, ``file.write`` and ``file.list``.

    Parameters are validated by the broker against each schema; handlers
    additionally enforce workspace containment and size limits.

    Every tool binds ``path`` to a read or write resource. Without that
    binding a grant that names the tool would authorise *any* file in the
    workspace: containment is not authorisation. The grant must therefore list
    the path it permits, e.g. ``readable_resources=("main.py",)``.
    """

    effective = limits or workspace.limits

    def read_file(path: str) -> ToolResult:
        try:
            # A prefix is what a prompt can hold anyway, so a larger file is
            # previewed rather than refused: refusing would make "read the
            # first part of this file" impossible.
            data = workspace.read_bytes(
                path,
                max_bytes=effective.max_output_chars * 4,
                truncate=True,
            )
        except SandboxSecurityError:
            return _failure("PATH_REJECTED", f"Path rejected: {path!r}.")
        except WorkspaceError:
            return _failure("WORKSPACE_ERROR", f"File unavailable: {path!r}.")
        return ToolResult(
            operation_id="workspace",
            ok=True,
            exit_code=0,
            stdout=data.decode("utf-8", errors="replace"),
            safe_summary=f"Read {len(data)} bytes.",
        )

    def write_file(
        path: str, content: str
    ) -> ToolResult | PublicationCandidate:
        # A write is the only file operation with a lasting effect. Two checks
        # bound it: this one refuses an already-cancelled call before doing any
        # work, and the commit re-checks under the broker's publication lock,
        # immediately before the bytes change. The second check is the decisive
        # one — a stop that wins there leaves no changed bytes.
        if is_cancelled(current_token()):
            return _failure("CANCELLED", "The operation was cancelled.")
        try:
            # An arbitrary Python string can contain an unpaired surrogate,
            # which strict UTF-8 encoding rejects. That must be a typed failure,
            # not an exception escaping the handler.
            encoded = content.encode("utf-8")
        except UnicodeEncodeError:
            return _failure(
                "INVALID_CONTENT", "Content is not representable as UTF-8."
            )

        outcome = ToolResult(
            operation_id="workspace",
            ok=True,
            exit_code=0,
            safe_summary=f"Wrote {len(encoded)} bytes.",
        )

        def commit() -> ToolResult:
            if is_cancelled(current_token()):
                return _failure(
                    "CANCELLED",
                    "The operation was cancelled before it was published.",
                )
            # The quota check walks the tree and can take a while, so the stop
            # is observed again after it. A cancellation that arrives during
            # the check therefore still wins, and nothing is written.
            try:
                workspace.reserve(path, len(encoded))
            except SandboxSecurityError:
                return _failure("PATH_REJECTED", f"Path rejected: {path!r}.")
            except WorkspaceQuotaError:
                return _failure(
                    "QUOTA_EXCEEDED", "The workspace quota is exhausted."
                )
            except WorkspaceError:
                return _failure("WORKSPACE_ERROR", f"File not writable: {path!r}.")
            if is_cancelled(current_token()):
                return _failure(
                    "CANCELLED",
                    "The operation was cancelled while its quota was checked.",
                )
            try:
                workspace.write_bytes(path, encoded)
            except SandboxSecurityError:
                return _failure("PATH_REJECTED", f"Path rejected: {path!r}.")
            except WorkspaceQuotaError:
                # Distinguishes "the file is fine but the workspace is full"
                # from "this path cannot be written", so the caller can act.
                return _failure(
                    "QUOTA_EXCEEDED", "The workspace quota is exhausted."
                )
            except WorkspaceError:
                return _failure("WORKSPACE_ERROR", f"File not writable: {path!r}.")
            return outcome

        return PublicationCandidate(result=outcome, commit=commit)

    def list_directory(path: str = ".") -> ToolResult:
        try:
            names = workspace.list_dir(path)
        except SandboxSecurityError:
            return _failure("PATH_REJECTED", f"Path rejected: {path!r}.")
        except WorkspaceError:
            return _failure("WORKSPACE_ERROR", f"Directory unavailable: {path!r}.")
        return ToolResult(
            operation_id="workspace",
            ok=True,
            exit_code=0,
            stdout="\n".join(names),
            safe_summary=f"Listed {len(names)} entries.",
        )

    registry.register(
        ToolDefinition(
            name="file.read",
            description="Read a UTF-8 text file from the private workspace.",
            parameters=_READ_SCHEMA,
            capability="filesystem",
            resources=(
                ResourceBinding(
                    parameter="path", access="read", kind="file",
                    resolver=workspace.resource_id,
                ),
            ),
        ),
        read_file,
    )
    registry.register(
        ToolDefinition(
            name="file.write",
            description="Write a UTF-8 text file into the private workspace.",
            parameters=_WRITE_SCHEMA,
            capability="filesystem",
            resources=(
                ResourceBinding(
                    parameter="path", access="write", kind="file",
                    resolver=workspace.resource_id,
                ),
            ),
        ),
        write_file,
    )
    registry.register(
        ToolDefinition(
            name="file.list",
            description="List entries in a private workspace directory.",
            parameters=_LIST_SCHEMA,
            capability="filesystem",
            resources=(
                ResourceBinding(
                    parameter="path", access="read", kind="file",
                    resolver=workspace.resource_id,
                ),
            ),
        ),
        list_directory,
    )
