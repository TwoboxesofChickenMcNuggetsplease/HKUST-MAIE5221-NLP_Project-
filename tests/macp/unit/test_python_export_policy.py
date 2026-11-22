"""Policy and byte-boundary regressions using C's broker and an inert sandbox."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from threading import Event, RLock

import pytest

from macp.runtime.engine import RuntimeBlocked
from macp.runtime.publication import ExportVerifier
from macp.runtime.python_export_broker import run_python_export
from macp.runtime.python_exports import PythonExportHost
from macp.sandbox.docker import SandboxRequest, SandboxRunResult
from tests.macp.integration.test_python_export_bridge import (
    REPORT,
    SCRIPT,
    InertSandbox,
    _host,
    _workspace,
)


def test_batch_ids_resolve_to_the_matching_text_bytes_including_empty_file(tmp_path):
    paths = ("report.txt", "empty.md")  # Deliberately not sorted.
    script = SCRIPT + b"Path('empty.md').write_bytes(b'')\n"
    expected = {"report.txt": REPORT, "empty.md": b""}

    class BatchSandbox(InertSandbox):
        def run(
            self, request: SandboxRequest, *, cancellation=None
        ) -> SandboxRunResult:
            self.calls.append(request)
            assert dict(request.files) == {"write_report.py": script}
            assert request.artifact_paths == paths
            return replace(self.reply, artifacts=expected)

    sandbox = BatchSandbox()
    host = PythonExportHost(
        journal_path=tmp_path / "private" / "jobs.sqlite3",
        script_path="write_report.py",
        script=script,
        artifact_paths=paths,
        sandbox=sandbox,
    )
    with _workspace(tmp_path, host) as run:
        binding = run.bridge.start(run.item_id)
        args = {
            "resource_id": binding.grant.writable_resources[0],
            "path": "write_report.py",
            "artifact_paths": paths,
        }
        run.bridge._run_bound_turn(
            binding,
            run.bridge._worker_projection(binding),
            json.dumps(
                {
                    "kind": "call_tool",
                    "args": {"tool_name": "python.exec", "arguments": args},
                }
            ),
            dispatch_tools=False,
        )
        request, observed = run.dispatch()
        final = host.registered_result(
            run.bridge.controller, run.receipt, observed.operation_id
        )
        (record,) = run.bridge.controller.committed_exports(run.receipt)
        assert len(set(final.artifact_ids)) == len(expected)
        assert record.workspace_bytes == len(script) + sum(map(len, expected.values()))
        for path, artifact_id, entry in zip(
            sorted(paths), final.artifact_ids, record.artifacts, strict=True
        ):
            data = expected[path]
            assert host.read_artifact(request, observed, artifact_id) == data
            assert (
                entry.artifact.artifact_id,
                entry.size_bytes,
                entry.artifact.content_hash,
            ) == (
                artifact_id,
                len(data),
                hashlib.sha256(data).hexdigest(),
            )
            assert entry.artifact.media_type == (
                "text/markdown" if path.endswith(".md") else "text/plain"
            )
        assert len(sandbox.calls) == 1


def test_destination_outside_configured_list_never_dispatches(tmp_path):
    sandbox = InertSandbox()
    host = PythonExportHost(
        journal_path=tmp_path / "private" / "jobs.sqlite3",
        script_path="write_report.py",
        script=SCRIPT,
        artifact_paths=("approved.txt",),
        sandbox=sandbox,
    )
    with _workspace(tmp_path, host) as run:
        with pytest.raises(RuntimeBlocked, match="tool_scope_or_snapshot_denied"):
            run.propose()  # Requests report.txt, not approved.txt.
        assert not [
            item
            for item in run.bridge.runtime.list_outbox(run.receipt.run_id)
            if item.kind == "execute"
        ]
        assert not sandbox.calls


def test_read_scope_without_write_never_starts_sandbox(tmp_path):
    sandbox = InertSandbox()
    host = _host(tmp_path, sandbox)
    with _workspace(tmp_path, host) as run:
        request = run.propose()
        grant = run.bridge.teammate_binding(run.item_id).grant.model_copy(
            update={"writable_resources": ()}
        )
        assert not host.tools.permits(request, grant)
        result, files = run_python_export(
            request,
            grant,
            SCRIPT,
            sandbox,
            current_grant=lambda: grant,
            publication_lock=RLock(),
        )
        assert not result.ok and not result.artifact_ids and not files
        assert not sandbox.calls


def test_unconfirmed_cleanup_stays_inspectable_without_registered_ids(tmp_path):
    sandbox = InertSandbox()
    sandbox.reply = replace(sandbox.reply, cleanup_ok=False)
    host = _host(tmp_path, sandbox)
    with _workspace(tmp_path, host) as run:
        run.propose()
        _, observed = run.dispatch()
        assert observed.state == "unknown" and not observed.termination_confirmed
        assert (
            observed.result is None
            and asyncio.run(host.inspect(observed.job_id)) == observed
        )
        operation = run.bridge.runtime.get_operation(observed.operation_id)
        assert (
            operation.state == "uncertain"
            and operation.job_id == observed.job_id
            and operation.result is None
        )
        assert not run.bridge.controller.committed_exports(run.receipt)
        with pytest.raises(LookupError):
            host.registered_result(
                run.bridge.controller, run.receipt, observed.operation_id
            )
        assert run.bridge.dispatch_tools(run.item_id) == (observed,)
        assert len(sandbox.calls) == 1


def test_interrupted_submit_retains_known_job_for_inspection(tmp_path):
    entered, release = Event(), Event()

    class SlowSandbox(InertSandbox):
        def run(
            self, request: SandboxRequest, *, cancellation=None
        ) -> SandboxRunResult:
            entered.set()
            assert release.wait(5)
            return super().run(request)

    sandbox = SlowSandbox()
    host = _host(tmp_path, sandbox)
    with _workspace(tmp_path, host) as run:
        request = run.propose()
        binding = run.bridge.teammate_binding(run.item_id)
        root = run.bridge.controller.load(run.receipt).root_session.agent_id
        host.tools.prepare_execution(binding, request, root)

        async def interrupt():
            submission = asyncio.create_task(host.submit(request))
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                submission.cancel()
                return await submission
            finally:
                release.set()

        pending = asyncio.run(interrupt())
        assert pending.state == "unknown" and pending.result is None
        assert pending.operation_id == request.identity.operation_id
        final = asyncio.run(host.inspect(pending.job_id))
        assert final.state == "ended" and final.termination_confirmed
        assert (
            final.result is not None
            and not final.result.ok
            and not final.result.artifact_ids
        )
        assert run.bridge.controller.committed_exports(run.receipt) == ()
        assert len(sandbox.calls) == 1


def test_revoking_export_after_byte_verification_prevents_registration(
    tmp_path, monkeypatch
):
    sandbox = InertSandbox()
    host = _host(tmp_path, sandbox)
    prepare = ExportVerifier.prepare

    def verify_then_revoke(verifier, binding, request, observed, *, authorize):
        manifest = prepare(verifier, binding, request, observed, authorize=authorize)
        host.tools.revoke_execution_scope(request.run_id, request.fence)
        return manifest

    monkeypatch.setattr(ExportVerifier, "prepare", verify_then_revoke)
    with _workspace(tmp_path, host) as run:
        request = run.propose()
        with pytest.raises(RuntimeBlocked, match="executor_outcome_uncertain"):
            run.bridge.dispatch_tools(run.item_id)
        assert not run.bridge.controller.committed_exports(run.receipt)
        with pytest.raises(LookupError):
            host.registered_result(
                run.bridge.controller, run.receipt, request.identity.operation_id
            )
        assert len(sandbox.calls) == 1


def test_wide_text_streams_share_the_observation_byte_budget(tmp_path):
    sandbox = InertSandbox()
    text = "\U0001f642" * 500  # Four bytes per character in each stream.
    sandbox.reply = replace(sandbox.reply, stdout=text, stderr=text)
    host = _host(tmp_path, sandbox)
    with _workspace(tmp_path, host) as run:
        run.propose()
        request, observed = run.dispatch()
        result = host.registered_result(
            run.bridge.controller, run.receipt, observed.operation_id
        )
        assert result.ok and result.stdout and result.stderr and result.safe_summary
        assert (
            sum(
                len(v.encode("utf-8"))
                for v in (result.stdout, result.stderr, result.safe_summary)
            )
            <= request.max_output_bytes
        )
