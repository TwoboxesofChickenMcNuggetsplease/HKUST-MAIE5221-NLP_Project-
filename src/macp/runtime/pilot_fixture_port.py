"""Fixture-specific guarded execution over the frozen journal, C broker and Docker boundary."""
from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Literal

from macp.contracts.domain import AclEntry, Artifact, Grant, ModelProposal
from macp.contracts.ports import ExecutionRequest, JobObservation
from macp.runtime.fixture_catalog import fixture_spec
from macp.runtime.fixture_port import (
    FIXTURE_ARGUMENT_MODELS,
    FIXTURE_MAX_CODE_BYTES,
    FIXTURE_MAX_WORKSPACE_BYTES,
    FIXTURE_TIMEOUT_SECONDS,
    FixtureCheckArgs,
    FixtureExecutionError,
    FixtureReadArgs,
    FixtureWriteArgs,
    _VaultCancelToken,
)
from macp.runtime.fixture_port import (
    FixtureExecutorPort as LegacyPort,
)
from macp.runtime.fixture_vault import VaultJob, VaultScope
from macp.runtime.publication import ExportedArtifact, ExportEvidence
from macp.sandbox.docker import SandboxRequest, SandboxRunResult
from macp.sandbox.policy import SandboxLimits
from macp.tools.broker import ToolBroker
from macp.tools.file_tools import register_file_tools
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult
from macp.tools.workspace import PrivateWorkspace


class _NameReadArgs(FixtureReadArgs):
    path: Literal["names.py"]


class _NameWriteArgs(FixtureWriteArgs):
    path: Literal["names.py"]


class _NameCheckArgs(FixtureCheckArgs):
    argv: tuple[
        Literal["python"], Literal["-m"], Literal["pytest"], Literal["-q"],
        Literal["public_tests/test_names.py"],
    ]

_NAME_ARGUMENT_MODELS = MappingProxyType({
    "fs.read": _NameReadArgs, "fs.write": _NameWriteArgs, "python.exec": _NameCheckArgs,
})


def fixture_argument_models(fixture_id: str) -> Mapping[str, type[ModelProposal]]:
    """Expose exactly one source path and one test command, not a union."""
    if fixture_spec(fixture_id).fixture_id == "inclusive-sum":
        return FIXTURE_ARGUMENT_MODELS
    return _NAME_ARGUMENT_MODELS


def fixture_request_allowed(
    request: ExecutionRequest, grant: Grant, *, fixture_id: str = "inclusive-sum",
) -> bool:
    """Pure policy projection shared with owner-thread ToolRuntimeConfig."""
    try:
        model = fixture_argument_models(fixture_id).get(request.tool_name)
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



class FixtureExecutorPort(LegacyPort):
    """Preserve durable claims/cleanup and bind every effect to one fixture."""

    def _current(self, request: ExecutionRequest, job: VaultJob):
        current = self.vault.find_job(job.job_id)
        if (
            current is None
            or current.cancel_requested
            or current.observation.state == "ended"
            or current.plan != job.plan
            or not fixture_request_allowed(request, current.plan.grant, fixture_id=self.vault.spec.fixture_id)
        ):
            return None
        return current.plan.grant


    def _execute_guarded(self, request, job, started) -> JobObservation:
        if self._current(request, job) is None:
            result = self._failure(request, "FIXTURE_AUTHORITY_DENIED")
            observation = self._observation(request, job, result)
            return self.vault.commit_job(
                request, observation, cleanup_ok=True
            ).observation

        scope = VaultScope.from_request(request)
        files = self.vault.read_snapshot(scope, request.snapshot)
        spec = self.vault.spec
        if set(files) != {spec.source_path, spec.public_test}:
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
                resource_ids={spec.source_path: request.arguments.resource_id},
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
                    or tuple(argv) != spec.check_argv
                    or timeout_seconds != FIXTURE_TIMEOUT_SECONDS
                ):
                    return self._failure(request, "FIXTURE_CHECK_DENIED")
                left = (request.deadline_at - datetime.now(UTC)).total_seconds()
                if left <= 0:
                    return self._failure(request, "DEADLINE_EXCEEDED")
                check_entered.append(True)
                observed = self.sandbox.run(
                    SandboxRequest(
                        command=spec.check_argv,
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
                    parameters=fixture_argument_models(spec.fixture_id)["python.exec"].model_json_schema(),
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
                            spec.source_path, max_bytes=FIXTURE_MAX_CODE_BYTES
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
                            *((AclEntry(principal_id=job.plan.root_agent_id, rights=("read",)),)
                              if job.plan.root_agent_id != job.plan.grant.subject_id else ()),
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
