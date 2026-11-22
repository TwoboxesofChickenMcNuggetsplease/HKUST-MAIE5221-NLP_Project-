"""Expose core Agent without importing optional manager/storage integrations."""

from importlib import import_module

_EXPORTS = {
    "Agent": "agent", "CustomizeAgent": "customize_agent",
    "ActionAgent": "action_agent", "AgentManager": "agent_manager",
}
__all__ = list(_EXPORTS)


def __getattr__(name: str):
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{_EXPORTS[name]}", __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
