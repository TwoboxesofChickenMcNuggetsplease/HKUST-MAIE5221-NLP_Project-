"""Shared fixtures for real Docker and offline workspace integration tests.

An unexecuted check is reported as *not run*: when the daemon or the image is
missing the fixture skips, it never silently passes.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest

from macp.sandbox.docker import DockerExecutor, probe_docker

if TYPE_CHECKING:
    from tests.macp.integration.week03_host import FakeTurnHost

IMAGE = os.environ.get("MACP_SANDBOX_IMAGE", "macp-sandbox:week2")


@pytest.fixture(scope="session")
def sandbox_executor() -> DockerExecutor:
    """A real executor, or a skip that names the missing prerequisite."""

    availability = probe_docker()
    if not availability.usable:
        pytest.skip(f"docker daemon unavailable: {availability.reason}")
    probe = subprocess.run(
        ["docker", "image", "inspect", IMAGE],
        capture_output=True,
        check=False,
        timeout=30,
    )
    if probe.returncode != 0:
        pytest.skip(f"sandbox image {IMAGE!r} is not built")
    return DockerExecutor(IMAGE)


@pytest.fixture()
def labelled_containers() -> Callable[..., set[str]]:
    """Reader for every container the sandbox created, running or not.

    Teardown is judged by the label rather than by the process a test happens
    to know about: a leaked container is exactly what a name-based check misses.
    """

    def read(*, docker_bin: str = "docker", env: dict[str, str] | None = None) -> set[str]:
        # A query that failed says nothing about the daemon. Treating empty
        # stdout as "no containers" would turn a broken check into a clean
        # result, so a non-zero status raises. Callers compare the returned
        # container IDs as sets: a count cannot tell a leak from a restart.
        completed = subprocess.run(
            [docker_bin, "ps", "-aq", "--no-trunc", "--filter", "label=macp.sandbox=1"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                "docker ps failed; a residual-container check cannot be "
                f"trusted: {completed.stderr.strip()}"
            )
        ids = set(completed.stdout.split())
        if any(re.fullmatch(r"[0-9a-f]{64}", item) is None for item in ids):
            raise RuntimeError("docker ps did not return full container IDs.")
        return ids

    return read


@pytest.fixture
def week03_host(week02_no_network) -> FakeTurnHost:
    from macp.workspace.coder_demo import make_demo_case
    from tests.macp.integration.week03_host import FakeTurnHost

    return FakeTurnHost(make_demo_case().host)
