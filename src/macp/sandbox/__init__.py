"""Sandbox isolation primitives: path policy and Docker execution.

Importing this package performs no I/O and starts no container. The path
policy is deterministic and safe to unit test without Docker; the executor
only calls the daemon when :meth:`DockerExecutor.run` is invoked.
"""

from macp.sandbox.docker import (
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    SandboxRunResult,
    probe_docker,
)
from macp.sandbox.policy import (
    MAX_WORKSPACE_PATH_LENGTH,
    SandboxLimits,
    SandboxSecurityError,
    validate_workspace_path,
)

__all__ = [
    "MAX_WORKSPACE_PATH_LENGTH",
    "DockerAvailability",
    "DockerExecutor",
    "SandboxLimits",
    "SandboxRequest",
    "SandboxRunResult",
    "SandboxSecurityError",
    "probe_docker",
    "validate_workspace_path",
]
