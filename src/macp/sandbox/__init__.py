"""Sandbox isolation primitives: path policy, cancellation, Docker execution.

Importing this package performs no I/O and starts no container. The path
policy and the cancellation token are deterministic and safe to unit test
without Docker; the executor only calls the daemon when
:meth:`DockerExecutor.run` is invoked.
"""

from macp.sandbox.cancel import (
    CancellationToken,
    CancelToken,
    NullToken,
    cancellation_scope,
    current_token,
    is_cancelled,
)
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
    "CancelToken",
    "CancellationToken",
    "DockerAvailability",
    "DockerExecutor",
    "NullToken",
    "SandboxLimits",
    "SandboxRequest",
    "SandboxRunResult",
    "SandboxSecurityError",
    "cancellation_scope",
    "current_token",
    "is_cancelled",
    "probe_docker",
    "validate_workspace_path",
]
