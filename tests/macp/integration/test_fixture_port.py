"""Exercise real C broker/file handlers and the persistent fixture vault.

The offline tests inject an inert sandbox. Only the explicitly marked real
fixture cancellation case executes candidate Python in Docker.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

import macp.runtime.local_fixture_docker as local_fixture
from macp.contracts.domain import Grant, ScopeRequest, derive_operation_id
from macp.contracts.ports import ExecutionFence, ExecutionRequest, OperationIdentity
from macp.runtime.engine import stable_id
from macp.runtime.fixture_port import (
    FIXTURE_ARGUMENT_MODELS,
    FIXTURE_CHECK_ARGV,
    FixtureCheckArgs,
    FixtureExecutionError,
    FixtureExecutorPort,
    FixtureReadArgs,
    FixtureWriteArgs,
    fixture_request_allowed,
)
from macp.runtime.fixture_vault import FixtureVault, VaultError, VaultPlan, VaultScope
from macp.sandbox.docker import DockerAvailability, SandboxRunResult
from macp.storage.sqlite_store import canonical_arguments_hash
from macp.tools.broker import ToolBroker
from macp.tools.workspace import PrivateWorkspace
from macp.workspace.fixture_host import (
    DEFAULT_IMAGE,
    FixtureUnavailable,
    local_docker_executor,
)

REPAIR = "def inclusive_sum(values):\n    return sum(values)\n"


class InertSandbox:
    def __init__(self):
        self.calls = []
        self.cancellations = []
        self.usable = True
        self.on_run = lambda _request: None
        self.outcome = SandboxRunResult(
            ok=True,
            exit_code=0,
            stdout="Synthetic pytest outcome, not executed.",
            stderr="",
            timed_out=False,
            duration_ms=2,
        )

    def availability(self):
        return DockerAvailability("inert", "inert", "test", self.usable)

    def run(self, request, *, cancellation=None):
        self.calls.append((request, threading.get_ident()))
        self.cancellations.append(cancellation)
        self.on_run(request)
        return self.outcome


@pytest.fixture
def fixture_host(tmp_path):
    scope = VaultScope(
        run_id=stable_id("run", "fixture-port"),
        task_id=stable_id("task", "fixture-port"),
        attempt_id=stable_id("attempt", "fixture-port"),
        generation=0,
    )
    resource = stable_id("resource", "fixture-port")
    policy = ScopeRequest(
        tool_capabilities=tuple(FIXTURE_ARGUMENT_MODELS),
        readable_resources=(resource,),
        writable_resources=(resource,),
    )
    grant = Grant(
        grant_id=stable_id("grant", "fixture-port"),
        issuer_id=stable_id("agent", "root"),
        subject_id=stable_id("agent", "worker"),
        project_id=stable_id("project", "fixture-port"),
        run_id=scope.run_id,
        **policy.model_dump(),
        delegable_subset=policy,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
        policy_version="fixture_v1",
    )
    plan = VaultPlan(
        project_id=grant.project_id,
        owner_id=stable_id("user", "fixture-owner"),
        root_agent_id=grant.issuer_id,
        worker_agent_id=grant.subject_id,
        grant=grant,
        source_claim_revision=1,
        source_input_revision=0,
    )
    vault = FixtureVault(tmp_path / "vault")
    base = vault.ensure_base(scope)
    sandbox = InertSandbox()
    port = FixtureExecutorPort(vault, tmp_path / "scratch", sandbox)
    return SimpleNamespace(
        vault=vault,
        base=base,
        scope=scope,
        plan=plan,
        sandbox=sandbox,
        port=port,
        resource=resource,
        tmp_path=tmp_path,
    )


def request(host, tool="fs.read", *, turn=0, snapshot=None, prepare=True, **overrides):
    values = {
        "fs.read": {"resource_id": host.resource, "path": "calculator.py"},
        "fs.write": {
            "resource_id": host.resource,
            "path": "calculator.py",
            "text": REPAIR,
        },
        "python.exec": {
            "resource_id": host.resource,
            "argv": FIXTURE_CHECK_ARGV,
            "timeout_seconds": 30,
        },
    }[tool]
    values.update(overrides.pop("arguments", {}))
    arguments = FIXTURE_ARGUMENT_MODELS[tool](**values)
    operation_id = derive_operation_id(host.scope.attempt_id, turn, 0)
    result = ExecutionRequest(
        identity=OperationIdentity(
            operation_id=operation_id,
            attempt_id=host.scope.attempt_id,
            turn_index=turn,
            command_index=0,
            arguments_hash=canonical_arguments_hash(
                {
                    "tool_name": tool,
                    "arguments": arguments.model_dump(mode="json"),
                }
            ),
        ),
        fence=ExecutionFence(**host.scope.model_dump(exclude={"run_id"})),
        run_id=host.scope.run_id,
        session_id=stable_id("session", "fixture-port"),
        grant_id=host.plan.grant.grant_id,
        tool_name=tool,
        arguments=arguments,
        snapshot=snapshot or host.base,
        deadline_at=overrides.pop("deadline_at", host.plan.grant.expires_at),
        timeout_seconds=overrides.pop("timeout_seconds", 30),
        max_output_bytes=overrides.pop("max_output_bytes", 4000),
        max_workspace_bytes=overrides.pop("max_workspace_bytes", 16 * 1024 * 1024),
        **overrides,
    )
    if prepare:
        host.vault.prepare_request(result, host.plan)
    return result


def execute(host, value):
    return asyncio.run(host.port.submit(value))


def test_c_file_handlers_and_broker_seal_real_immutable_candidate(
    fixture_host, monkeypatch
):
    host = fixture_host
    invocations = []
    original = ToolBroker.dispatch

    def track(broker, operation_id, tool_name, params, grant, **kwargs):
        invocations.append((tool_name, params, threading.get_ident()))
        return original(broker, operation_id, tool_name, params, grant, **kwargs)

    monkeypatch.setattr(ToolBroker, "dispatch", track)
    read = execute(host, request(host))
    assert read.result.ok
    initial = host.vault.read_snapshot(host.scope, host.base)
    assert read.result.stdout == initial["calculator.py"].decode()
    write_request = request(host, "fs.write", turn=1)
    wrote = execute(host, write_request)
    assert wrote.result.ok
    export = host.vault.get_export(host.scope, wrote.job_id)
    assert export.input_snapshot == host.base
    assert export.output_snapshot != host.base
    assert wrote.result.artifact_ids == (export.artifacts[0].artifact.artifact_id,)
    assert (
        export.artifacts[0].artifact.content_hash
        == hashlib.sha256(REPAIR.encode()).hexdigest()
    )
    assert export.artifacts[0].artifact.creation_attempt_id == host.scope.attempt_id
    assert export.artifacts[0].artifact.base_revision == host.base
    assert export.artifacts[0].artifact.acl[0].rights == ("read", "share")
    candidate = host.vault.read_snapshot(host.scope, export.output_snapshot)
    assert candidate["calculator.py"] == REPAIR.encode()
    assert (
        candidate["public_tests/test_calculator.py"]
        == initial["public_tests/test_calculator.py"]
    )
    assert host.vault.read_snapshot(host.scope, host.base) == initial
    assert [entry[0] for entry in invocations] == ["fs.read", "fs.write"]
    assert invocations[1][1] == {"path": "calculator.py", "content": REPAIR}
    assert all(entry[2] != threading.get_ident() for entry in invocations)
    assert host.sandbox.calls == []
    assert list(host.port.workspace_root.iterdir()) == []


@pytest.mark.parametrize("exit_code", [0, 1])
def test_fixed_check_passes_exact_candidate_and_public_test_through_c(
    fixture_host, exit_code
):
    host = fixture_host
    wrote = execute(host, request(host, "fs.write"))
    export = host.vault.get_export(host.scope, wrote.job_id)
    host.sandbox.outcome = replace(
        host.sandbox.outcome, ok=exit_code == 0, exit_code=exit_code
    )
    check_request = request(
        host, "python.exec", turn=1, snapshot=export.output_snapshot
    )
    checked = execute(host, check_request)
    assert checked.result.ok is (exit_code == 0)
    assert checked.result.exit_code == exit_code
    assert checked.termination_confirmed
    ((captured, worker_thread),) = host.sandbox.calls
    assert worker_thread != threading.get_ident()
    assert captured.command == FIXTURE_CHECK_ARGV
    assert captured.files == host.vault.read_snapshot(
        host.scope, export.output_snapshot
    )
    assert set(captured.files) == {"calculator.py", "public_tests/test_calculator.py"}
    assert captured.artifact_paths == ()
    assert not captured.limits.network_enabled
    assert 0 < captured.limits.timeout_seconds <= 30
    assert captured.limits.workspace_mb == 16
    job = host.vault.lookup_request(check_request)
    assert job.check_executed and job.export is None


@pytest.mark.parametrize("case", ["read", "write", "check"])
def test_terminal_replay_inspect_cancel_and_restart_never_rerun(fixture_host, case):
    host = fixture_host
    value = request(
        host, {"read": "fs.read", "write": "fs.write", "check": "python.exec"}[case]
    )
    observed = execute(host, value)
    assert observed.state == "ended"
    before = len(host.sandbox.calls)
    reopened = FixtureVault(host.vault.root)
    other = FixtureExecutorPort(reopened, host.tmp_path / "other-scratch", host.sandbox)
    assert asyncio.run(other.submit(value)) == observed
    assert asyncio.run(other.inspect(observed.job_id)) == observed
    assert asyncio.run(other.cancel(observed.job_id, "Already finished.")) == observed
    assert len(host.sandbox.calls) == before


def test_host_loss_after_claim_never_resubmits_or_fabricates_cleanup(fixture_host):
    host = fixture_host
    value = request(host, "python.exec")
    job, first = host.vault.claim_job(value)
    assert first
    restarted = FixtureExecutorPort(
        FixtureVault(host.vault.root), host.tmp_path / "restarted", host.sandbox
    )
    assert asyncio.run(restarted.submit(value)) == job.observation
    assert asyncio.run(restarted.inspect(job.job_id)).state == "unknown"
    cancelled = asyncio.run(restarted.cancel(job.job_id, "Reconcile old job."))
    assert not cancelled.termination_confirmed and cancelled.result is None
    assert host.sandbox.calls == []


def test_unprepared_or_changed_request_cannot_execute(fixture_host):
    host = fixture_host
    value = request(host, "python.exec", prepare=False)
    with pytest.raises(VaultError, match="not_prepared"):
        execute(host, value)
    host.vault.prepare_request(value, host.plan)
    with pytest.raises(VaultError, match="replay_conflict"):
        execute(host, value.model_copy(update={"max_output_bytes": 100}))
    assert host.sandbox.calls == []


@pytest.mark.parametrize(
    "model,changes",
    [
        (FixtureReadArgs, {"path": "../calculator.py"}),
        (FixtureReadArgs, {"path": "public_tests/test_calculator.py"}),
        (FixtureReadArgs, {"extra": "authority"}),
        (FixtureWriteArgs, {"text": ""}),
        (FixtureWriteArgs, {"text": "x" * (64 * 1024 + 1)}),
        (FixtureCheckArgs, {"argv": ("sh", "-c", "anything")}),
        (FixtureCheckArgs, {"argv": (*FIXTURE_CHECK_ARGV, "--override")}),
        (FixtureCheckArgs, {"timeout_seconds": 31}),
    ],
)
def test_closed_fixture_arguments_reject_new_paths_argv_or_fields(
    fixture_host, model, changes
):
    host = fixture_host
    values = {"resource_id": host.resource}
    if model is FixtureCheckArgs:
        values.update(argv=FIXTURE_CHECK_ARGV, timeout_seconds=30)
    else:
        values["path"] = "calculator.py"
        if model is FixtureWriteArgs:
            values["text"] = REPAIR
    with pytest.raises(ValidationError):
        model(**(values | changes))
    assert host.sandbox.calls == []


@pytest.mark.parametrize(
    "changes",
    [
        {"arguments": {"resource_id": stable_id("resource", "forbidden")}},
        {"deadline_at": datetime.now(UTC) - timedelta(seconds=1)},
        {"timeout_seconds": 31},
        {"max_workspace_bytes": 1024},
    ],
)
def test_denied_scope_or_limits_never_enter_handler(fixture_host, changes):
    host = fixture_host
    value = request(host, "python.exec", **changes)
    assert not fixture_request_allowed(value, host.plan.grant)
    observed = execute(host, value)
    assert observed.state == "ended" and not observed.result.ok
    assert observed.result.error_code == "FIXTURE_AUTHORITY_DENIED"
    assert not host.vault.lookup_request(value).check_executed
    assert host.sandbox.calls == []


def test_missing_daemon_is_broker_denial_not_a_check(fixture_host):
    host = fixture_host
    host.sandbox.usable = False
    value = request(host, "python.exec")
    observed = execute(host, value)
    assert not observed.result.ok
    assert observed.result.error_code == "TOOL_UNAVAILABLE"
    assert not host.vault.lookup_request(value).check_executed
    assert host.sandbox.calls == []


@pytest.mark.parametrize(
    "exit_code,error_code,timed_out",
    [
        (125, None, False),
        (126, None, False),
        (127, None, False),
        (2, None, False),
        (4, None, False),
        (5, None, False),
        (None, "SANDBOX_CREATE_FAILED", False),
        (None, "SANDBOX_TIMEOUT", True),
        (0, "SANDBOX_TRANSFER_FAILED", False),
    ],
)
def test_infrastructure_or_incomplete_test_outcomes_are_not_completed_checks(
    fixture_host, exit_code, error_code, timed_out
):
    host = fixture_host
    host.sandbox.outcome = replace(
        host.sandbox.outcome,
        ok=False,
        exit_code=exit_code,
        error_code=error_code,
        timed_out=timed_out,
    )
    value = request(host, "python.exec")
    observed = execute(host, value)
    assert observed.state == "ended" and not observed.result.ok
    assert not host.vault.lookup_request(value).check_executed


@pytest.mark.parametrize("case", ["cleanup", "exception", "malformed"])
def test_ambiguous_sandbox_outcomes_remain_unknown(fixture_host, case):
    host = fixture_host
    if case == "cleanup":
        host.sandbox.outcome = replace(host.sandbox.outcome, cleanup_ok=False)
    elif case == "malformed":
        host.sandbox.outcome = None
    else:

        def lost(_request):
            raise RuntimeError("Lost the sandbox acknowledgement.")

        host.sandbox.on_run = lost
    value = request(host, "python.exec")
    observed = execute(host, value)
    assert observed.state == "unknown" and observed.result is None
    assert not observed.termination_confirmed
    assert execute(host, value) == observed
    assert (
        asyncio.run(host.port.cancel(observed.job_id, "Cleanup required.")).state
        == "unknown"
    )
    assert len(host.sandbox.calls) == 1
    assert not host.vault.lookup_request(value).check_executed


def test_cancel_during_run_is_unknown_until_observed_cleanup(fixture_host):
    host = fixture_host
    entered, release = threading.Event(), threading.Event()

    def pause(_request):
        entered.set()
        assert release.wait(5)

    host.sandbox.on_run = pause
    value = request(host, "python.exec")

    async def scenario():
        running = asyncio.create_task(host.port.submit(value))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            job = host.vault.lookup_request(value)
            cancelled = await host.port.cancel(job.job_id, "User cancellation.")
            assert cancelled.state == "unknown" and not cancelled.termination_confirmed
            assert (await host.port.inspect(job.job_id)).state == "unknown"
        finally:
            release.set()
        return await running

    observed = asyncio.run(scenario())
    assert observed.state == "ended" and not observed.result.ok
    assert observed.result.error_code == "FIXTURE_AUTHORITY_DENIED"
    assert not host.vault.lookup_request(value).check_executed
    assert len(host.sandbox.calls) == 1


def test_in_flight_python_exec_cancellation_reaches_the_executor(
    fixture_host,
):
    """The shipped python.exec path must hand the stop to the executor.

    The vault records the request on another thread while the sandbox call is
    already running. A snapshot of the flag taken at start would still read
    "not cancelled"; the token has to be live. This drives the same port the
    application uses and asserts the executor observed the stop, that the
    outcome was reported cancelled, and that teardown was confirmed.
    """

    host = fixture_host
    entered, release = threading.Event(), threading.Event()
    seen: list[object] = []
    observed_cancelled: list[bool] = []

    def run(request, *, cancellation=None):
        seen.append(cancellation)
        entered.set()

        def cancelled() -> SandboxRunResult:
            observed_cancelled.append(True)
            return SandboxRunResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                timed_out=False,
                duration_ms=5,
                cancelled=True,
                cleanup_ok=True,
                error_code="SANDBOX_CANCELLED",
            )

        # Poll like DockerExecutor does, so a stale value could not pass. The
        # stop is checked even on the wake-up that observes the release: a stop
        # that landed during the wait must win over "run finished normally".
        while True:
            released = release.wait(0.05)
            if cancellation is not None and cancellation.is_cancelled():
                return cancelled()
            if released:
                return host.sandbox.outcome

    host.sandbox.run = run
    value = request(host, "python.exec")

    async def scenario():
        running = asyncio.create_task(host.port.submit(value))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            job = host.vault.lookup_request(value)
            await host.port.cancel(job.job_id, "User cancellation.")
        finally:
            release.set()
        return await running

    observed = asyncio.run(scenario())

    assert seen and seen[0] is not None, "the executor received no cancellation"
    assert observed_cancelled == [True], "the token never reported the stop"
    assert observed.state == "ended"
    assert observed.termination_confirmed
    assert not observed.result.ok
    assert not host.vault.lookup_request(value).check_executed


@pytest.mark.sandbox
def test_running_local_fixture_is_removed_before_cancel_is_confirmed(
    fixture_host, labelled_containers, monkeypatch, record_property,
):
    """Cancel only after the real pinned pytest run has entered the candidate."""
    host = fixture_host
    try:
        sandbox = local_docker_executor(os.environ.get("MACP_SANDBOX_IMAGE", DEFAULT_IMAGE))
    except FixtureUnavailable as exc:
        pytest.skip(f"Local Docker fixture unavailable: {exc}")
    assert isinstance(sandbox, local_fixture.LocalFixtureDocker)
    host.port = FixtureExecutorPort(host.vault, host.tmp_path / "real-scratch", sandbox)

    # Know our helper's reserved name so readiness and emergency test cleanup
    # never run a command in or remove another sandbox's container.
    nonce = uuid4()
    monkeypatch.setattr(local_fixture, "uuid4", lambda: nonce)
    name = f"macp-{nonce.hex}"
    marker = f".fixture-ready-{nonce.hex}"
    code = (
        "import time\nfrom pathlib import Path\n"
        f"Path({marker!r}).touch()\n"
        "time.sleep(20)\n\n"
        + REPAIR
    )
    environment = local_fixture._child_environment(sandbox.endpoint)

    def docker(*args, check=True):
        return subprocess.run(
            [str(sandbox.docker_bin), *args], env=environment,
            capture_output=True, text=True, check=check, timeout=8,
        )

    def ids():
        return labelled_containers(docker_bin=str(sandbox.docker_bin), env=environment)

    async def scenario():
        write = await host.port.submit(request(host, "fs.write", arguments={"text": code}))
        assert write.result is not None and write.result.ok
        export = host.vault.get_export(host.scope, write.job_id)
        assert export is not None
        value = request(host, "python.exec", turn=1, snapshot=export.output_snapshot)
        before = await asyncio.to_thread(ids)
        running = asyncio.create_task(host.port.submit(value))
        container_id = None
        try:
            deadline = time.monotonic() + 20
            ready = False
            while not running.done() and time.monotonic() < deadline:
                inspected = await asyncio.to_thread(
                    docker, "inspect", "--type", "container", "--format",
                    '{{.Id}} {{.Image}} {{index .Config.Labels "macp.sandbox"}} {{.State.Running}}',
                    name, check=False,
                )
                if inspected.returncode == 0:
                    candidate_id, image, label, state = inspected.stdout.split()
                    assert image == sandbox.image and label == "1" and candidate_id not in before
                    container_id = candidate_id
                    if state == "true":
                        probe = await asyncio.to_thread(
                            docker, "exec", container_id, "test", "-f", f"/workspace/{marker}", check=False,
                        )
                        if probe.returncode == 0:
                            ready = True
                            break
                else:
                    assert f"No such container: {name}" in inspected.stderr, inspected.stderr
                await asyncio.sleep(0.1)
            assert ready, running.result() if running.done() else "Fixture pytest did not start."
            assert container_id in await asyncio.to_thread(ids)
            processes = await asyncio.to_thread(docker, "top", container_id, "-eo", "pid,args")
            assert " ".join(FIXTURE_CHECK_ARGV) in processes.stdout

            job = host.vault.lookup_request(value)
            assert job is not None
            started = time.monotonic()
            pending = await host.port.cancel(job.job_id, "Stop the live fixture pytest.")
            assert pending.state == "unknown" and not pending.termination_confirmed
            observed = await asyncio.wait_for(asyncio.shield(running), timeout=12)
            elapsed = time.monotonic() - started
            after = await asyncio.to_thread(ids)
            record_property("sandbox_container_id", container_id)
            record_property("cancel_to_terminal_seconds", round(elapsed, 3))
            record_property("terminated", observed.termination_confirmed)
            record_property("residual_container_ids", sorted(after - before))

            assert observed.state == "ended" and observed.termination_confirmed
            assert observed.result is not None and not observed.result.ok
            assert observed.result.error_code == "FIXTURE_AUTHORITY_DENIED"
            assert observed.result.artifact_ids == ()
            assert container_id not in after and before == after
            assert not host.vault.lookup_request(value).check_executed
            assert host.vault.get_export(host.scope, job.job_id) is None
            assert host.vault.current_snapshot(host.scope) == export.output_snapshot
            assert await host.port.inspect(job.job_id) == observed
            assert await host.port.submit(value) == observed
        finally:
            try:
                if not running.done():
                    job = host.vault.lookup_request(value)
                    if job is not None:
                        await host.port.cancel(job.job_id, "Clean up the test's own fixture job.")
                    await asyncio.wait_for(asyncio.shield(running), timeout=35)
            finally:
                if container_id is not None and container_id in await asyncio.to_thread(ids):
                    await asyncio.to_thread(docker, "rm", "-f", container_id)

    asyncio.run(scenario())


def test_revocation_during_c_file_write_never_publishes(fixture_host, monkeypatch):
    host = fixture_host
    original = PrivateWorkspace.write_bytes

    def revoke(workspace, path, content, *, cancellation=None):
        result = original(workspace, path, content, cancellation=cancellation)
        if content == REPAIR.encode():
            host.vault.revoke_scope(host.scope)
        return result

    monkeypatch.setattr(PrivateWorkspace, "write_bytes", revoke)
    value = request(host, "fs.write")
    observed = execute(host, value)
    assert observed.state == "ended" and not observed.result.ok
    assert observed.result.artifact_ids == ()
    assert host.vault.get_export(host.scope, observed.job_id) is None
    assert host.vault.current_snapshot(host.scope) == host.base


def test_unicode_streams_fit_total_request_byte_budget(fixture_host):
    host = fixture_host
    host.sandbox.outcome = replace(
        host.sandbox.outcome, stdout="\N{EURO SIGN}" * 5000, stderr="\N{SNOWMAN}" * 5000
    )
    value = request(host, "python.exec", max_output_bytes=127)
    observed = execute(host, value)
    assert observed.result.ok
    total = sum(
        len((text or "").encode("utf-8"))
        for text in (
            observed.result.stdout,
            observed.result.stderr,
            observed.result.safe_summary,
        )
    )
    assert total <= value.max_output_bytes


def test_unknown_job_cannot_be_invented_and_scratch_cannot_overlap_vault(fixture_host):
    host = fixture_host
    with pytest.raises(FixtureExecutionError, match="unavailable"):
        asyncio.run(host.port.inspect(stable_id("job", "unknown")))
    with pytest.raises(ValueError, match="separate"):
        FixtureExecutorPort(host.vault, host.vault.root / "scratch", host.sandbox)
    with pytest.raises(ValueError, match="separate"):
        FixtureExecutorPort(host.vault, host.tmp_path, host.sandbox)


def test_concurrent_duplicate_submit_claims_once(fixture_host):
    host = fixture_host
    entered, release = threading.Event(), threading.Event()

    def pause(_request):
        entered.set()
        assert release.wait(5)

    host.sandbox.on_run = pause
    value = request(host, "python.exec")

    async def scenario():
        first = asyncio.create_task(host.port.submit(value))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            replay = await host.port.submit(value)
            assert replay.state == "unknown"
            assert not replay.termination_confirmed
        finally:
            release.set()
        return await first

    observed = asyncio.run(scenario())
    assert observed.result.ok
    assert execute(host, value) == observed
    assert len(host.sandbox.calls) == 1


def test_async_wait_cancellation_records_pending_until_actual_cleanup(fixture_host):
    host = fixture_host
    entered, release = threading.Event(), threading.Event()

    def pause(_request):
        entered.set()
        assert release.wait(5)

    host.sandbox.on_run = pause
    value = request(host, "python.exec")

    async def scenario():
        running = asyncio.create_task(host.port.submit(value))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
            job = host.vault.lookup_request(value)
            assert job.cancel_requested
            assert job.observation.state == "unknown"
            assert not job.observation.termination_confirmed
        finally:
            release.set()

        async def terminal():
            while True:
                current = host.vault.lookup_request(value)
                if current.observation.state == "ended":
                    return current
                await asyncio.sleep(0.01)

        return await asyncio.wait_for(terminal(), timeout=3)

    job = asyncio.run(scenario())
    assert not job.observation.result.ok
    assert job.cleanup_ok is True and not job.check_executed
    assert len(host.sandbox.calls) == 1


def test_failed_durable_completion_does_not_resubmit_or_publish(
    fixture_host, monkeypatch
):
    host = fixture_host
    value = request(host, "fs.write")
    original = host.vault.commit_job

    def lost(*_args, **_kwargs):
        raise RuntimeError("Journal unavailable after private bytes were sealed.")

    monkeypatch.setattr(host.vault, "commit_job", lost)
    observed = execute(host, value)
    assert observed.state == "unknown" and observed.result is None
    assert host.vault.get_export(host.scope, observed.job_id) is None
    assert host.vault.current_snapshot(host.scope) == host.base
    monkeypatch.setattr(host.vault, "commit_job", original)
    assert execute(host, value) == observed
    assert host.vault.get_export(host.scope, observed.job_id) is None


def test_c_broker_rechecks_revocation_during_availability_probe(fixture_host):
    host = fixture_host
    value = request(host, "python.exec")

    def revoked():
        host.vault.revoke_scope(host.scope)
        return DockerAvailability("inert", "inert", "test", True)

    host.sandbox.availability = revoked
    observed = execute(host, value)
    assert observed.state == "ended" and not observed.result.ok
    assert host.sandbox.calls == []
    assert not host.vault.lookup_request(value).check_executed


def test_port_never_uses_runtime_sqlite_or_a_host_process(fixture_host, monkeypatch):
    host = fixture_host

    def forbidden(*_args, **_kwargs):
        raise AssertionError("The fixture worker crossed the host boundary.")

    monkeypatch.setattr("macp.storage.sqlite_store.SQLiteStore.transaction", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr("subprocess.run", forbidden)
    read = execute(host, request(host))
    wrote = execute(host, request(host, "fs.write", turn=1))
    exported = host.vault.get_export(host.scope, wrote.job_id)
    checked = execute(
        host, request(host, "python.exec", turn=2, snapshot=exported.output_snapshot)
    )
    assert read.result.ok and wrote.result.ok and checked.result.ok
