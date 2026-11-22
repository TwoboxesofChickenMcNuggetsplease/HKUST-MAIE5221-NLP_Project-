"""Verify the generic C Python export against the A registry and D's input contract."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

import pytest

from macp.contracts.domain import Artifact
from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import ExecutionRequest, IntakeReceipt, JobObservation
from macp.runtime.engine import RuntimeBlocked
from macp.runtime.publication import ExportRecord
from macp.runtime.python_exports import PythonExportHost
from macp.sandbox.docker import (
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    SandboxRunResult,
)
from macp.storage.sqlite_store import SQLiteStore, SQLiteTransaction
from macp.workspace.bridge import WorkspaceBridge
from macp.workspace.models import ClaimWorkItem, PostMessage, SubmitWorkItem
from macp.workspace.store import WorkspaceStore

# These are the exact script and bytes used by D's PR #21 report diagnostic.
SCRIPT = (
    b"from pathlib import Path\nPath('report.txt').write_bytes(b'Fixture report.\\n')\n"
)
REPORT = b"Fixture report.\n"
REPORT_SHA256 = "cc03c2637da3f6e730aba2d8f931e410d87892a0423e359f724751e7c4ec9ade"


class InertSandbox(DockerExecutor):
    """Only the final Docker boundary is replaced; no script executes locally."""

    def __init__(self, result: SandboxRunResult | None = None) -> None:
        super().__init__("sha256:" + "1" * 64)
        self.calls: list[SandboxRequest] = []
        self.reply = result or SandboxRunResult(
            ok=True,
            exit_code=0,
            stdout="",
            stderr="",
            timed_out=False,
            duration_ms=1,
            artifacts={"report.txt": REPORT},
        )

    def availability(self, *, refresh: bool = False) -> DockerAvailability:
        return DockerAvailability(None, None, None, True)

    def run(
        self, request: SandboxRequest, *, cancellation: object | None = None
    ) -> SandboxRunResult:
        self.calls.append(request)
        assert dict(request.files) == {"write_report.py": SCRIPT}
        assert request.artifact_paths == ("report.txt",)
        return self.reply


def _host(tmp_path: Path, sandbox: DockerExecutor) -> PythonExportHost:
    private = tmp_path / "private"
    private.mkdir(exist_ok=True)
    return PythonExportHost(
        journal_path=private / "jobs.sqlite3",
        sandbox=sandbox,
        script_path="write_report.py",
        script=SCRIPT,
        artifact_paths=("report.txt",),
    )


@dataclass(frozen=True)
class Run:
    bridge: WorkspaceBridge
    receipt: IntakeReceipt
    item_id: str

    def propose(self, *, pin_turns: int = 1) -> ExecutionRequest:
        binding = self.bridge.start(self.item_id)
        response = json.dumps(
            {
                "kind": "call_tool",
                "args": {
                    "tool_name": "python.exec",
                    "arguments": {
                        "resource_id": binding.grant.writable_resources[0],
                        "path": "write_report.py",
                        "artifact_paths": ["report.txt"],
                    },
                },
            }
        )
        # Separate durable admission from dispatch so we observe exactly what D receives.
        turn = self.bridge._run_bound_turn(
            binding,
            self.bridge._worker_projection(binding),
            [response] * pin_turns if pin_turns else None,
            dispatch_tools=False,
        )
        assert turn.decision is not None and turn.decision.kind == "call_tool"
        (request,) = (
            row.payload
            for row in self.bridge.runtime.list_outbox(self.receipt.run_id)
            if row.kind == "execute" and row.state == "pending"
        )
        assert isinstance(request, ExecutionRequest)
        return request

    def dispatch(self) -> tuple[ExecutionRequest, JobObservation]:
        (observed,) = self.bridge.dispatch_tools(self.item_id)
        (request,) = (
            row.payload
            for row in self.bridge.runtime.list_outbox(self.receipt.run_id)
            if row.kind == "execute"
            and row.state == "delivered"
            and row.operation_id == observed.operation_id
        )
        assert isinstance(request, ExecutionRequest)
        return request, observed


@contextmanager
def _workspace(tmp_path: Path, host: PythonExportHost) -> Iterator[Run]:
    database = tmp_path / "runtime.sqlite3"
    with (
        SQLiteStore(
            database, tool_argument_models=host.tools.argument_models
        ) as runtime,
        WorkspaceStore(database) as workspace,
    ):
        setup = workspace.bootstrap()
        member = setup.members[0]
        message = workspace.post(
            member,
            PostMessage(
                thread_id=setup.thread.thread_id,
                body="Export the registered text report.",
                idempotency_key="report-message",
            ),
        )
        item = workspace.submit(
            member,
            SubmitWorkItem(
                source_message_id=message.message_id,
                objective="Export the registered text report.",
                idempotency_key="report-submission",
            ),
        )
        command = workspace.claim(
            member,
            ClaimWorkItem(
                work_item_id=item.work_item_id,
                expected_revision=item.revision,
                idempotency_key="report-claim",
            ),
        )
        bridge = WorkspaceBridge(
            runtime, workspace, tools=host.tools, exports=host.exports
        )
        bridge.reconcile(command.command_id)
        receipt = bridge._receipt(command)
        assert receipt is not None
        yield Run(bridge, receipt, item.work_item_id)


def _as_d_observation(
    result: OperationObservation, operation_id: str
) -> OperationObservation:
    payload = result.model_dump(mode="json", exclude={"schema_version"})
    if find_spec("macp.telemetry.tool_results") is not None:
        # Use the real D adapter when testing the integrated D/PR tree.
        from macp.telemetry.tool_results import tool_result_to_observation

        return tool_result_to_observation(payload, expected_operation_id=operation_id)
    # Standalone A has the frozen contract but not the separately owned D module.
    payload["artifact_ids"] = tuple(payload["artifact_ids"])
    observed = OperationObservation.model_validate(payload)
    assert observed.operation_id == operation_id
    return observed


@dataclass(frozen=True)
class RegisteredPythonReport:
    """D can independently compare the actual bytes, the persisted row, and the final ID."""

    request: ExecutionRequest
    observed: JobObservation
    registered_result: OperationObservation
    export: ExportRecord
    artifact: Artifact
    content: bytes


def _assert_registered(
    run: Run,
    host: PythonExportHost,
    request: ExecutionRequest,
    observed: JobObservation,
) -> RegisteredPythonReport:
    assert observed.state == "ended" and observed.termination_confirmed
    assert observed.fence == request.fence
    result = observed.result
    assert result is not None and result.ok and result.exit_code == 0
    assert result.error_code is None and result.timed_out is False
    expected_operation = request.identity.operation_id
    assert observed.operation_id == result.operation_id == expected_operation
    (artifact_id,) = result.artifact_ids
    operation = run.bridge.runtime.get_operation(expected_operation)
    assert operation is not None and operation.state == "completed"
    assert operation.job_id == observed.job_id and operation.result == result
    final = host.registered_result(
        run.bridge.controller, run.receipt, expected_operation
    )
    assert final == operation.result
    assert _as_d_observation(final, expected_operation) == result

    (record,) = (
        item
        for item in run.bridge.controller.committed_exports(run.receipt)
        if item.identity == request.identity
    )
    assert record.job_id == observed.job_id and record.fence == request.fence
    assert record.run_id == request.run_id == run.receipt.run_id
    assert (record.session_id, record.grant_id) == (
        request.session_id,
        request.grant_id,
    )
    assert record.input_snapshot == request.snapshot
    assert record.output_snapshot.content_hash != record.input_snapshot.content_hash
    (entry,) = record.artifacts
    assert entry.artifact.artifact_id == artifact_id
    assert entry.artifact.creation_attempt_id == request.fence.attempt_id
    assert entry.artifact.generation == request.fence.generation
    assert entry.artifact.base_revision == request.snapshot
    assert entry.artifact.run_id == run.receipt.run_id
    assert entry.artifact.owner_id == run.receipt.owner_id
    with run.bridge.runtime.transaction() as tx:
        artifact = tx.get_artifact(artifact_id)
        assert artifact == entry.artifact
    data = host.read_artifact(request, observed, artifact_id)
    assert data == REPORT and entry.size_bytes == len(data) == 16
    assert (
        entry.artifact.content_hash == hashlib.sha256(data).hexdigest() == REPORT_SHA256
    )
    # Export registration is not test execution, a handoff, or acceptance.
    assert run.bridge.controller.committed_stage_records(run.receipt) == ()
    assert run.bridge.controller.committed_handoffs(run.receipt) == ()
    return RegisteredPythonReport(request, observed, final, record, artifact, data)


def test_same_bytes_have_operation_scoped_ids_and_survive_journal_reopen(tmp_path):
    sandbox = InertSandbox()
    host = _host(tmp_path, sandbox)
    with _workspace(tmp_path, host) as run:
        # The host pins a whole fake transcript at admission, including the repeat.
        pending = run.propose(pin_turns=2)
        assert run.bridge.controller.committed_exports(run.receipt) == ()
        with pytest.raises(LookupError):
            host.registered_result(
                run.bridge.controller, run.receipt, pending.identity.operation_id
            )
        first_request, first = run.dispatch()
        first_id = _assert_registered(
            run, host, first_request, first
        ).artifact.artifact_id
        assert run.bridge.dispatch_tools(run.item_id) == ()
        assert len(sandbox.calls) == 1

        run.propose(pin_turns=0)
        second_request, second = run.dispatch()
        second_id = _assert_registered(
            run, host, second_request, second
        ).artifact.artifact_id
        assert (
            first.operation_id != second.operation_id and first.job_id != second.job_id
        )
        assert first_id != second_id
        reopened = _host(tmp_path, sandbox)
        restored_bridge = WorkspaceBridge(
            run.bridge.runtime,
            run.bridge.workspace,
            tools=reopened.tools,
            exports=reopened.exports,
        )
        assert asyncio.run(reopened.tools.executor.inspect(first.job_id)) == first
        assert (
            reopened.registered_result(
                restored_bridge.controller, run.receipt, first.operation_id
            )
            == first.result
        )
        assert reopened.read_artifact(first_request, first, first_id) == REPORT
        with pytest.raises(LookupError):
            reopened.read_artifact(second_request, second, first_id)
        with pytest.raises(LookupError):
            reopened.read_artifact(first_request, second, second_id)
        assert len(sandbox.calls) == 2


def test_rollback_recovers_same_report_without_rerunning_python(tmp_path, monkeypatch):
    sandbox = InertSandbox()
    host = _host(tmp_path, sandbox)
    with _workspace(tmp_path, host) as run:
        run.propose()
        with monkeypatch.context() as patch:

            def unavailable(*_args):
                raise RuntimeError("The host registry is unavailable.")

            patch.setattr(SQLiteTransaction, "put_artifact", unavailable)
            with pytest.raises(RuntimeBlocked, match="executor_outcome_uncertain"):
                run.bridge.dispatch_tools(run.item_id)
        assert run.bridge.controller.committed_exports(run.receipt) == ()
        (intent,) = (
            row
            for row in run.bridge.runtime.list_outbox(run.receipt.run_id)
            if row.kind == "execute"
        )
        operation = run.bridge.runtime.get_operation(intent.operation_id)
        assert operation.state == "uncertain" and operation.result is None
        with pytest.raises(LookupError):
            host.registered_result(
                run.bridge.controller, run.receipt, intent.operation_id
            )
        sealed = asyncio.run(host.tools.executor.inspect(operation.job_id))
        (sealed_id,) = sealed.result.artifact_ids
        with run.bridge.runtime.transaction() as tx:
            assert tx.get_artifact(sealed_id) is None
        request, recovered = run.dispatch()
        assert recovered == sealed
        assert (
            _assert_registered(run, host, request, recovered).artifact.artifact_id
            == sealed_id
        )
        assert len(sandbox.calls) == 1


@pytest.mark.parametrize(
    "outcome",
    [
        SandboxRunResult(
            ok=False,
            exit_code=1,
            stdout="",
            stderr="Report job failed.",
            timed_out=False,
            duration_ms=1,
            artifacts={"report.txt": REPORT},
            error_code="PROCESS_FAILED",
        ),
        SandboxRunResult(
            ok=True,
            exit_code=0,
            stdout="",
            stderr="",
            timed_out=False,
            duration_ms=1,
            artifacts={},
            missing_artifacts=("report.txt",),
        ),
    ],
    ids=["failed-exit-with-bytes", "successful-exit-missing-report"],
)
def test_failed_or_incomplete_report_is_never_registered(tmp_path, outcome):
    sandbox = InertSandbox(outcome)
    host = _host(tmp_path, sandbox)
    with _workspace(tmp_path, host) as run:
        run.propose()
        request, observed = run.dispatch()
        assert observed.operation_id == request.identity.operation_id
        assert observed.result is not None and not observed.result.ok
        assert (
            observed.result.exit_code == outcome.exit_code
            and observed.result.artifact_ids == ()
        )
        assert (
            run.bridge.runtime.get_operation(observed.operation_id).result
            == observed.result
        )
        assert run.bridge.controller.committed_exports(run.receipt) == ()
        with pytest.raises(LookupError):
            host.registered_result(
                run.bridge.controller, run.receipt, observed.operation_id
            )
        assert len(sandbox.calls) == 1


def run_registered_python_report(
    tmp_path: Path,
    record_property: Callable[[str, object], None] | None = None,
) -> RegisteredPythonReport:
    """Run the real single-script report and return A's committed evidence to D's test."""
    image = os.environ.get("MACP_SANDBOX_IMAGE", "macp-sandbox:week2")
    # Resolve only a local image. This test never pulls an image, runs a build or skips.
    image_id = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", "--", image],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    ).stdout.strip()
    sandbox = DockerExecutor(image_id)
    availability = sandbox.availability()
    assert availability.usable, (
        f"A real Docker daemon is required: {availability.reason}"
    )
    host = _host(tmp_path, sandbox)
    with _workspace(tmp_path, host) as run:
        run.propose()
        request, observed = run.dispatch()
        report = _assert_registered(run, host, request, observed)
        if record_property is not None:
            for name, value in (
                ("image", image_id),
                ("run_id", request.run_id),
                ("job_id", observed.job_id),
                ("operation_id", observed.operation_id),
                ("registered_artifact_id", report.artifact.artifact_id),
                ("report_sha256", report.artifact.content_hash),
            ):
                record_property(name, value)
        return report


@pytest.mark.sandbox
def test_real_python_run_exports_report_with_registered_host_id(
    tmp_path, record_property
):
    report = run_registered_python_report(tmp_path, record_property)
    assert report.registered_result.artifact_ids == (report.artifact.artifact_id,)
