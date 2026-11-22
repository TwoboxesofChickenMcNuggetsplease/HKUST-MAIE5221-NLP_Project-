"""Tool layer: bounded results, a declarative registry, and the broker gateway.

Layout and trust boundaries:

* :mod:`macp.tools.result` — the immutable, size-limited result contract shared
  with the evaluator.
* :mod:`macp.tools.registry` — schemas and handlers, deliberately separated.
* :mod:`macp.tools.broker` — the authorisation gateway; the only supported way
  to run a registered handler.
* :mod:`macp.tools.workspace` — the private host workspace used by the file
  tools.
* :mod:`macp.tools.file_tools` — ``file.read`` / ``file.write`` / ``file.list``.
* :mod:`macp.tools.python_tool` — ``python.run``, executed in Docker.

Importing this package is side-effect free: no tool is registered, no container
is started, and no credentials are read. Wiring happens explicitly in the
runtime composition root.
"""

from macp.tools.broker import PublicationCandidate, ToolBroker, ToolErrorCode
from macp.tools.file_tools import register_file_tools
from macp.tools.python_tool import register_python_tool
from macp.tools.registry import (
    RegisteredTool,
    ToolDefinition,
    ToolRegistry,
    ToolRegistryError,
)
from macp.tools.result import MAX_SAFE_SUMMARY_CHARS, MAX_STREAM_CHARS, ToolResult
from macp.tools.workspace import PrivateWorkspace, WorkspaceError

__all__ = [
    "MAX_SAFE_SUMMARY_CHARS",
    "MAX_STREAM_CHARS",
    "PrivateWorkspace",
    "PublicationCandidate",
    "RegisteredTool",
    "ToolBroker",
    "ToolDefinition",
    "ToolErrorCode",
    "ToolRegistry",
    "ToolRegistryError",
    "ToolResult",
    "WorkspaceError",
    "register_file_tools",
    "register_python_tool",
]
