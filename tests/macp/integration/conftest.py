"""Shared fixtures for integration tests that need a real Docker daemon.

The week-2 isolation suite keeps its own module-scoped fixture; new week-3
suites share this one so the probe and the image check live in one place.

An unexecuted check is reported as *not run*: when the daemon or the image is
missing the fixture skips, it never silently passes.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable

import pytest

from macp.sandbox.docker import DockerExecutor, probe_docker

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
    )
    if probe.returncode != 0:
        pytest.skip(f"sandbox image {IMAGE!r} is not built")
    return DockerExecutor(IMAGE)


@pytest.fixture()
def labelled_containers() -> Callable[[], list[str]]:
    """Reader for every container the sandbox created, running or not.

    Teardown is judged by the label rather than by the process a test happens
    to know about: a leaked container is exactly what a name-based check misses.
    """

    def read() -> list[str]:
        # A query that failed says nothing about the daemon. Treating empty
        # stdout as "no containers" would turn a broken check into a clean
        # result, so a non-zero status raises. Callers compare the returned
        # container IDs as sets: a count cannot tell a leak from a restart.
        completed = subprocess.run(
            ["docker", "ps", "-aq", "--filter", "label=macp.sandbox=1"],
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
        return completed.stdout.split()

    return read
