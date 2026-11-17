"""Sandbox isolation primitives: path policy and, in week 2, the launcher.

Importing this package performs no I/O and starts no container. The path
policy is deterministic and safe to unit test without Docker.
"""

from macp.sandbox.policy import (
    MAX_WORKSPACE_PATH_LENGTH,
    SandboxLimits,
    SandboxSecurityError,
    validate_workspace_path,
)

__all__ = [
    "MAX_WORKSPACE_PATH_LENGTH",
    "SandboxLimits",
    "SandboxSecurityError",
    "validate_workspace_path",
]
