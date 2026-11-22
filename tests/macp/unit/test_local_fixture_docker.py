"""The local fixture wrapper never runs Docker in these isolated unit tests."""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import macp.runtime.local_fixture_docker as subject
from macp.runtime.fixture_vault import CALCULATOR_PATH, MAX_FILE_BYTES, PUBLIC_TEST_PATH
from macp.runtime.local_fixture_docker import (
    LocalFixtureDocker,
    LocalFixtureDockerError,
)
from macp.sandbox.docker import DockerAvailability, SandboxRequest, SandboxRunResult
from macp.sandbox.policy import SandboxLimits

IMAGE = "sha256:" + "a" * 64
ENDPOINT = "npipe:////./pipe/dockerDesktopLinuxEngine" if os.name == "nt" else "unix:///var/run/docker.sock"
AVAILABILITY = DockerAvailability("client", "server", "1.45", True)
FIXTURE = Path(__file__).resolve().parents[2] / "data/repair_fixtures/inclusive-sum"


def forbidden(*args, **kwargs):
    raise AssertionError("This unit test must not start a process or contact Docker.")


@pytest.fixture(autouse=True)
def no_real_execution(monkeypatch):
    monkeypatch.setattr(subject.subprocess, "Popen", forbidden)
    monkeypatch.setattr(subject, "DockerExecutor", forbidden)


@pytest.fixture
def sandbox():
    # This path is an existing absolute file only; the patched executor never
    # executes it and production preflight supplies the resolved Docker CLI.
    return LocalFixtureDocker(IMAGE, ENDPOINT, docker_bin=Path(sys.executable), availability=AVAILABILITY)


def request(**changes):
    value = SandboxRequest(
        command=("python", "-m", "pytest", "-q", PUBLIC_TEST_PATH),
        files={
            CALCULATOR_PATH: (FIXTURE / "initial/calculator.py").read_bytes(),
            PUBLIC_TEST_PATH: (FIXTURE / PUBLIC_TEST_PATH).read_bytes(),
        },
        limits=SandboxLimits(workspace_mb=16),
    )
    return replace(value, **changes)


def captured(**changes):
    value = SandboxRunResult(
        ok=True, exit_code=0, stdout="4 passed", stderr="", timed_out=False,
        duration_ms=12, cleanup_ok=True,
    )
    return replace(value, **changes)


def payload(sandbox, value=None):
    value = value or request()
    return {
        "nonce": "a" * 32, "image_id": sandbox.image, "endpoint": sandbox.endpoint,
        "docker_bin": str(sandbox.docker_bin), "availability": asdict(sandbox.availability()),
        "limits": asdict(value.limits),
        "files": {name: base64.b64encode(content).decode("ascii") for name, content in value.files.items()},
    }


class FakeProcess:
    def __init__(self, argv, options, *, response=None, timeout=False, returncode=0):
        self.argv, self.options = argv, options
        self.response, self.timeout, self.target_returncode = response, timeout, returncode
        self.stdin = io.BytesIO()
        self.returncode = None
        self.kills, self.waits, self.calls = 0, [], []

    def communicate(self, *, input, timeout):
        decoded = json.loads(input)
        self.calls.append((decoded, timeout))
        if self.timeout:
            raise subprocess.TimeoutExpired(self.argv, timeout)
        output = (
            {"nonce": decoded["nonce"], "result": subject._outcome(captured()).model_dump()}
            if self.response is None else self.response(decoded)
        )
        self.options["stdout"].write(output if isinstance(output, bytes) else json.dumps(output).encode("ascii"))
        self.returncode = self.target_returncode
        return None, None

    def poll(self):
        return self.returncode

    def kill(self):
        self.kills += 1
        self.returncode = -9

    def wait(self, *, timeout):
        self.waits.append(timeout)
        return self.returncode


def fake_process(monkeypatch, **configuration):
    calls = []

    def start(argv, **options):
        process = FakeProcess(argv, options, **configuration)
        calls.append(process)
        return process

    monkeypatch.setattr(subject.subprocess, "Popen", start)
    return calls


@pytest.mark.parametrize("image", ["python:3.11", "python@sha256:" + "a" * 64, "sha256:" + "A" * 64, "", None])
def test_requires_immutable_local_image_id(image):
    with pytest.raises(LocalFixtureDockerError, match="image_not_pinned"):
        LocalFixtureDocker(image, ENDPOINT, docker_bin=Path(sys.executable), availability=AVAILABILITY)


@pytest.mark.parametrize("endpoint", [
    "tcp://localhost:2375", "tcp://remote:2376", "ssh://user@host", "unix:////host/socket",
    "unix:///var/../socket", "unix:///var/./socket", "unix:///socket?x", "unix:///socket%2f",
    "unix:///socket\n", "npipe:////remote/pipe/docker", "npipe:////./pipe/../x", "", None,
])
def test_refuses_nonlocal_or_ambiguous_endpoints(endpoint):
    with pytest.raises(LocalFixtureDockerError, match="endpoint_invalid"):
        LocalFixtureDocker(IMAGE, endpoint, docker_bin=Path(sys.executable), availability=AVAILABILITY)


@pytest.mark.parametrize("endpoint", ["unix:///var/run/docker.sock", "npipe:////./pipe/dockerDesktopLinuxEngine"])
def test_accepts_canonical_local_endpoints(endpoint):
    sandbox = LocalFixtureDocker(IMAGE, endpoint, docker_bin=Path(sys.executable), availability=AVAILABILITY)
    assert sandbox.endpoint == endpoint
    assert sandbox.image == IMAGE
    assert sandbox.availability() == AVAILABILITY
    assert sandbox.docker_bin == Path(sys.executable).resolve()


def test_executable_must_exist_and_be_absolute(tmp_path):
    for path in (Path("docker"), tmp_path / "missing", tmp_path):
        with pytest.raises(LocalFixtureDockerError, match="cli_unavailable"):
            LocalFixtureDocker(IMAGE, ENDPOINT, docker_bin=path, availability=AVAILABILITY)


@pytest.mark.parametrize("availability", [
    None, replace(AVAILABILITY, usable=1), replace(AVAILABILITY, client_version=1),
    replace(AVAILABILITY, reason="x" * 513),
])
def test_availability_is_strict(availability):
    with pytest.raises(LocalFixtureDockerError, match="availability_invalid"):
        LocalFixtureDocker(IMAGE, ENDPOINT, docker_bin=Path(sys.executable), availability=availability)


def test_fixed_environment_does_not_change_parent(monkeypatch):
    for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_API_VERSION", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
        monkeypatch.setenv(key, "untrusted-ambient-value")
    before = dict(os.environ)
    environment = subject._child_environment(ENDPOINT)
    assert {key: value for key, value in environment.items() if key.upper().startswith("DOCKER_")} == {"DOCKER_HOST": ENDPOINT}
    assert environment["PATH"] == before["PATH"]
    assert dict(os.environ) == before


def test_request_is_copied_and_safe_defaults_are_narrow():
    original = request(limits=None)
    copied = subject._request_copy(original)
    assert copied.files == original.files and copied.files is not original.files
    assert copied.limits.workspace_mb == 16
    assert copied.command == subject._ARGV


@pytest.mark.parametrize("changes", [
    {"command": ("python", "-c", "print('unsafe')")},
    {"command": list(subject._ARGV)},
    {"artifact_paths": (CALCULATOR_PATH,)},
    {"artifact_paths": []},
    {"files": {}},
])
def test_invalid_request_is_rejected_without_spawn(sandbox, changes):
    result = sandbox.run(request(**changes))
    assert not result.ok and result.exit_code is None
    assert result.error_code == "LOCAL_FIXTURE_REQUEST_DENIED"
    assert result.cleanup_ok  # No execution was attempted.


@pytest.mark.parametrize("alter", [
    lambda files: files.update({"solution.py": b"solution"}),
    lambda files: files.update({PUBLIC_TEST_PATH: b"assert True"}),
    lambda files: files.update({CALCULATOR_PATH: b""}),
    lambda files: files.update({CALCULATOR_PATH: b"x" * (MAX_FILE_BYTES + 1)}),
    lambda files: files.update({CALCULATOR_PATH: "not bytes"}),
])
def test_files_are_exact_bounded_and_test_is_hash_pinned(sandbox, alter):
    value = request()
    alter(value.files)
    assert sandbox.run(value).error_code == "LOCAL_FIXTURE_REQUEST_DENIED"


@pytest.mark.parametrize("changes", [
    {"cpu_cores": 2}, {"timeout_seconds": 31}, {"memory_mb": 513}, {"pids_limit": 129},
    {"workspace_mb": 17}, {"max_output_chars": 4001}, {"max_output_chars": 0},
    {"read_only_root": False}, {"network_enabled": True}, {"no_new_privileges": False},
    {"run_as_uid": 0}, {"run_as_gid": 0}, {"cpu_cores": float("nan")},
])
def test_limits_cannot_widen_or_disable_boundary(sandbox, changes):
    limits = replace(SandboxLimits(workspace_mb=16), **changes)
    assert sandbox.run(request(limits=limits)).error_code == "LOCAL_FIXTURE_REQUEST_DENIED"


def test_mutated_dataclass_limits_are_revalidated(sandbox):
    limits = SandboxLimits(workspace_mb=16)
    object.__setattr__(limits, "memory_mb", 1.5)
    assert sandbox.run(request(limits=limits)).error_code == "LOCAL_FIXTURE_REQUEST_DENIED"


def test_unavailable_does_not_spawn(sandbox):
    sandbox = LocalFixtureDocker(
        IMAGE, ENDPOINT, docker_bin=sandbox.docker_bin,
        availability=replace(AVAILABILITY, usable=False),
    )
    result = sandbox.run(request())
    assert result.error_code == "SANDBOX_UNAVAILABLE" and result.cleanup_ok


def test_helper_is_fixed_isolated_and_endpoint_pinned(monkeypatch, sandbox):
    calls = fake_process(monkeypatch)
    # A context switch after preflight cannot redirect the eventual child.
    monkeypatch.setenv("DOCKER_HOST", "tcp://changed:2375")
    monkeypatch.setenv("DOCKER_CONTEXT", "changed-after-preflight")
    before = dict(os.environ)
    value = request()
    result = sandbox.run(value)
    assert result == captured()
    assert len(calls) == 1
    process = calls[0]
    assert process.argv[:4] == [sys.executable, "-I", "-c", subject._BOOTSTRAP]
    assert Path(process.argv[4]) == Path(subject.__file__).resolve().parents[2]
    assert process.options["shell"] is False and process.options["close_fds"] is True
    assert process.options["env"]["DOCKER_HOST"] == ENDPOINT
    assert "DOCKER_CONTEXT" not in process.options["env"]
    assert process.options["creationflags"] == (subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    sent, timeout = process.calls[0]
    assert timeout == 30 + subject._HELPER_GRACE_SECONDS
    assert sent["image_id"] == IMAGE and sent["docker_bin"] == str(sandbox.docker_bin)
    assert {name: base64.b64decode(content) for name, content in sent["files"].items()} == value.files
    assert process.kills == 0 and process.waits == [2] and process.stdin.closed
    assert dict(os.environ) == before


def test_helper_timeout_is_unknown_and_never_retried(monkeypatch, sandbox):
    calls = fake_process(monkeypatch, timeout=True)
    result = sandbox.run(request())
    assert not result.ok and not result.cleanup_ok and result.exit_code is None and result.timed_out
    assert result.error_code == "LOCAL_FIXTURE_HELPER_TIMEOUT"
    assert len(calls) == 1 and len(calls[0].calls) == 1
    assert calls[0].kills == 1 and calls[0].waits == [2]


def test_cleanup_errors_cannot_mask_unknown_outcome(monkeypatch, sandbox):
    calls = fake_process(monkeypatch, timeout=True)
    original = subject.subprocess.Popen

    def start(*args, **kwargs):
        process = original(*args, **kwargs)

        def broken(*args, **kwargs):
            raise OSError("lost pipe")

        process.stdin = SimpleNamespace(close=broken)
        process.kill = broken
        return process

    monkeypatch.setattr(subject.subprocess, "Popen", start)
    assert sandbox.run(request()).error_code == "LOCAL_FIXTURE_HELPER_TIMEOUT"
    assert len(calls) == 1


@pytest.mark.parametrize("response", [
    lambda sent: b"not-json", lambda sent: b"x" * (subject._MAX_RESPONSE + 1),
    lambda sent: {"nonce": "wrong", "result": {}}, lambda sent: {}, lambda sent: [],
    lambda sent: {"nonce": sent["nonce"], "result": {**subject._outcome(captured()).model_dump(), "ok": "true"}},
    lambda sent: {"nonce": sent["nonce"], "result": {**subject._outcome(captured()).model_dump(), "exit_code": 1}},
    lambda sent: {"nonce": sent["nonce"], "result": {**subject._outcome(captured()).model_dump(), "stdout": "x" * 4001}},
    lambda sent: {"nonce": sent["nonce"], "result": {**subject._outcome(captured()).model_dump(), "unexpected": True}},
])
def test_malformed_or_inconsistent_receipts_fail_closed(monkeypatch, sandbox, response):
    calls = fake_process(monkeypatch, response=response)
    result = sandbox.run(request())
    assert not result.ok and not result.cleanup_ok and result.exit_code is None
    assert len(calls) == 1


def test_child_nonzero_does_not_trust_an_apparent_receipt(monkeypatch, sandbox):
    fake_process(monkeypatch, returncode=1)
    result = sandbox.run(request())
    assert result.error_code == "LOCAL_FIXTURE_HELPER_FAILED" and not result.cleanup_ok


def run_worker(monkeypatch, data, *, endpoint=ENDPOINT, extra_environment=None, result=None):
    for key in list(os.environ):
        if key.upper().startswith("DOCKER_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("DOCKER_HOST", endpoint)
    for key, value in (extra_environment or {}).items():
        monkeypatch.setenv(key, value)
    stdin = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode("ascii"))
    stdout = io.BytesIO()
    monkeypatch.setattr(subject.sys, "stdin", SimpleNamespace(buffer=stdin))
    monkeypatch.setattr(subject.sys, "stdout", SimpleNamespace(buffer=stdout))
    calls = []

    class CapturingDocker:
        def __init__(self, image, **kwargs):
            self.image, self.options = image, kwargs

        def run(self, request, *, cancellation=None):
            calls.append((self.image, self.options, request))
            return result if result is not None else captured()

    monkeypatch.setattr(subject, "DockerExecutor", CapturingDocker)
    status = subject._worker_main()
    return status, json.loads(stdout.getvalue()), calls


def test_worker_only_dispatches_pinned_files_to_c(monkeypatch, sandbox):
    data = payload(sandbox)
    status, reply, calls = run_worker(monkeypatch, data)
    assert status == 0 and reply == {"nonce": data["nonce"], "result": subject._outcome(captured()).model_dump()}
    assert len(calls) == 1
    image, options, received = calls[0]
    assert image == IMAGE and options == {"docker_bin": str(sandbox.docker_bin), "availability": AVAILABILITY}
    assert received.command == subject._ARGV and received.files == request().files
    assert received.artifact_paths == () and received.limits.workspace_mb == 16


def test_worker_retains_uncertain_cleanup_and_clips_streams(monkeypatch, sandbox):
    result = captured(ok=False, cleanup_ok=False, stdout="x" * 9000, stderr="y" * 9000, error_code="CLEANUP_FAILED")
    status, reply, calls = run_worker(monkeypatch, payload(sandbox), result=result)
    assert status == 0 and len(calls) == 1
    assert reply["result"]["cleanup_ok"] is False
    assert len(reply["result"]["stdout"]) == 4000 and reply["result"]["stdout"].endswith("[truncated]")
    assert len(reply["result"]["stderr"]) == 4000


@pytest.mark.parametrize("options", [
    {"endpoint": "tcp://changed:2375"}, {"extra_environment": {"DOCKER_CONTEXT": "changed"}},
    {"extra_environment": {"DOCKER_TLS_VERIFY": "1"}},
])
def test_worker_refuses_nonfixed_environment_before_c(monkeypatch, sandbox, options):
    status, reply, calls = run_worker(monkeypatch, payload(sandbox), **options)
    assert status == 0 and calls == [] and not reply["result"]["cleanup_ok"]


@pytest.mark.parametrize("alter", [
    lambda value: value.update({"extra": True}), lambda value: value.update({"nonce": "bad"}),
    lambda value: value["files"].update({"solution.py": "eA=="}),
    lambda value: value["files"].update({PUBLIC_TEST_PATH: "eA=="}),
    lambda value: value["files"].update({CALCULATOR_PATH: "invalid%base64"}),
    lambda value: value["limits"].update({"network_enabled": True}),
])
def test_worker_revalidates_wire_request_before_c(monkeypatch, sandbox, alter):
    data = payload(sandbox)
    alter(data)
    status, reply, calls = run_worker(monkeypatch, data)
    assert status == 0 and calls == []
    assert not reply["result"]["ok"] and not reply["result"]["cleanup_ok"]


@pytest.mark.parametrize("raw", [b"{}", b"not-json", b"x" * (subject._MAX_INPUT + 1)])
def test_worker_rejects_malformed_and_oversized_input(monkeypatch, raw):
    status, reply, calls = run_worker(monkeypatch, raw)
    assert status == 0 and calls == [] and not reply["result"]["cleanup_ok"]


@pytest.mark.parametrize("result", [
    captured(artifacts={"unexpected": b"x"}), captured(missing_artifacts=("unexpected",)),
    captured(ok=True, exit_code=1), captured(stdout=b"not-text"),
])
def test_worker_rejects_invalid_c_result_without_retry(monkeypatch, sandbox, result):
    status, reply, calls = run_worker(monkeypatch, payload(sandbox), result=result)
    assert status == 0 and len(calls) == 1
    assert not reply["result"]["ok"] and not reply["result"]["cleanup_ok"]
