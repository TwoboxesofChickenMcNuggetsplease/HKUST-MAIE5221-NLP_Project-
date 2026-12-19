"""Bounded v1 execution adapter over C's real broker and isolated executor.

Only the inclusive-sum fixture is admitted. File requests use C's registered
handlers in disposable, private copies; checks use a fixed brokered Docker argv
and the exact sealed candidate/public-test pair. The worker never receives the
runtime SQLite connection. Its separate host-owned vault journals an operation
before any effect and retains immutable outputs and terminal observations.

Cancellation of C's synchronous runner is deliberately conservative: request
cancellation and return unknown until its bounded run reports actual cleanup.
Neither a lost host nor an expired async wait proves that a container stopped.
"""

from __future__ import annotations

import asyncio
import stat
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import Field

from macp.contracts.domain import AclEntry, Artifact, Grant, ModelProposal, ResourceId
from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import ExecutionRequest, JobObservation
from macp.runtime.fixture_vault import FixtureVault, VaultJob, VaultScope
from macp.runtime.publication import ExportedArtifact, ExportEvidence
from macp.sandbox.docker import DockerExecutor, SandboxRequest, SandboxRunResult
from macp.sandbox.policy import SandboxLimits
from macp.tools.broker import ToolBroker
from macp.tools.file_tools import register_file_tools
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult
from macp.tools.workspace import PrivateWorkspace

FIXTURE_CHECK_ARGV = ("python", "-m", "pytest", "-q", "public_tests/test_calculator.py")
FIXTURE_TIMEOUT_SECONDS = 30
FIXTURE_MAX_WORKSPACE_BYTES = 16 * 1024 * 1024
FIXTURE_MAX_CODE_BYTES = 64 * 1024


class FixtureReadArgs(ModelProposal):
    resource_id: ResourceId
    path: Literal["calculator.py"]


class FixtureWriteArgs(FixtureReadArgs):
    text: Annotated[str, Field(min_length=1, max_length=FIXTURE_MAX_CODE_BYTES)]


class FixtureCheckArgs(ModelProposal):
    resource_id: ResourceId
    argv: tuple[
        Literal["python"],
        Literal["-m"],
        Literal["pytest"],
        Literal["-q"],
        Literal["public_tests/test_calculator.py"],
    ]
    timeout_seconds: Literal[30]


FIXTURE_ARGUMENT_MODELS = MappingProxyType(
    {
        "fs.read": FixtureReadArgs,
        "fs.write": FixtureWriteArgs,
        "python.exec": FixtureCheckArgs,
    }
)


class FixtureExecutionError(RuntimeError):
    """An unavailable or ambiguous host fact cannot authorize execution."""


def fixture_request_allowed(request: ExecutionRequest, grant: Grant) -> bool:
    """Pure policy projection shared with owner-thread ToolRuntimeConfig."""
    try:
        model = FIXTURE_ARGUMENT_MODELS.get(request.tool_name)
        if (
            model is None
            or type(request.arguments) is not model
            or request.grant_id != grant.grant_id
            or request.run_id != grant.run_id
            or request.tool_name not in grant.tool_capabilities
            or grant.revocation_state != "active"
            or grant.expires_at <= datetime.now(UTC)
            or request.deadline_at > grant.expires_at
            or request.deadline_at <= datetime.now(UTC)
            or request.timeout_seconds > FIXTURE_TIMEOUT_SECONDS
            or request.max_workspace_bytes < 1024 * 1024
            or request.max_workspace_bytes > FIXTURE_MAX_WORKSPACE_BYTES
            or request.max_workspace_bytes % (1024 * 1024)
        ):
            return False
        model.model_validate(request.arguments)
        scope = (
            grant.writable_resources
            if request.tool_name == "fs.write"
            else grant.readable_resources
        )
        if request.arguments.resource_id not in scope:
            return False
        if request.tool_name == "fs.write":
            return len(request.arguments.text.encode("utf-8")) <= FIXTURE_MAX_CODE_BYTES
        return True
    except Exception:  # noqa: BLE001 - malformed trusted input also fails closed.
        return False


def _clip(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    raw = value.encode("utf-8", errors="replace")
    if len(raw) <= limit:
        return raw.decode("utf-8")
    marker = b"[truncated]"
    if limit < len(marker):
        return raw[:limit].decode("utf-8", errors="ignore")
    return raw[: limit - len(marker)].decode("utf-8", errors="ignore") + marker.decode()


class _VaultCancelToken:
    """Live view of one job's stop flag, handed to the sandbox executor.

    ``cancel()`` runs on another thread while ``run`` is already inside Docker,
    so the executor must read the vault on every poll instead of receiving a
    value captured at start. A job that disappeared, was cancelled, or has
    already reached a terminal state must not keep running.
    """

    __slots__ = ("_job_id", "_vault")

    def __init__(self, vault: FixtureVault, job_id: str) -> None:
        self._vault = vault
        self._job_id = job_id

    def is_cancelled(self) -> bool:
        job = self._vault.find_job(self._job_id)
        return job is None or job.cancel_requested or job.state == "terminal"

    def __repr__(self) -> str:
        return f"_VaultCancelToken(job_id={self._job_id!r})"


class FixtureExecutorPort:
    """Durable idempotent async facade; no runtime DB or model callbacks.

    ``sandbox`` is host dependency injection, not a CLI-selectable fake mode.
    Production composition supplies C's DockerExecutor. Tests may supply an
    inert sandbox double while retaining the actual C broker/file handlers.
    """

    def __init__(
        self, vault: FixtureVault, workspace_root: Path, sandbox: DockerExecutor
    ) -> None:
        root = Path(workspace_root).absolute()
        for path in (root, *root.parents):
            if path.exists() or path.is_symlink():
                info = path.lstat()
                if (
                    stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & 0x400
                ):
                    raise ValueError(
                        "Execution scratch must not follow links or junctions."
                    )
        vault_root = vault.root.resolve(strict=True)
        resolved = root.resolve()
        if resolved.is_relative_to(vault_root) or vault_root.is_relative_to(resolved):
            raise ValueError("Execution scratch and immutable vault must be separate.")
        root.mkdir(parents=True, exist_ok=True)
        self.workspace_root = root.resolve(strict=True)
        if self.workspace_root in {
            Path(self.workspace_root.anchor),
            Path.cwd().resolve(),
        }:
            raise ValueError("Execution scratch cannot be a filesystem root.")
        self.vault, self.sandbox = vault, sandbox
        self.publication_lock = threading.RLock()
        self._slot = threading.BoundedSemaphore(1)

    async def submit(self, request: ExecutionRequest) -> JobObservation:
        request = ExecutionRequest.model_validate(request)
        job, first = self.vault.claim_job(request)
        if not first:
            return job.observation
        try:
            return await asyncio.to_thread(self._execute, request, job)
        except asyncio.CancelledError:
            with self.publication_lock:
                self.vault.request_cancel(job.job_id)
            raise

    async def inspect(self, job_id: str) -> JobObservation:
        job = self.vault.find_job(job_id)
        if job is None:
            raise FixtureExecutionError("fixture_job_unavailable")
        return job.observation

    async def cancel(self, job_id: str, reason: str) -> JobObservation:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Cancellation needs a host reason.")
        with self.publication_lock:
            job = self.vault.find_job(job_id)
            if job is None:
                raise FixtureExecutionError("fixture_job_unavailable")
            if job.observation.state == "ended":
                return job.observation
            return self.vault.request_cancel(job_id).observation

    def _current(self, request: ExecutionRequest, job: VaultJob):
        current = self.vault.find_job(job.job_id)
        if (
            current is None
            or current.cancel_requested
            or current.observation.state == "ended"
            or current.plan != job.plan
            or not fixture_request_allowed(request, current.plan.grant)
        ):
            return None
        return current.plan.grant

    @staticmethod
    def _failure(request, code: str, elapsed: int = 0) -> ToolResult:
        return ToolResult(
            operation_id=request.identity.operation_id,
            ok=False,
            error_code=code,
            duration_ms=elapsed,
            safe_summary="The fixture operation was refused or did not complete.",
        )

    @staticmethod
    def _observation(request, job, result: ToolResult) -> JobObservation:
        summary_limit = min(256, request.max_output_bytes // 4)
        summary = _clip(result.safe_summary, summary_limit)
        budget = request.max_output_bytes - len(summary.encode("utf-8"))
        stdout = _clip(result.stdout, budget // 2)
        stderr = _clip(result.stderr, budget - budget // 2)
        return JobObservation(
            job_id=job.job_id,
            operation_id=request.identity.operation_id,
            fence=request.fence,
            state="ended",
            termination_confirmed=True,
            observed_at=datetime.now(UTC),
            result=OperationObservation(
                operation_id=request.identity.operation_id,
                ok=result.ok,
                error_code=result.error_code,
                stdout=stdout,
                stderr=stderr,
                exit_code=result.exit_code,
                timed_out=result.timed_out,
                duration_ms=result.duration_ms,
                artifact_ids=result.artifact_ids,
                safe_summary=summary,
            ),
        )

    def _execute(self, request: ExecutionRequest, job: VaultJob) -> JobObservation:
        started = time.monotonic()
        with self._slot:
            try:
                return self._execute_guarded(request, job, started)
            except Exception:  # noqa: BLE001 - durable unknown is never replayed.
                # A failed journal or an unobserved cleanup must not become a
                # fabricated terminal failure. The initial durable unknown is
                # sufficient for recovery and prevents a second invocation.
                return self.vault.find_job(job.job_id).observation

    def _execute_guarded(self, request, job, started) -> JobObservation:
        if self._current(request, job) is None:
            result = self._failure(request, "FIXTURE_AUTHORITY_DENIED")
            observation = self._observation(request, job, result)
            return self.vault.commit_job(
                request, observation, cleanup_ok=True
            ).observation

        scope = VaultScope.from_request(request)
        files = self.vault.read_snapshot(scope, request.snapshot)
        if set(files) != {"calculator.py", "public_tests/test_calculator.py"}:
            raise FixtureExecutionError("fixture_snapshot_shape_denied")
        if sum(len(value) for value in files.values()) > request.max_workspace_bytes:
            raise FixtureExecutionError("fixture_snapshot_quota_exceeded")
        remaining = (request.deadline_at - datetime.now(UTC)).total_seconds()
        limits = SandboxLimits(
            timeout_seconds=max(0.001, min(request.timeout_seconds, remaining)),
            workspace_mb=request.max_workspace_bytes // (1024 * 1024),
            max_output_chars=min(4000, max(1, request.max_output_bytes // 8)),
        )
        actual_check: list[SandboxRunResult] = []
        check_entered: list[bool] = []
        with TemporaryDirectory(
            prefix=job.job_id + "-", dir=self.workspace_root
        ) as temp:
            workspace = PrivateWorkspace(
                temp,
                limits=limits,
                resource_ids={"calculator.py": request.arguments.resource_id},
            )
            # Trusted staging is separate from the requested operation. Neither
            # the model nor C's command can select a host source file.
            for relative, content in files.items():
                workspace.write_bytes(relative, content)
            registry = ToolRegistry()
            register_file_tools(registry, workspace, limits=limits)
            for original, alias in (
                ("file.read", "fs.read"),
                ("file.write", "fs.write"),
            ):
                registry.register(
                    replace(
                        registry.get_definition(original), name=alias, capability=None
                    ),
                    registry.get_handler(original),
                )

            def check(resource_id, argv, timeout_seconds):
                # Broker validation and this exact comparison both remain in
                # place. No arbitrary argv reaches DockerExecutor.
                if (
                    resource_id != request.arguments.resource_id
                    or tuple(argv) != FIXTURE_CHECK_ARGV
                    or timeout_seconds != FIXTURE_TIMEOUT_SECONDS
                ):
                    return self._failure(request, "FIXTURE_CHECK_DENIED")
                left = (request.deadline_at - datetime.now(UTC)).total_seconds()
                if left <= 0:
                    return self._failure(request, "DEADLINE_EXCEEDED")
                check_entered.append(True)
                observed = self.sandbox.run(
                    SandboxRequest(
                        command=FIXTURE_CHECK_ARGV,
                        files=MappingProxyType(dict(files)),
                        limits=replace(
                            limits, timeout_seconds=min(limits.timeout_seconds, left)
                        ),
                        artifact_paths=(),
                    ),
                    # The vault records the stop; without this the executor
                    # would keep polling nothing and the job would run to
                    # completion before anyone noticed. Rejection of a late
                    # result is not termination of a running job.
                    cancellation=_VaultCancelToken(self.vault, job.job_id),
                )
                if (
                    not isinstance(observed, SandboxRunResult)
                    or type(observed.ok) is not bool
                    or type(observed.cleanup_ok) is not bool
                    or type(observed.timed_out) is not bool
                    or not isinstance(observed.stdout, str)
                    or not isinstance(observed.stderr, str)
                    or type(observed.duration_ms) is not int
                    or observed.duration_ms < 0
                    or (
                        observed.exit_code is not None
                        and type(observed.exit_code) is not int
                    )
                    or (
                        observed.error_code is not None
                        and not isinstance(observed.error_code, str)
                    )
                    or (
                        observed.ok
                        and (
                            observed.exit_code != 0
                            or observed.timed_out
                            or observed.error_code is not None
                        )
                    )
                    or observed.artifacts
                    or observed.missing_artifacts
                ):
                    raise FixtureExecutionError("fixture_sandbox_result_unavailable")
                actual_check.append(observed)
                return ToolResult(
                    operation_id=request.identity.operation_id,
                    ok=observed.ok and observed.cleanup_ok is True,
                    error_code=(
                        "SANDBOX_CLEANUP_FAILED"
                        if observed.cleanup_ok is not True
                        else observed.error_code
                    ),
                    stdout=observed.stdout,
                    stderr=observed.stderr,
                    exit_code=observed.exit_code,
                    timed_out=observed.timed_out,
                    duration_ms=observed.duration_ms,
                    artifact_ids=(),
                    safe_summary="The fixed fixture check returned a captured sandbox outcome.",
                )

            registry.register(
                ToolDefinition(
                    name="python.exec",
                    description="Run the fixed public fixture test in Docker.",
                    parameters=FixtureCheckArgs.model_json_schema(),
                    resource_parameter="resource_id",
                    resource_access="read",
                    requires=("docker",),
                ),
                check,
                availability_probe=lambda: self.sandbox.availability().usable,
            )
            broker = ToolBroker(
                registry, limits=limits, publication_lock=self.publication_lock
            )
            args = request.arguments.model_dump(mode="json")
            if request.tool_name in {"fs.read", "fs.write"}:
                args.pop("resource_id")
                if "text" in args:
                    args["content"] = args.pop("text")
            result = broker.dispatch(
                request.identity.operation_id,
                request.tool_name,
                args,
                job.plan.grant,
                generation=scope.generation,
                expected_generation=scope.generation,
                deadline_at=request.deadline_at,
                generation_source=lambda: scope.generation,
                cancellation_source=lambda: (
                    self.vault.find_job(job.job_id).cancel_requested
                ),
                grant_source=lambda: self._current(request, job),
            )
            if check_entered and not actual_check:
                return self.vault.commit_job(
                    request, job.observation, cleanup_ok=None
                ).observation
            if actual_check and actual_check[0].cleanup_ok is not True:
                return self.vault.commit_job(
                    request, job.observation, cleanup_ok=False
                ).observation
            with self.publication_lock:
                export = None
                if self._current(request, job) is None:
                    result = self._failure(
                        request,
                        "FIXTURE_AUTHORITY_DENIED",
                        int((time.monotonic() - started) * 1000),
                    )
                elif result.ok and request.tool_name == "fs.write":
                    candidate = self.vault.seal_candidate(
                        scope,
                        request.identity.operation_id,
                        workspace.read_bytes(
                            "calculator.py", max_bytes=FIXTURE_MAX_CODE_BYTES
                        ),
                    )
                    artifact = Artifact(
                        artifact_id=candidate.artifact_id,
                        content_hash=candidate.content_hash,
                        owner_id=job.plan.owner_id,
                        project_id=job.plan.project_id,
                        run_id=request.run_id,
                        media_type="text/plain",
                        base_revision=request.snapshot,
                        creation_attempt_id=scope.attempt_id,
                        generation=scope.generation,
                        acl=(
                            AclEntry(
                                principal_id=job.plan.grant.subject_id,
                                rights=("read", "share"),
                            ),
                            AclEntry(principal_id=job.plan.owner_id, rights=("read",)),
                            AclEntry(
                                principal_id=job.plan.root_agent_id, rights=("read",)
                            ),
                        ),
                    )
                    export = ExportEvidence(
                        identity=request.identity,
                        fence=request.fence,
                        job_id=job.job_id,
                        run_id=request.run_id,
                        session_id=request.session_id,
                        grant_id=request.grant_id,
                        input_snapshot=request.snapshot,
                        output_snapshot=candidate.snapshot,
                        artifacts=(
                            ExportedArtifact(
                                artifact=artifact, size_bytes=candidate.size_bytes
                            ),
                        ),
                        workspace_bytes=candidate.workspace_bytes,
                        source_claim_revision=job.plan.source_claim_revision,
                        source_input_revision=job.plan.source_input_revision,
                    )
                    result = result.validated_copy(
                        {"artifact_ids": (candidate.artifact_id,)}
                    )
                observation = self._observation(request, job, result)
                executed = bool(
                    actual_check
                    and actual_check[0].exit_code in {0, 1}
                    and actual_check[0].error_code is None
                    and actual_check[0].cleanup_ok is True
                    and not actual_check[0].timed_out
                    and result.error_code is None
                    and result.exit_code in {0, 1}
                )
                return self.vault.commit_job(
                    request,
                    observation,
                    cleanup_ok=True,
                    export=export,
                    check_executed=executed,
                ).observation
