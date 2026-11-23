"""Scoped second fixture on the frozen local-Docker boundary.

The protected helper accepts only inclusive-sum. Reuse its pinned-endpoint
constructor, isolation limits, cleanup reconciliation and bounded receipts;
the new helper additionally admits the reviewed display-name test and files.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import uuid4

from macp.runtime.fixture_catalog import FIXTURE_IDS, FrozenFixture, fixture_spec
from macp.runtime.fixture_vault import MAX_FILE_BYTES
from macp.runtime.local_fixture_docker import (
    _HELPER_GRACE_SECONDS,
    _HELPER_POLL_SECONDS,
    _MAX_INPUT,
    _MAX_RESPONSE,
    LocalFixtureDockerError,
    _child_environment,
    _failure,
    _outcome,
    _read_receipt,
    _reap_helper,
    _StopFile,
)
from macp.runtime.local_fixture_docker import (
    LocalFixtureDocker as LegacyDocker,
)
from macp.sandbox.cancel import is_cancelled
from macp.sandbox.docker import (
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    SandboxRunResult,
)
from macp.sandbox.policy import SandboxLimits

_BOOTSTRAP = (
    "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
    "from macp.runtime.pilot_fixture_docker import _worker_main; "
    "raise SystemExit(_worker_main(Path(sys.argv[2])))"
)


def _fixture_for_files(files: Mapping) -> FrozenFixture:
    if isinstance(files, Mapping) and len(files) == 2:
        for fixture_id in FIXTURE_IDS:
            spec = fixture_spec(fixture_id)
            if set(files) == {spec.source_path, spec.public_test}:
                return spec
    raise LocalFixtureDockerError("local_fixture_files_denied")


def _request_copy(request: SandboxRequest) -> SandboxRequest:
    if type(request) is not SandboxRequest or request.artifact_paths != ():
        raise LocalFixtureDockerError("local_fixture_request_denied")
    spec = _fixture_for_files(request.files)
    if request.command != spec.check_argv:
        raise LocalFixtureDockerError("local_fixture_request_denied")
    files = {name: request.files[name] for name in (spec.source_path, spec.public_test)}
    if any(type(content) is not bytes or not 1 <= len(content) <= MAX_FILE_BYTES for content in files.values()):
        raise LocalFixtureDockerError("local_fixture_file_bound")
    if hashlib.sha256(files[spec.public_test]).hexdigest() != spec.test_sha256:
        raise LocalFixtureDockerError("local_fixture_public_test_hash")
    limits = request.limits or SandboxLimits(workspace_mb=16)
    if type(limits) is not SandboxLimits or not (
        0 < limits.cpu_cores <= 1 and 0 < limits.timeout_seconds <= 30
        and 1 <= limits.memory_mb <= 512 and 1 <= limits.pids_limit <= 128
        and 1 <= limits.workspace_mb <= 16 and 1 <= limits.max_output_chars <= 4000
        and limits.read_only_root is True and limits.network_enabled is False
        and limits.no_new_privileges is True
        and limits.run_as_uid == 65534 and limits.run_as_gid == 65534
        and sum(map(len, files.values())) <= limits.workspace_mb * 1024 * 1024
    ):
        raise LocalFixtureDockerError("local_fixture_limits_denied")
    # Revalidate even dataclass instances altered via object.__setattr__.
    limits = SandboxLimits(**asdict(limits))
    return SandboxRequest(command=spec.check_argv, files=files, limits=limits)


@dataclass(frozen=True, init=False)
class LocalFixtureDocker(LegacyDocker):
    """Run only the fixed command matching the exact reviewed files."""

    def run(
        self, request: SandboxRequest, *, cancellation: object = None
    ) -> SandboxRunResult:
        started = time.monotonic()
        try:
            request = _request_copy(request)
        except Exception:  # noqa: BLE001 - refuse before spawning any helper.
            return _failure("LOCAL_FIXTURE_REQUEST_DENIED", started, cleanup_ok=True)
        if request.command == fixture_spec("inclusive-sum").check_argv:
            return super().run(request, cancellation=cancellation)
        if not self._availability.usable:
            return _failure("SANDBOX_UNAVAILABLE", started, cleanup_ok=True)
        if is_cancelled(cancellation):
            return _failure("SANDBOX_CANCELLED", started, cleanup_ok=True, cancelled=True)
        nonce = uuid4().hex
        payload = json.dumps({
            "nonce": nonce, "image_id": self.image, "endpoint": self.endpoint,
            "docker_bin": str(self.docker_bin), "availability": asdict(self._availability),
            "limits": asdict(request.limits),
            "files": {name: base64.b64encode(content).decode("ascii") for name, content in request.files.items()},
        }, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(payload) > _MAX_INPUT:
            return _failure("LOCAL_FIXTURE_INPUT_LIMIT", started, cleanup_ok=True)
        limits = request.limits
        assert limits is not None  # _request_copy materialises the limits.
        timeout = limits.timeout_seconds + _HELPER_GRACE_SECONDS
        process: subprocess.Popen[bytes] | None = None
        waiter: threading.Thread | None = None
        cancelled = reaped = False
        try:
            # The stop file is private to the two host processes. Its path is
            # neither mounted nor passed into Docker. No OS signal is required.
            with (
                tempfile.TemporaryDirectory(prefix="macp-fixture-control-") as directory,
                tempfile.TemporaryFile(mode="w+b") as output,
            ):
                stop = Path(directory).resolve() / "stop"
                child = process = subprocess.Popen(
                    [sys.executable, "-I", "-c", _BOOTSTRAP,
                     str(Path(__file__).resolve().parents[2]), str(stop)],
                    stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
                    env=_child_environment(self.endpoint), shell=False, close_fds=True,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                state: dict[str, str] = {}

                def wait_for_helper() -> None:
                    try:
                        child.communicate(input=payload, timeout=timeout)
                        state["finished"] = "yes"
                    except subprocess.TimeoutExpired:
                        state["finished"] = "timeout"
                    except Exception:  # noqa: BLE001 - reported as failed below
                        state["finished"] = "error"

                deadline = time.monotonic() + timeout
                waiter = threading.Thread(target=wait_for_helper, daemon=True)
                try:
                    waiter.start()
                    while waiter.is_alive():
                        if not cancelled and is_cancelled(cancellation):
                            cancelled = True
                            stop.touch(exist_ok=False)
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        waiter.join(min(remaining, _HELPER_POLL_SECONDS))
                    if waiter.is_alive() or state.get("finished") == "timeout":
                        result = _failure("LOCAL_FIXTURE_HELPER_TIMEOUT", started, timed_out=True)
                    elif state.get("finished") != "yes" or child.returncode != 0:
                        result = _failure("LOCAL_FIXTURE_HELPER_FAILED", started)
                    else:
                        result = _read_receipt(output, nonce, started)
                finally:
                    reaped = _reap_helper(child, waiter)
        except Exception:  # noqa: BLE001 - do not expose helper diagnostics or infer cleanup.
            result = _failure("LOCAL_FIXTURE_HELPER_FAILED", started)

        if process is not None and not result.cleanup_ok:
            removed = self._reconcile_container(f"macp-{nonce}")
            result = replace(result, cleanup_ok=reaped and removed)
        if cancelled or result.cancelled or is_cancelled(cancellation):
            # A late normal receipt can confirm removal, but not turn an
            # observed stop into a successful check.
            return replace(
                result, ok=False, timed_out=False, cancelled=True,
                error_code="SANDBOX_CANCELLED" if result.cleanup_ok else "SANDBOX_CLEANUP_FAILED",
            )
        return result


def _worker_main(stop: Path) -> int:
    """Private fixed bootstrap; stdout is one bounded JSON receipt, not a CLI."""
    started, nonce = time.monotonic(), ""
    result = _failure("LOCAL_FIXTURE_HELPER_FAILED", started)
    try:
        raw = sys.stdin.buffer.read(_MAX_INPUT + 1)
        if len(raw) > _MAX_INPUT:
            raise LocalFixtureDockerError("helper_input_limit")
        payload = json.loads(raw)
        if set(payload) != {"nonce", "image_id", "endpoint", "docker_bin", "availability", "limits", "files"}:
            raise LocalFixtureDockerError("helper_input_shape")
        nonce = payload["nonce"]
        if not isinstance(nonce, str) or re.fullmatch(r"[0-9a-f]{32}", nonce) is None:
            raise LocalFixtureDockerError("helper_nonce")
        configured = LocalFixtureDocker(
            payload["image_id"], payload["endpoint"], docker_bin=Path(payload["docker_bin"]),
            availability=DockerAvailability(**payload["availability"]),
        )
        if os.environ.get("DOCKER_HOST") != configured.endpoint or any(
            key.upper().startswith("DOCKER_") and key != "DOCKER_HOST" for key in os.environ
        ):
            raise LocalFixtureDockerError("helper_endpoint_not_fixed")
        # The private wire carries no command. Derive it from an exact known
        # file set, then independently recheck both public-test bytes and limits.
        request = _request_copy(SandboxRequest(
            command=_fixture_for_files(payload["files"]).check_argv,
            files={name: base64.b64decode(content, validate=True) for name, content in payload["files"].items()},
            limits=SandboxLimits(**payload["limits"]),
        ))
        # This is the only execution call: C performs all staging, pytest,
        # stdout/status capture and removal in the required container boundary.
        executor = DockerExecutor(
            configured.image, docker_bin=str(configured.docker_bin), availability=configured.availability(),
        )
        result = _outcome(
            executor._run_named(request, name=f"macp-{nonce}", cancellation=_StopFile(stop)),
            request.limits.max_output_chars,
        ).result()
    except Exception:  # noqa: BLE001 - an ambiguous helper outcome never confirms teardown.
        result = _failure("LOCAL_FIXTURE_HELPER_FAILED", started)
    reply = json.dumps({"nonce": nonce, "result": _outcome(result).model_dump(mode="json")}, separators=(",", ":")).encode("ascii")
    if len(reply) > _MAX_RESPONSE:
        return 1
    sys.stdout.buffer.write(reply)
    sys.stdout.buffer.flush()
    return 0
