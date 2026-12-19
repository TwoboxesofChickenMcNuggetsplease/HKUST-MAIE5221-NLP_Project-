"""Tool registry: declarative schemas, separated from executable handlers.

The registry owns *what a tool looks like* and *whether it is installed*. It
does not own authority and it does not execute anything. That separation is
the whole point: a model may be shown every registered tool, while the broker
independently decides whether the current :class:`~macp.contracts.domain.Grant`
permits a call.

Registration stores two independent objects per tool:

* a :class:`ToolDefinition` — name, description, JSON Schema, capability tag.
  This is the only part that is ever projected into a prompt.
* a handler :class:`~collections.abc.Callable` — never serialised, never shown
  to a model, and only reachable through :meth:`ToolRegistry.get_handler`,
  which is intended for :class:`macp.tools.broker.ToolBroker`.

Availability is a third, optional axis. A tool can be registered, advertised
to a model, and still be unavailable because its runtime prerequisite (Docker,
a fixture, a credential-free local interpreter) is missing. Availability must
never be confused with permission.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

__all__ = [
    "AvailabilityProbe",
    "RegisteredTool",
    "ResourceBinding",
    "ToolDefinition",
    "ToolHandler",
    "ToolRegistry",
    "ToolRegistryError",
]

#: A handler receives keyword arguments that have already been schema-checked
#: and returns either a raw value or a pre-built ``ToolResult``. The broker
#: normalises whatever comes back.
ToolHandler = Callable[..., Any]

#: A cheap predicate: ``True`` means the tool can run in this environment.
AvailabilityProbe = Callable[[], bool]

_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")

#: Guards against a pathological schema tree exhausting the stack or memory
#: during registration. JSON Schema documents are shallow in practice.
_MAX_SCHEMA_DEPTH = 64


def _freeze_json(value: Any, *, depth: int = 0) -> Any:
    """Recursively copy a JSON value into an immutable structure.

    ``MappingProxyType`` alone would protect only the outer object; a caller
    could still mutate ``parameters["properties"]["path"]["enum"]``. Every
    mapping becomes a proxy and every sequence becomes a tuple, so the stored
    schema is read-only at every level.

    Raises:
        ToolRegistryError: If the value contains a non-JSON object or exceeds
            the depth budget.
    """

    if depth > _MAX_SCHEMA_DEPTH:
        raise ToolRegistryError("The parameter schema is nested too deeply.")
    if isinstance(value, Mapping):
        return MappingProxyType(
            {str(key): _freeze_json(item, depth=depth + 1) for key, item in value.items()}
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item, depth=depth + 1) for item in value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ToolRegistryError(
        "The parameter schema must contain only JSON values, "
        f"not {type(value).__name__}."
    )


def _thaw_json(value: Any) -> Any:
    """Return a fresh, mutable JSON copy of a frozen schema tree.

    Consumers such as ``jsonschema`` and provider adapters expect ordinary
    ``dict``/``list`` values. Handing them a fresh copy means adapting a schema
    for a provider cannot write back into the registry.
    """

    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


def _close_awaitable(value: Any) -> None:
    """Close a coroutine that was produced where a plain value was required.

    Both the ``close`` lookup and its invocation are inside the boundary: a
    custom awaitable may expose a ``close`` property that raises. Only
    ``Exception`` is caught, so cancellation semantics are untouched.
    """

    try:
        close = getattr(value, "close", None)
        if callable(close):
            close()
    except Exception:  # noqa: BLE001, S110 - best-effort cleanup
        pass


class ToolRegistryError(ValueError):
    """Raised for programmer errors in tool registration, never for requests.

    A duplicate name or a malformed schema is a deployment defect, so it
    surfaces loudly at import time. Request-time rejections are reported as a
    failed ``ToolResult`` by the broker instead.
    """


@dataclass(frozen=True, slots=True)
class ResourceBinding:
    """One argument that carries resource identifiers, and how it is used.

    A tool can bind more than one argument: ``python.run`` reads the script it
    executes and writes the artifacts it declares, and those are different
    authorities. A single binding cannot express that, and treating the whole
    call as "write" would silently grant read access to the script path.

    Attributes:
        parameter: Name of the schema property carrying the identifier(s).
        access: ``"read"`` or ``"write"``; selects which grant set applies.
        kind: What the identifier names — a workspace file, an exported
            artifact, or a confirmed note.
        optional: When true, an absent parameter means "the caller named no
            resource", which is permitted; a present value is still checked in
            full. Used for ``python.run``'s artifact destinations, which may
            legitimately be empty, not for a file path, which must be named.
    """

    parameter: str
    access: Literal["read", "write"] = "read"
    kind: Literal["file", "artifact", "note"] = "file"
    optional: bool = False
    # Human-facing workspace tools may receive a canonical path while a typed
    # host Grant carries a ResourceId.  The resolver is host-owned and is
    # never exposed in the provider-facing schema.  Generic resource tools can
    # leave it unset and pass ResourceId values directly.
    resolver: Callable[[str], str | None] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.parameter, str) or not self.parameter:
            raise ToolRegistryError("A resource binding needs a parameter name.")
        if not isinstance(self.optional, bool):
            raise ToolRegistryError("A resource binding optional flag must be bool.")
        if self.resolver is not None and not callable(self.resolver):
            raise ToolRegistryError("A resource binding resolver must be callable.")
        if self.access not in {"read", "write"}:
            raise ToolRegistryError(
                f"Resource binding {self.parameter!r} access must be 'read' or "
                "'write'."
            )
        if self.kind not in {"file", "artifact", "note"}:
            raise ToolRegistryError(
                f"Resource binding {self.parameter!r} kind must be 'file', "
                "'artifact', or 'note'."
            )


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """The declarative, model-safe half of a tool.

    Attributes:
        name: Stable tool name; the key used by grants and by model output.
        description: One-paragraph, model-facing explanation of what the tool
            does and when to use it. Keep it free of host paths.
        parameters: A JSON Schema object describing the accepted arguments.
            It is copied into an immutable mapping at construction so a caller
            cannot mutate the registry through a shared reference.
        capability: Optional capability tag used by policy when a grant is
            expressed in capability terms rather than tool names.
        requires: Human-readable prerequisites, e.g. ``("docker",)``. Purely
            documentary; enforcement belongs to the availability probe.
        resource_parameter: Name of the argument that carries the resource
            identifier(s) this call touches, e.g. ``"path"``. When set, the
            broker additionally requires every named resource to appear in the
            grant's ``readable_resources`` or ``writable_resources``. When
            ``None`` the tool is treated as resource-free (for example a
            schema-formatting helper) and only tool-level authority is checked.
        resource_access: Whether the shorthand resource is read or written.
            Selects which grant set is consulted. A single ``"write"``
            declaration does not imply read authority, and vice versa.
        resources: Full list of bindings. Use this when a tool touches more
            than one argument with different authority — for example a script
            it reads and artifacts it writes. Declaring the same argument twice
            with different authority is a registration error.
        resource_kind: What the shorthand identifiers name. ``"file"`` is a
            workspace file, ``"artifact"`` an exported artifact, ``"note"`` a
            confirmed note. The broker enforces the same scope for all three;
            the kind exists so a denial names the right thing and so a policy
            layer can distinguish "may read a file" from "may download a
            delivered artifact". Full bindings carry their own ``kind``.
    """

    name: str
    description: str
    parameters: Mapping[str, Any] = field(default_factory=dict)
    capability: str | None = None
    requires: tuple[str, ...] = ()
    resource_parameter: str | None = None
    resource_access: Literal["read", "write"] = "read"
    resources: tuple[ResourceBinding, ...] = ()
    resource_kind: Literal["file", "artifact", "note"] = "file"

    def __post_init__(self) -> None:
        if _NAME_PATTERN.fullmatch(self.name) is None:
            raise ToolRegistryError(
                f"Invalid tool name {self.name!r}: expected at most 128 characters "
                "from [A-Za-z0-9_.-], starting with an alphanumeric."
            )
        if not self.description.strip():
            raise ToolRegistryError(f"Tool {self.name!r} requires a description.")
        if not isinstance(self.parameters, Mapping):
            raise ToolRegistryError(
                f"Tool {self.name!r} parameters must be a JSON Schema mapping."
            )
        # Work on a private, mutable copy, then store an immutable tree. The
        # caller's mapping is never retained, so later edits to it cannot alter
        # validation or the exported schema.
        schema = _thaw_json(self.parameters)
        if schema and schema.get("type", "object") != "object":
            raise ToolRegistryError(
                f"Tool {self.name!r} parameters must describe a JSON object."
            )
        self._check_schema_is_well_formed(schema)
        bindings = self._normalise_bindings()
        self._check_resource_declaration(schema, bindings)
        object.__setattr__(self, "resources", bindings)
        object.__setattr__(self, "parameters", _freeze_json(schema))

    def _check_schema_is_well_formed(self, schema: dict[str, Any]) -> None:
        """Reject a schema that a JSON Schema implementation cannot load.

        Only the metalanguage is checked here. An unresolvable ``$ref`` is not
        detected until validation, so the broker additionally contains every
        reference failure at dispatch time. If ``jsonschema`` is not installed,
        registration proceeds and dispatch fails closed with
        ``SCHEMA_UNAVAILABLE``.
        """

        if not schema:
            return
        try:
            import jsonschema
        except ImportError:
            return
        try:
            jsonschema.validators.validator_for(schema).check_schema(schema)
        except Exception as exc:  # any load failure is a schema defect
            raise ToolRegistryError(
                f"Tool {self.name!r} has an invalid parameter schema: {exc}"
            ) from exc

    def _normalise_bindings(self) -> tuple[ResourceBinding, ...]:
        """Combine the shorthand fields with the full binding list.

        Both shapes are accepted so an existing definition keeps working, but
        only one canonical list reaches the broker. Declaring the same argument
        twice with different authority is an error: the effective scope would
        otherwise depend on iteration order.
        """

        bindings = list(self.resources)
        if self.resource_parameter is not None:
            if not self.resource_parameter:
                raise ToolRegistryError(
                    f"Tool {self.name!r} resource_parameter cannot be empty."
                )
            if self.resource_access not in {"read", "write"}:
                raise ToolRegistryError(
                    f"Tool {self.name!r} resource_access must be 'read' or "
                    "'write'."
                )
            if self.resource_kind not in {"file", "artifact", "note"}:
                raise ToolRegistryError(
                    f"Tool {self.name!r} resource_kind must be 'file', "
                    "'artifact', or 'note'."
                )
            shorthand = ResourceBinding(
                parameter=self.resource_parameter,
                access=self.resource_access,
                kind=self.resource_kind,
            )
            for existing in bindings:
                if existing.parameter != shorthand.parameter:
                    continue
                if existing.access != shorthand.access:
                    raise ToolRegistryError(
                        f"Tool {self.name!r} declares {shorthand.parameter!r} "
                        "twice with different authority."
                    )
                break
            else:
                bindings.insert(0, shorthand)
        seen: set[str] = set()
        for binding in bindings:
            if binding.parameter in seen:
                raise ToolRegistryError(
                    f"Tool {self.name!r} binds {binding.parameter!r} twice."
                )
            seen.add(binding.parameter)
        return tuple(bindings)

    def _check_resource_declaration(
        self, schema: dict[str, Any], bindings: tuple[ResourceBinding, ...]
    ) -> None:
        """Reject a resource declaration the broker could not enforce.

        Enforcing a resource scope requires the identifier to be present in
        ``params``. The broker cannot invent it, so the schema must both
        describe the property and list it in ``required``. Catching this at
        registration time turns a silently unauthorised tool into a start-up
        failure.
        """

        properties = schema.get("properties", {})
        required = schema.get("required", ())
        for binding in bindings:
            if binding.parameter not in properties:
                raise ToolRegistryError(
                    f"Tool {self.name!r} declares resource parameter "
                    f"{binding.parameter!r} that is absent from its schema."
                )
            if binding.parameter not in required and not binding.optional:
                raise ToolRegistryError(
                    f"Tool {self.name!r} must mark {binding.parameter!r} as "
                    "required so the broker can enforce its resource scope."
                )

    def parameter_schema(self) -> dict[str, Any]:
        """Return a fresh, mutable copy of the stored parameter schema.

        The registry keeps an immutable tree, so every consumer that needs a
        plain ``dict`` (the broker's validator, a provider adapter) gets its
        own copy. Mutating the result cannot affect validation.
        """

        return _thaw_json(self.parameters)

    def as_tool_schema(self) -> dict[str, Any]:
        """Return the provider-facing function schema.

        The returned dict is a deep copy; mutating it does not affect the
        registry. This is the shape expected by OpenAI-style ``tools=[...]``
        payloads and by ``macp.contracts.decisions`` when validating tool
        arguments.
        """

        parameters = self.parameter_schema()
        return {
            "name": self.name,
            "description": self.description,
            "parameters": parameters or {"type": "object", "properties": {}},
        }

    def to_json_schema(self) -> dict[str, Any]:
        """Alias for :meth:`as_tool_schema`, kept for contract tests."""

        return self.as_tool_schema()


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    """A definition paired with its handler and optional availability probe.

    The handler is intentionally excluded from ``repr`` so that a traceback or
    a log line does not dump a closure.
    """

    definition: ToolDefinition
    handler: ToolHandler = field(repr=False)
    availability_probe: AvailabilityProbe | None = field(default=None, repr=False)

    @property
    def name(self) -> str:
        return self.definition.name

    def is_available(self) -> bool:
        """Return the probe result, treating any probe failure as unavailable.

        A probe that raises is a broken prerequisite, not a licence to run.
        Failing closed here prevents a half-installed runtime from executing
        model-generated code on the host.

        A probe that returns an awaitable is also treated as unavailable: this
        registry is synchronous, ``bool(coroutine)`` is always true without
        running the probe body, and silently accepting that would advertise a
        tool whose prerequisite was never checked.
        """

        if self.availability_probe is None:
            return True
        try:
            result = self.availability_probe()
        except Exception:  # noqa: BLE001 - probes are third-party and untrusted
            return False
        try:
            if inspect.isawaitable(result):
                _close_awaitable(result)
                return False
            return bool(result)
        except Exception:  # noqa: BLE001 - an unusable probe result is a denial
            return False


class ToolRegistry:
    """An in-memory, insertion-ordered catalogue of tools.

    The registry is deliberately not thread-safe and holds no locks: it is
    populated once during process start-up and then read concurrently. Mutation
    after start-up is a programming error, not a supported workflow.
    """

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(
        self,
        definition: ToolDefinition,
        handler: ToolHandler,
        *,
        availability_probe: AvailabilityProbe | None = None,
        replace: bool = False,
    ) -> RegisteredTool:
        """Register a definition and its handler as separate arguments.

        Args:
            definition: The declarative schema. Stored verbatim.
            handler: The callable the broker will invoke. Never executed here.
            availability_probe: Optional zero-argument predicate.
            replace: Allow overwriting an existing name. Intended for tests
                that deliberately re-register a tool; production wiring should
                leave it ``False`` so a shadowed tool cannot happen silently.

        Returns:
            The stored :class:`RegisteredTool`.

        Raises:
            ToolRegistryError: On a duplicate name when ``replace`` is false,
                or when ``handler`` is not callable.
        """

        if not callable(handler):
            raise ToolRegistryError(
                f"Handler for tool {definition.name!r} must be callable."
            )
        # The broker is a synchronous boundary. An async callable would be
        # invoked and its coroutine discarded, so the tool would report success
        # without ever running. Reject it at registration, where the mistake is
        # visible, instead of at dispatch.
        if inspect.iscoroutinefunction(handler):
            raise ToolRegistryError(
                f"Handler for tool {definition.name!r} is async; "
                "the broker is synchronous."
            )
        if availability_probe is not None and inspect.iscoroutinefunction(
            availability_probe
        ):
            raise ToolRegistryError(
                f"Availability probe for tool {definition.name!r} is async; "
                "the broker is synchronous."
            )
        if definition.name in self._tools and not replace:
            raise ToolRegistryError(
                f"Tool {definition.name!r} is already registered; "
                "pass replace=True only in tests."
            )
        registered = RegisteredTool(
            definition=definition,
            handler=handler,
            availability_probe=availability_probe,
        )
        self._tools[definition.name] = registered
        return registered

    def get_definition(self, name: str) -> ToolDefinition | None:
        """Return the definition for ``name``, or ``None`` if unregistered."""

        registered = self._tools.get(name)
        return registered.definition if registered is not None else None

    def get_handler(self, name: str) -> ToolHandler | None:
        """Return the handler for ``name``.

        This method is the only way to reach executable code, and it exists
        solely for :class:`macp.tools.broker.ToolBroker`. Callers must have
        already established authority; obtaining a handler is not permission
        to invoke it.
        """

        registered = self._tools.get(name)
        return registered.handler if registered is not None else None

    def is_registered(self, name: str) -> bool:
        """Whether a tool with this exact name exists in the catalogue."""

        return name in self._tools

    def is_available(self, name: str) -> bool:
        """Whether a registered tool's runtime prerequisite is satisfied.

        Unregistered tools are unavailable by definition.
        """

        registered = self._tools.get(name)
        return registered is not None and registered.is_available()

    def names(self) -> tuple[str, ...]:
        """All registered names, in registration order."""

        return tuple(self._tools)

    def available_names(self) -> tuple[str, ...]:
        """Registered names whose availability probe currently passes."""

        return tuple(
            name for name, tool in self._tools.items() if tool.is_available()
        )

    def get_definitions(self, *, only_available: bool = False) -> tuple[dict[str, Any], ...]:
        """Return provider-facing schemas for every (or every available) tool.

        Handlers cannot leak through this call: only the declarative half of
        each registration is projected.
        """

        return tuple(
            tool.definition.as_tool_schema()
            for tool in self._tools.values()
            if not only_available or tool.is_available()
        )

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._tools

    def __iter__(self):
        return iter(self._tools.values())
