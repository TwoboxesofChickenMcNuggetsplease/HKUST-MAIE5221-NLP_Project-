"""The ``python.run`` tool: execute a workspace script in the Docker sandbox.

The script must already exist in the private workspace. Only that explicitly
authorized input is streamed into a tmpfs, the interpreter runs with a
read-only root and no network, and only declared artifacts are exported back.
When Docker is not usable the tool refuses with ``SANDBOX_UNAVAILABLE``; it
never runs the script on the host.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import TypeAdapter

from macp.contracts.domain import ArtifactId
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
    WorkspaceRollbackError,
    WorkspaceWriteCancelled,
)

__all__ = ["register_python_tool"]

_MAX_ARTIFACT_BYTES = 8 * 1024 * 1024

_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1, "maxLength": 256},
        "input_paths": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 256},
            "maxItems": 32,
        },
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


@dataclass(frozen=True, slots=True)
class MintedArtifact:
    """Identity and byte evidence for an authorised artifact destination."""

    path: str
    sha256: str
    size: int
    artifact_id: str


ArtifactMinter = Callable[..., str]
ArtifactRegistrar = Callable[[tuple[MintedArtifact, ...]], None]
_ARTIFACT_ID = TypeAdapter(ArtifactId)
_LOGGER = logging.getLogger(__name__)


class _RegistrationFailed(Exception):
    def __init__(self, *, compensated: bool) -> None:
        super().__init__("The artifact registry rejected the batch.")
        self.compensated = compensated


def default_artifact_id(*, path: str, sha256: str, size: int) -> str:
    """Deterministic ``ArtifactId`` for an exported artifact.

    A's ``OperationObservation.artifact_ids`` accepts the ``artifact_<uuid4>``
    grammar, not an arbitrary hash. The value is derived from the destination,
    the content digest and the size, so re-running the same job yields the same
    reference, and the version/variant nibbles are fixed so the grammar holds.

    A host that keeps its own artifact registry should pass its own minter to
    :func:`register_python_tool`; this default exists so the tool is usable
    without one.
    """

    material = f"{path}\x00{sha256}\x00{size}".encode()
    chars = list(hashlib.sha256(material).hexdigest()[:32])
    chars[12] = "4"
    chars[16] = "89ab"[int(chars[16], 16) % 4]
    return "artifact_" + "".join(chars)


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
    artifact_minter: ArtifactMinter = default_artifact_id,
    artifact_registrar: ArtifactRegistrar | None = None,
    artifact_registration_rollback: ArtifactRegistrar | None = None,
) -> None:
    """Register a tool that runs one workspace script in the sandbox.

    Args:
        artifact_minter: Pure ID calculation. IDs are validated before writing
            any artifact, after the broker authorises publication.
        artifact_registrar: Optional host hook called only after all bytes are
            installed. Use an atomic registry operation where possible.
        artifact_registration_rollback: Optional host compensation for a failed
            registrar. Restore only the changes made by this batch, preserving
            any pre-existing records. It must raise if it cannot confirm that.
            Without confirmation, a registrar exception leaves registry state
            unconfirmed even though the filesystem batch is rolled back.
    """

    if artifact_registration_rollback is not None and artifact_registrar is None:
        raise ValueError("Artifact registration rollback requires a registrar.")
    effective = limits or workspace.limits

    def run_python(
        path: str,
        args: list[str] | None = None,
        artifact_paths: list[str] | None = None,
        input_paths: list[str] | None = None,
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

        # Only named paths enter the container: the script plus any declared
        # inputs. A full workspace snapshot would hand the executor files that
        # were never named in the grant, so every input is read individually
        # (after the broker has authorised it as a resource) and the total is
        # bounded by the workspace quota.
        limit = effective.workspace_mb * 1024 * 1024
        files: dict[str, bytes] = {}
        total = 0
        for candidate in (path, *(input_paths or ())):
            try:
                resolved = workspace.resolve(candidate)
                relative = resolved.relative_to(workspace.root).as_posix()
            except SandboxSecurityError:
                return ToolResult(
                    operation_id="sandbox",
                    ok=False,
                    error_code="PATH_REJECTED",
                    safe_summary=f"Input path rejected: {candidate!r}.",
                )
            except (ValueError, OSError, RuntimeError):
                return ToolResult(
                    operation_id="sandbox",
                    ok=False,
                    error_code="PATH_REJECTED",
                    safe_summary=f"Input path rejected: {candidate!r}.",
                )
            if relative in files:
                continue
            if not resolved.is_file():
                return ToolResult(
                    operation_id="sandbox",
                    ok=False,
                    error_code="WORKSPACE_ERROR",
                    safe_summary=f"Input unavailable: {relative!r}.",
                )
            try:
                content = workspace.read_bytes(
                    relative, max_bytes=limit - total
                )
            except WorkspaceQuotaError:
                return ToolResult(
                    operation_id="sandbox",
                    ok=False,
                    error_code="QUOTA_EXCEEDED",
                    safe_summary="The declared inputs exceed the workspace quota.",
                )
            except WorkspaceError:
                return ToolResult(
                    operation_id="sandbox",
                    ok=False,
                    error_code="WORKSPACE_ERROR",
                    safe_summary=f"Input unavailable: {relative!r}.",
                )
            files[relative] = content
            total += len(content)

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
            # A cancellation request says what the host asked for, not what the
            # machine did. If the container could not be confirmed gone, the
            # caller must see that so it can block replacement work; reporting
            # a clean CANCELLED here would hide a possible orphan.
            if cleanup_ok is not True:
                return _tool_result(
                    result,
                    artifact_ids=(),
                    summary=(
                        "The job was cancelled but its container could not be "
                        "confirmed removed."
                    ),
                    error_code="SANDBOX_CLEANUP_FAILED",
                )
            # The executor says what happened to the container; the tool layer
            # speaks the broker's vocabulary. One cancellation code reaches the
            # caller, whichever layer noticed first.
            return _tool_result(
                result,
                artifact_ids=(),
                summary="The sandbox job was cancelled.",
                error_code="CANCELLED",
            )

        # An unconfirmed teardown outranks the job's own verdict: a timed-out
        # job whose container might still be running must not look like an
        # ordinary timeout, or the host would start replacement work beside a
        # possible orphan. ``timed_out`` is preserved by ``_tool_result``.
        if cleanup_ok is not True:
            return _tool_result(
                result,
                artifact_ids=(),
                summary="The sandbox container could not be removed.",
                error_code="SANDBOX_CLEANUP_FAILED",
            )

        if not result.ok:
            return _tool_result(result, artifact_ids=(), summary="Sandbox job failed.")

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

        missing = tuple(getattr(result, "missing_artifacts", ()))
        summary = (
            f"Sandbox job completed; {len(missing)} declared artifact(s) were "
            "not produced."
            if missing
            else "Sandbox job completed."
        )
        # None of these bytes or references are published by the handler.
        candidate = _tool_result(
            result,
            artifact_ids=(),
            summary=summary,
        )

        def commit() -> ToolResult:
            token = current_token()

            def cancelled() -> ToolResult:
                return _tool_result(
                    result, artifact_ids=(), error_code="CANCELLED",
                    summary="The job was cancelled before its artifacts were published.",
                )

            if is_cancelled(token):
                return cancelled()
            try:
                prepared: list[MintedArtifact] = []
                for relative, content in returned.items():
                    digest = hashlib.sha256(content).hexdigest()
                    artifact_id = _ARTIFACT_ID.validate_python(artifact_minter(
                        path=relative, sha256=digest, size=len(content),
                    ))
                    prepared.append(MintedArtifact(relative, digest, len(content), artifact_id))
                minted = tuple(prepared)
                ids = tuple(artifact.artifact_id for artifact in minted)
                if len(set(ids)) != len(ids):
                    raise ValueError("Artifact identifiers must be unique within a batch.")
            except Exception:  # noqa: BLE001 - a faulty trusted minter must not publish
                return _tool_result(
                    result, artifact_ids=(), error_code="ARTIFACT_ID_INVALID",
                    summary="Artifact identifiers could not be prepared; nothing was published.",
                )

            def register() -> None:
                assert artifact_registrar is not None
                try:
                    artifact_registrar(minted)
                except Exception as exc:
                    if artifact_registration_rollback is None:
                        raise _RegistrationFailed(compensated=False) from exc
                    try:
                        artifact_registration_rollback(minted)
                    except Exception as rollback_exc:
                        raise _RegistrationFailed(compensated=False) from rollback_exc
                    raise _RegistrationFailed(compensated=True) from exc

            def report_uncertain(code: str, message: str) -> ToolResult:
                paths = tuple(artifact.path for artifact in minted)
                _LOGGER.error(
                    message,
                    extra={"artifact_paths": paths, "candidate_artifact_ids": ids},
                )
                return _tool_result(
                    result, artifact_ids=(), error_code=code,
                    summary=f"{message} Affected paths: {', '.join(paths)}.",
                )

            try:
                workspace.write_bytes_atomic_batch(
                    returned, cancellation=token,
                    after_install=register if minted and artifact_registrar is not None else None,
                )
            except WorkspaceWriteCancelled:
                return cancelled()
            except WorkspaceRollbackError:
                return report_uncertain(
                    "ARTIFACT_ROLLBACK_FAILED",
                    "Workspace rollback is incomplete; reconcile the batch before retrying.",
                )
            except _RegistrationFailed as exc:
                if not exc.compensated:
                    return report_uncertain(
                        "ARTIFACT_REGISTRATION_UNCERTAIN",
                        "Workspace changes were rolled back; registry state is unconfirmed.",
                    )
                return _tool_result(
                    result, artifact_ids=(), error_code="ARTIFACT_REGISTRATION_FAILED",
                    summary="Registration failed; the registry and workspace were rolled back.",
                )
            except (SandboxSecurityError, WorkspaceError):
                return _tool_result(
                    result, artifact_ids=(), error_code="ARTIFACT_REJECTED",
                    summary="Returned artifacts could not be published.",
                )
            return _tool_result(result, artifact_ids=ids, summary=summary)

        return PublicationCandidate(result=candidate, commit=commit)

    registry.register(
        ToolDefinition(
            name=name,
            description="Run a Python script from the workspace in an isolated container.",
            parameters=_SCHEMA,
            capability="execution",
            requires=("docker",),
            # The script and every declared input are read; the declared
            # destinations are written. Separate authorities, so separate
            # bindings: a grant that may write ``out.txt`` does not thereby may
            # read ``main.py`` — and adding a test file to ``input_paths`` needs
            # its own read grant.
            resources=(
                ResourceBinding(
                    parameter="path",
                    access="read",
                    kind="file",
                    resolver=workspace.resource_id,
                ),
                ResourceBinding(
                    parameter="input_paths",
                    access="read",
                    kind="file",
                    optional=True,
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
