"""Opt-in host publication of generic, single-script ``python.run`` text exports.

The runtime capability remains ``python.exec``. The host supplies the script
bytes and allowed destinations; a worker can select only within that scope.
C's path/content handles stay inside the broker adapter. Only the control
store's committed operation and matching export receipt are evaluator evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Annotated

from pydantic import Field, TypeAdapter, model_validator

from macp.contracts.domain import (
    AclEntry,
    AgentId,
    Artifact,
    ArtifactId,
    Grant,
    ModelProposal,
    OperationId,
    RelativePath,
    ResourceId,
    RunId,
    SnapshotRef,
)
from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import (
    ExecutionFence,
    ExecutionRequest,
    IntakeReceipt,
    JobObservation,
)
from macp.runtime.dispatch import ToolRuntimeConfig
from macp.runtime.engine import RuntimeController, stable_id
from macp.runtime.publication import (
    ExportedArtifact,
    ExportEvidence,
    ExportRuntimeConfig,
)
from macp.runtime.python_export_broker import run_python_export
from macp.runtime.python_export_journal import PythonExportJournal
from macp.sandbox.docker import DockerExecutor
from macp.tools.result import ToolResult
from macp.workspace.teammates import TeammateBinding

ExportPath = Annotated[RelativePath, Field(max_length=256)]


class PythonExportArguments(ModelProposal):
    resource_id: ResourceId
    path: ExportPath
    artifact_paths: Annotated[
        tuple[ExportPath, ...], Field(min_length=1, max_length=16)
    ]
    args: Annotated[
        tuple[Annotated[str, Field(max_length=4096)], ...], Field(max_length=64)
    ] = ()

    @model_validator(mode="after")
    def distinct_text_destinations(self) -> PythonExportArguments:
        _check_names(self.path, self.artifact_paths)
        if sum(len(arg.encode("utf-8")) for arg in self.args) > 8192 or any(
            "\0" in arg for arg in self.args
        ):
            raise ValueError("Python arguments must fit the bounded invocation.")
        return self


def _check_names(script: str, outputs: tuple[str, ...]) -> None:
    names = (script, *outputs)
    folded = {name.casefold() for name in names}
    if (
        not script.endswith(".py")
        or not 1 <= len(outputs) <= 16
        or any(not name.endswith((".txt", ".md")) for name in outputs)
        or len(folded) != len(names)
        or any(any(name.startswith(other + "/") for other in folded) for name in folded)
    ):
        raise ValueError("Use distinct script and text output paths.")


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _key(*parts: object) -> str:
    return json.dumps(parts, separators=(",", ":"), ensure_ascii=True)


def _artifact_id(request: ExecutionRequest, job_id: str, path: str, digest: str) -> str:
    return stable_id(
        "artifact",
        _key(
            "python-export/1",
            request.run_id,
            request.identity.operation_id,
            job_id,
            path,
            digest,
        ),
    )


def _operation_result(
    raw: ToolResult, ids: tuple[str, ...], limit: int
) -> OperationObservation:
    """Preserve unavailable streams; bound the combined UTF-8 payload for v1."""

    def clip(value: str | None, size: int) -> str | None:
        if value is None:
            return None
        data = value.encode("utf-8", errors="replace")
        if len(data) <= size:
            return data.decode("utf-8")
        marker = b"[truncated]" if size >= 11 else b""
        return (
            data[: size - len(marker)].decode("utf-8", errors="ignore")
            + marker.decode()
        )

    summary = clip(raw.safe_summary, min(256, limit // 4)) or ""
    remaining = limit - len(summary.encode("utf-8"))
    stderr_size = len((raw.stderr or "").encode("utf-8", errors="replace"))
    stdout = clip(raw.stdout, remaining - min(remaining // 2, stderr_size))
    stderr = clip(raw.stderr, remaining - len((stdout or "").encode("utf-8")))
    return OperationObservation(
        **{
            **raw.model_dump(),
            "artifact_ids": ids,
            "stdout": stdout,
            "stderr": stderr,
            "safe_summary": summary,
        }
    )


class PythonExportHost:
    """Configure one immutable program and its text destinations for a workspace.

    Pass ``tools`` and ``exports`` together to WorkspaceBridge. Use a private
    journal separate from the runtime database, never a sandbox-visible path.
    The default workspace and the fixed repair/check service do not opt in.
    """

    def __init__(
        self,
        *,
        journal_path: Path,
        script_path: str,
        script: bytes,
        artifact_paths: tuple[str, ...],
        sandbox: DockerExecutor,
    ) -> None:
        path_type = TypeAdapter(ExportPath)
        self._path = path_type.validate_python(script_path)
        if type(artifact_paths) is not tuple or not 1 <= len(artifact_paths) <= 16:
            raise ValueError("Configure one to sixteen allowed text destinations.")
        outputs = tuple(path_type.validate_python(value) for value in artifact_paths)
        _check_names(self._path, outputs)
        if type(script) is not bytes or not 0 < len(script) <= 1024 * 1024:
            raise ValueError("Supply a bounded immutable host script.")
        if not re.fullmatch(
            r"(?:sha256:|[A-Za-z0-9._:/-]+@sha256:)[0-9a-f]{64}", sandbox.image
        ):
            raise ValueError("Pin the local Docker image by its content digest.")
        self._script, self._allowed, self._sandbox = script, frozenset(outputs), sandbox
        self._input = (self._path, len(script), _hash(script))
        self._lock = RLock()
        version = "python-export/1:" + _hash(
            _key(
                self._input,
                sorted(outputs),
                sandbox.image,
                type(sandbox).__module__,
                type(sandbox).__qualname__,
            ).encode("ascii")
        )
        self._journal = PythonExportJournal(journal_path)
        self.tools = ToolRuntimeConfig(
            {"python.exec": PythonExportArguments},
            {"python.exec": lambda args, known: args.resource_id in known},
            self,
            self._input_snapshot,
            self._permits,
            version,
            prepare_execution=self._prepare,
            revoke_execution_scope=self._revoke,
        )
        self.exports = ExportRuntimeConfig(
            version, self._resolve, self._verify, self._current
        )

    def _snapshot(
        self,
        run_id: RunId,
        fence: ExecutionFence,
        entries: tuple[tuple[str, int, str], ...] = (),
    ) -> SnapshotRef:
        digest = _hash(_key(sorted((self._input, *entries))).encode("ascii"))
        return SnapshotRef(
            snapshot_id=stable_id(
                "snapshot",
                _key(
                    "python-export/1",
                    run_id,
                    fence.attempt_id,
                    fence.generation,
                    digest,
                ),
            ),
            content_hash=digest,
            revision="python_export_v1",
        )

    def _input_snapshot(self, binding: TeammateBinding) -> SnapshotRef:
        return self._snapshot(
            binding.run.run_id, RuntimeController.fence(binding.attempt)
        )

    def _permits(self, request: ExecutionRequest, grant: Grant) -> bool:
        args = request.arguments
        return (
            type(args) is PythonExportArguments
            and args.path == self._path
            and set(args.artifact_paths) <= self._allowed
            and request.tool_name == "python.exec"
            and request.tool_name in grant.tool_capabilities
            and request.grant_id == grant.grant_id
            and request.run_id == grant.run_id
            and grant.revocation_state == "active"
            and datetime.now(UTC) < request.deadline_at <= grant.expires_at
            and args.resource_id in grant.readable_resources
            and args.resource_id in grant.writable_resources
            and request.snapshot == self._snapshot(request.run_id, request.fence)
            and len(self._script) <= request.max_workspace_bytes
        )

    def _bound(self, binding: TeammateBinding, request: ExecutionRequest) -> bool:
        return (
            binding.session.session_id == request.session_id
            and request.fence == RuntimeController.fence(binding.attempt)
            and self._permits(request, binding.grant)
        )

    def _prepare(
        self,
        binding: TeammateBinding,
        request: ExecutionRequest,
        root_agent_id: AgentId,
    ) -> None:
        if not self._bound(binding, request):
            raise ValueError("Python export execution scope mismatch.")
        self._journal.prepare(
            request,
            binding.grant,
            root_agent_id,
            source_claim_revision=binding.source.claim_revision,
            source_input_revision=binding.source.input_revision,
        )

    def _revoke(self, run_id: RunId, fence: ExecutionFence) -> None:
        with self._lock:
            self._journal.revoke(run_id, fence)

    async def submit(self, request: ExecutionRequest) -> JobObservation:
        job, first = self._journal.claim(request)
        if not first:
            return job
        try:
            return await asyncio.to_thread(self._run, request, job)
        except asyncio.CancelledError:
            self._revoke(request.run_id, request.fence)
            # The job was already claimed. Losing its ID here would leave the
            # control store unable to inspect it after a submission timeout.
            return self._journal.inspect(job.job_id)
        except Exception:  # noqa: BLE001 - retain the inspectable job; never resubmit an ambiguous effect.
            return self._journal.inspect(job.job_id)

    def _run(self, request: ExecutionRequest, job: JobObservation) -> JobObservation:
        def current_grant() -> Grant | None:
            plan = self._journal.plan(request)
            return plan.grant if plan and self._permits(request, plan.grant) else None

        grant = current_grant()
        if grant is None:
            # We claimed the job but never entered the sandbox.
            raw = ToolResult(
                operation_id=job.operation_id,
                ok=False,
                error_code="UNAUTHORIZED",
                safe_summary="Authority expired before execution.",
            )
            outputs: dict[str, bytes] = {}
        else:
            raw, outputs = run_python_export(
                request,
                grant,
                self._script,
                self._sandbox,
                current_grant=current_grant,
                publication_lock=self._lock,
            )
        if raw.operation_id != request.identity.operation_id:
            raise ValueError("Broker result belongs to another operation.")
        ids = tuple(
            _artifact_id(request, job.job_id, path, _hash(outputs[path]))
            for path in sorted(outputs)
        )
        result = _operation_result(raw, ids, request.max_output_bytes)
        ended = JobObservation(
            job_id=job.job_id,
            operation_id=job.operation_id,
            fence=request.fence,
            state="ended",
            termination_confirmed=True,
            observed_at=datetime.now(UTC),
            result=result,
        )
        with self._lock:
            sealed = self._journal.finish(request, ended, outputs)
            if sealed.state == "unknown" and result.ok:
                # Cleanup was observed, but revocation won the publication race.
                # Keep the termination evidence, never the late bytes or IDs.
                refused = result.model_copy(
                    update={
                        "ok": False,
                        "error_code": "CANCELLED",
                        "artifact_ids": (),
                        "stdout": None,
                        "stderr": None,
                        "safe_summary": "",
                    }
                )
                return self._journal.finish(
                    request, ended.model_copy(update={"result": refused}), {}
                )
            return sealed

    async def inspect(self, job_id: str) -> JobObservation:
        return self._journal.inspect(job_id)

    async def cancel(self, job_id: str, reason: str) -> JobObservation:
        if not reason.strip():
            raise ValueError("Cancellation requires a reason.")
        with self._lock:
            return self._journal.cancel(job_id)

    def _resolve(
        self,
        binding: TeammateBinding,
        request: ExecutionRequest,
        observed: JobObservation,
    ) -> ExportEvidence | None:
        if not self._bound(binding, request):
            return None
        plan = self._journal.plan(request)
        files = self._journal.read(request, observed)
        if (
            plan is None
            or plan.grant != binding.grant
            or not files
            or set(files) != set(request.arguments.artifact_paths)
            or observed.result is None
        ):
            return None
        entries = tuple(
            (path, len(data), _hash(data)) for path, data in sorted(files.items())
        )
        artifacts = tuple(
            ExportedArtifact(
                size_bytes=size,
                artifact=Artifact(
                    artifact_id=_artifact_id(request, observed.job_id, path, digest),
                    content_hash=digest,
                    media_type="text/markdown"
                    if path.endswith(".md")
                    else "text/plain",
                    owner_id=binding.run.owner_id,
                    project_id=binding.run.project_id,
                    run_id=request.run_id,
                    base_revision=request.snapshot,
                    creation_attempt_id=request.fence.attempt_id,
                    generation=request.fence.generation,
                    acl=(
                        AclEntry(
                            principal_id=plan.grant.subject_id, rights=("read", "share")
                        ),
                        AclEntry(principal_id=binding.run.owner_id, rights=("read",)),
                        AclEntry(principal_id=plan.root_agent_id, rights=("read",)),
                    ),
                ),
            )
            for path, size, digest in entries
        )
        if (
            tuple(entry.artifact.artifact_id for entry in artifacts)
            != observed.result.artifact_ids
        ):
            return None
        return ExportEvidence(
            identity=request.identity,
            fence=request.fence,
            job_id=observed.job_id,
            run_id=request.run_id,
            session_id=request.session_id,
            grant_id=request.grant_id,
            input_snapshot=request.snapshot,
            output_snapshot=self._snapshot(request.run_id, request.fence, entries),
            artifacts=artifacts,
            workspace_bytes=len(self._script)
            + sum(entry.size_bytes for entry in artifacts),
            source_claim_revision=plan.source_claim_revision,
            source_input_revision=plan.source_input_revision,
        )

    def _verify(
        self,
        binding: TeammateBinding,
        request: ExecutionRequest,
        observed: JobObservation,
        evidence: ExportEvidence,
    ) -> bool:
        # Rebuild the entire manifest from exact, immutable per-job blobs, not
        # from a worker path, a mutable workspace or a C-supplied digest.
        return self._resolve(binding, request, observed) == evidence

    def _current(
        self,
        binding: TeammateBinding,
        request: ExecutionRequest,
        observed: JobObservation,
        evidence: ExportEvidence,
    ) -> bool:
        # Only bounded plan/revocation metadata is consulted inside the control
        # DB transaction; the immutable byte verification has already finished.
        plan = self._journal.plan(request)
        return (
            plan is not None
            and plan.grant == binding.grant
            and self._bound(binding, request)
            and observed.operation_id == request.identity.operation_id
            and evidence.source_claim_revision
            == plan.source_claim_revision
            == binding.source.claim_revision
            and evidence.source_input_revision
            == plan.source_input_revision
            == binding.source.input_revision
        )

    def registered_result(
        self,
        controller: RuntimeController,
        receipt: IntakeReceipt,
        operation_id: OperationId,
    ) -> OperationObservation:
        """Trusted evaluator handoff: never hand out IDs from an uncommitted job."""
        if controller.exports is self.exports and any(
            record.identity.operation_id == operation_id
            and record.config_version == self.exports.config_version
            for record in controller.committed_exports(receipt)
        ):
            op = controller.store.get_operation(operation_id)
            if op is not None and op.state == "completed" and op.result is not None:
                return op.result
        raise LookupError("No registered Python export for this run and operation.")

    def read_artifact(
        self,
        request: ExecutionRequest,
        observed: JobObservation,
        artifact_id: ArtifactId,
    ) -> bytes:
        """Host-private byte verification, not publication or a user-facing read ACL."""
        if observed.result is not None and artifact_id in observed.result.artifact_ids:
            files = self._journal.read(request, observed)
            for path, data in (files or {}).items():
                if (
                    _artifact_id(request, observed.job_id, path, _hash(data))
                    == artifact_id
                ):
                    return data
        raise LookupError("No matching immutable bytes in this job.")
