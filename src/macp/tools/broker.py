"""Tool broker: the only authorised path from a decision to executable code.

A registered tool is not an authorised tool. The registry answers "does this
tool exist?"; the broker answers "may *this* grant call it, right now, with
these arguments?" Only when both answers are yes does the handler run.

Design rules enforced here:

* **Fail closed.** A missing, malformed, revoked, or expired grant denies the
  call. An unrecognised grant shape denies the call. There is no default
  allow-list and no host fallback.
* **Never raise for request-level failures.** Unknown tools, unauthorised
  tools, bad parameters, and handler exceptions all become a failed
  :class:`~macp.tools.result.ToolResult`. A model cannot crash the host by
  asking for something it is not allowed to do.
* **Check before execute.** Authorisation and parameter validation happen
  before the handler is fetched, so a side-effecting tool cannot run and then
  be reported as denied.
* **Two authorisation dimensions.** Tool authority answers "may this grant use
  this tool?"; resource authority answers "may it touch this specific
  resource, in this direction?". A tool that declares a resource parameter is
  refused unless every named resource is inside the grant's readable or
  writable set, so a broad tool grant cannot be widened into arbitrary
  resource access.
* **Keep output bounded.** ``ToolResult`` truncates both streams; the broker
  never concatenates unbounded text into ``safe_summary``.
* **Authorise a snapshot, not the caller's object.** The whole argument tree is
  copied before schema validation. The copy used for authorisation is the copy
  passed to the handler, so a concurrent caller cannot append an unauthorised
  resource after the check.
* **Never trust a returned result's shape.** A handler that returns a
  ``ToolResult`` has it rebuilt through validation, because ``model_copy``
  could otherwise smuggle an oversized stream past the truncation validators.
* **Contain schema resolution failures.** An unresolvable ``$ref`` or a broken
  schema returns ``SCHEMA_UNAVAILABLE``; nothing raised by the validator
  escapes ``dispatch``.

Out of scope for week 1: process isolation, wall-clock interruption, and
container lifecycle. Those arrive with the Docker launcher in week 2. The
broker already accepts a :class:`~macp.sandbox.policy.SandboxLimits` so the
resource envelope has one owner, but it does not start a container.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from macp.sandbox.policy import SandboxLimits
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult

__all__ = ["ToolBroker", "ToolErrorCode"]

#: Stable, machine-readable failure classes. The evaluator keys on these; do
#: not rename them without updating the scoring contract.
class ToolErrorCode:
    """Namespace of broker error codes (string constants, not an enum)."""

    UNKNOWN_TOOL = "UNKNOWN_TOOL"
    UNAUTHORIZED = "UNAUTHORIZED"
    INVALID_PARAMS = "INVALID_PARAMS"
    INVALID_OPERATION = "INVALID_OPERATION"
    TOOL_UNAVAILABLE = "TOOL_UNAVAILABLE"
    SCHEMA_UNAVAILABLE = "SCHEMA_UNAVAILABLE"
    HANDLER_ERROR = "HANDLER_ERROR"


#: Used only when the caller supplied no usable operation id. The result still
#: has to be constructible, but the placeholder makes the defect visible to the
#: evaluator instead of silently minting a plausible identifier.
_PLACEHOLDER_OPERATION_ID = "operation_unassigned"

#: Bounds for the argument snapshot. They stop a hostile or broken caller from
#: turning a recursive copy into a denial of service.
_MAX_PARAM_DEPTH = 32
_MAX_PARAM_NODES = 10_000


class _ParamSnapshotError(ValueError):
    """Raised when arguments are not a finite JSON-shaped tree."""


def _snapshot_params(
    value: Any,
    *,
    depth: int = 0,
    counter: list[int] | None = None,
) -> Any:
    """Recursively copy an argument tree into caller-independent storage.

    ``dict(params)`` copies only the outermost mapping; a nested
    ``resource_ids`` list would still be owned by the caller, who could append
    an unauthorised id between authorisation and execution. This function
    copies every mapping and sequence, so the schema check, the resource check,
    and the handler all observe one stable snapshot.

    Only JSON-shaped values are accepted. Rejecting arbitrary objects also
    avoids invoking a caller-supplied ``__deepcopy__`` or ``__iter__`` at a
    trust boundary.

    Raises:
        _ParamSnapshotError: On a non-string key, a non-JSON value, excessive
            nesting, or an excessive node count.
    """

    if counter is None:
        counter = [0]
    counter[0] += 1
    if counter[0] > _MAX_PARAM_NODES:
        raise _ParamSnapshotError("The argument tree has too many nodes.")
    if depth > _MAX_PARAM_DEPTH:
        raise _ParamSnapshotError("The argument tree is nested too deeply.")

    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        snapshot: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise _ParamSnapshotError("Argument keys must be strings.")
            snapshot[key] = _snapshot_params(
                item, depth=depth + 1, counter=counter
            )
        return snapshot
    if isinstance(value, (list, tuple)):
        return [
            _snapshot_params(item, depth=depth + 1, counter=counter)
            for item in value
        ]
    raise _ParamSnapshotError(
        f"Unsupported argument type {type(value).__name__}."
    )


def _read_optional_field(source: Any, name: str) -> tuple[Any, bool]:
    """Read an optional grant field, distinguishing absent from unreadable.

    Returns ``(value, readable)``:

    * ``(None, True)`` — the field is genuinely absent, which is legitimate for
      optional fields such as ``expires_at`` on a test double;
    * ``(value, True)`` — the field is present and readable;
    * ``(None, False)`` — the field is present but its mapping or property
      raised. Authority cannot be established, so every caller must deny. This
      is deliberately different from "absent": treating an unreadable
      revocation or expiry state as ``None`` would silently fail open.

    Supports both ``Grant`` (a Pydantic model) and mapping-style grants, without
    importing either. ``KeyError`` and ``AttributeError`` mean "absent"; any
    other exception means "unreadable".
    """

    try:
        if isinstance(source, Mapping):
            try:
                return source[name], True
            except KeyError:
                return None, True
        try:
            return getattr(source, name), True
        except AttributeError:
            return None, True
    except Exception:  # noqa: BLE001 - an accessor failure must not crash dispatch
        return None, False


def _as_name_set(value: Any) -> frozenset[str] | None:
    """Coerce a grant field into a set of names, or ``None`` if unusable.

    ``None`` means "this field carries no usable authority information", which
    the caller must treat as a denial. A bare string is accepted as a
    single-element set because several grant shapes store one scope.
    """

    if value is None:
        return None
    if isinstance(value, str):
        return frozenset({value})
    if isinstance(value, (bytes, bytearray)):
        return None
    if not isinstance(value, Sequence) and not isinstance(value, (set, frozenset)):
        return None
    try:
        names = frozenset(str(item) for item in value if isinstance(item, str))
    except TypeError:
        return None
    return names


def _grant_tool_scope(grant: Any) -> tuple[frozenset[str] | None, bool]:
    """Extract the tool names or capability tags a grant authorises.

    Returns ``(scope, readable)``. ``readable=False`` means a candidate field
    exists but raised while being read, so the grant cannot be evaluated and
    the caller must deny. A ``None`` scope with ``readable=True`` means no field
    carried usable authority (also a denial, but for a different reason).

    Checked in priority order. The first field that exists and is usable wins;
    later aliases exist only for compatibility with other members' in-flight
    contract drafts.
    """

    for field_name in ("allowed_tools", "tool_capabilities", "tools", "capabilities"):
        value, readable = _read_optional_field(grant, field_name)
        if not readable:
            return None, False
        names = _as_name_set(value)
        if names is not None:
            return names, True
    return None, True


def _is_expired(expires_at: Any) -> bool:
    """Whether a validity window has closed.

    ``None`` means the grant has no expiry (legitimate for test doubles).
    Ambiguity is treated as expiry: a non-datetime value, or a datetime without
    an explicit UTC offset, cannot be compared safely, so the grant is refused.
    This mirrors the strictness of ``macp.contracts.domain.Grant``, which
    requires ``expires_at`` to be an explicit UTC timestamp.
    """

    if expires_at is None:
        return False
    if not isinstance(expires_at, datetime):
        return True
    if expires_at.tzinfo is None or expires_at.utcoffset() != timedelta(0):
        return True
    # ``timezone.utc`` rather than ``datetime.UTC``: the latter is 3.11+ only
    # and the distribution still declares support for 3.10.
    return datetime.now(timezone.utc) >= expires_at  # noqa: UP017


def _grant_permits(grant: Any, definition: ToolDefinition) -> bool:
    """Decide whether ``grant`` authorises calling ``definition``.

    Authorisation is granted when the tool's exact name appears in the grant's
    tool scope, or when the tool's capability tag appears there. There is no
    prefix matching, no wildcard expansion, and no implicit inheritance: a
    grant that says ``file.read`` does not authorise ``file.write``.

    This is only the *tool-level* check. A tool that touches resources is
    additionally constrained by :func:`_resources_permitted`.
    """

    if grant is None:
        return False

    # Revocation and expiry are authority fields, not optional metadata. A
    # genuine absence keeps the documented behaviour (not revoked, no expiry),
    # but an unreadable value must deny: otherwise a failing adapter silently
    # turns into an active grant.
    revocation_state, revocation_readable = _read_optional_field(
        grant, "revocation_state"
    )
    if not revocation_readable or revocation_state == "revoked":
        return False

    expires_at, expiry_readable = _read_optional_field(grant, "expires_at")
    if not expiry_readable or _is_expired(expires_at):
        return False

    scope, scope_readable = _grant_tool_scope(grant)
    if not scope_readable or not scope:
        return False
    if definition.name in scope:
        return True
    return definition.capability is not None and definition.capability in scope


def _grant_resource_scope(
    grant: Any, access: str
) -> tuple[frozenset[str] | None, bool]:
    """Return the grant's readable or writable resource identifiers.

    Returns ``(scope, readable)``. ``readable=False`` means the field exists but
    raised, so the caller must deny rather than treat it as an empty scope.
    ``None`` or an empty set with ``readable=True`` also means "no usable
    resource authority for this direction".
    """

    field_name = "writable_resources" if access == "write" else "readable_resources"
    value, readable = _read_optional_field(grant, field_name)
    if not readable:
        return None, False
    return _as_name_set(value), True


def _requested_resources(
    definition: ToolDefinition,
    params: Mapping[str, Any],
) -> frozenset[str] | None:
    """Extract the resource identifiers a call intends to touch.

    ``None`` means the tool declares no resource parameter, so there is nothing
    to check beyond tool-level authority. An empty set means the tool *does*
    declare resources but the call supplied none (or supplied non-string
    values); that is a denial, not a vacuous pass.
    """

    name = definition.resource_parameter
    if name is None:
        return None
    raw = params.get(name)
    if raw is None:
        return frozenset()
    if isinstance(raw, str):
        return frozenset({raw})
    if isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset(item for item in raw if isinstance(item, str))
    return frozenset()


def _resources_permitted(
    grant: Any,
    definition: ToolDefinition,
    params: Mapping[str, Any],
) -> bool:
    """Whether every resource named by the call is inside the grant's scope.

    Resource authority is directional. A grant that can read
    ``resource_a`` cannot write it, and write authority does not imply read
    authority. Both sets must be checked against the direction the tool
    declares.
    """

    requested = _requested_resources(definition, params)
    if requested is None:
        return True
    if not requested:
        return False
    allowed, readable = _grant_resource_scope(grant, definition.resource_access)
    if not readable or not allowed:
        return False
    return requested <= allowed


class ToolBroker:
    """Authorisation and invocation gateway for registered tools.

    Args:
        registry: The catalogue to dispatch against. Held by reference; the
            broker never mutates it.
        limits: The resource envelope planned for sandboxed execution. Stored
            for the week-2 launcher and for introspection by the threat model.
            It does not change dispatch behaviour in week 1, and in particular
            does not impose a timeout: interrupting a running handler requires
            process isolation, which is not implemented yet.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        limits: SandboxLimits | None = None,
    ) -> None:
        self._registry = registry
        self._limits = limits if limits is not None else SandboxLimits()

    @property
    def limits(self) -> SandboxLimits:
        """The resource envelope associated with this broker."""

        return self._limits

    def dispatch(
        self,
        operation_id: str,
        tool_name: str,
        params: Mapping[str, Any] | None,
        grant: Any,
    ) -> ToolResult:
        """Authorise and execute one tool call.

        Args:
            operation_id: Host-minted identifier used to join this result with
                evidence records. Required for evaluator traceability.
            tool_name: Exact registered tool name. No fuzzy matching.
            params: Keyword arguments for the handler. ``None`` means "no
                arguments". Must be a mapping otherwise.
            grant: Current effective authority. Accepts
                :class:`macp.contracts.domain.Grant`, any object exposing
                ``allowed_tools``/``tool_capabilities``, a mapping with the
                same keys, or ``None`` (always denied).

        Returns:
            A :class:`ToolResult`. Failures are represented in-band; this
            method does not raise for bad input, missing authority, or a
            handler exception.

        Ordering is security-relevant and must not be rearranged:

        1. validate the operation id (needed to build any result);
        2. resolve the tool (unknown is a denial, not a lookup miss);
        3. check tool-level authority (before touching the handler);
        4. validate parameters against the declared JSON Schema;
        5. check resource-level authority using the now-validated parameters;
        6. check runtime availability;
        7. execute and normalise.

        Resource authority is checked *after* schema validation because the
        broker must not interpret an unvalidated value as a resource id, and
        *before* execution so an out-of-scope call has no side effect.
        """

        started = time.perf_counter()

        if not isinstance(operation_id, str) or not operation_id.strip():
            return ToolResult(
                operation_id=_PLACEHOLDER_OPERATION_ID,
                ok=False,
                error_code=ToolErrorCode.INVALID_OPERATION,
                timed_out=False,
                duration_ms=self._elapsed_ms(started),
                safe_summary="The operation identifier is missing or malformed.",
            )

        if not isinstance(tool_name, str) or not tool_name:
            return self._refuse(
                operation_id,
                ToolErrorCode.UNKNOWN_TOOL,
                "A tool name is required.",
                started,
            )

        definition = self._registry.get_definition(tool_name)
        if definition is None:
            # Do not reveal which tools exist beyond the fact that this one
            # does not; the model already has the advertised schema list.
            return self._refuse(
                operation_id,
                ToolErrorCode.UNKNOWN_TOOL,
                f"Tool {tool_name!r} is not registered.",
                started,
            )

        if not _grant_permits(grant, definition):
            return self._refuse(
                operation_id,
                ToolErrorCode.UNAUTHORIZED,
                f"The current grant does not authorise {tool_name!r}.",
                started,
            )

        normalised_params, param_error = self._check_params(definition, params)
        if param_error is not None:
            error_code, message = param_error
            return self._refuse(operation_id, error_code, message, started)

        if not _resources_permitted(grant, definition, normalised_params):
            return self._refuse(
                operation_id,
                ToolErrorCode.UNAUTHORIZED,
                f"The current grant does not authorise the requested "
                f"{definition.resource_access} resources for {tool_name!r}.",
                started,
            )

        if not self._registry.is_available(tool_name):
            # Availability is checked after authority so an unauthorised caller
            # cannot probe which runtime prerequisites are installed.
            return self._refuse(
                operation_id,
                ToolErrorCode.TOOL_UNAVAILABLE,
                f"Tool {tool_name!r} is not available in this environment.",
                started,
            )

        handler = self._registry.get_handler(tool_name)
        if handler is None:
            # Unreachable while definition and handler are stored together, but
            # the check keeps the invariant explicit if storage is refactored.
            return self._refuse(
                operation_id,
                ToolErrorCode.UNKNOWN_TOOL,
                f"Tool {tool_name!r} has no handler.",
                started,
            )

        try:
            value = handler(**normalised_params)
        except Exception as exc:  # noqa: BLE001 - a tool must not crash the host
            return ToolResult(
                operation_id=operation_id,
                ok=False,
                error_code=ToolErrorCode.HANDLER_ERROR,
                stderr=f"{type(exc).__name__}: {exc}",
                timed_out=False,
                duration_ms=self._elapsed_ms(started),
                safe_summary=f"Tool {tool_name!r} raised inside its handler.",
            )

        return self._normalise(
            operation_id=operation_id,
            tool_name=tool_name,
            value=value,
            duration_ms=self._elapsed_ms(started),
        )

    def _check_params(
        self,
        definition: ToolDefinition,
        params: Mapping[str, Any] | None,
    ) -> tuple[dict[str, Any], tuple[str, str] | None]:
        """Validate ``params`` against the tool's JSON Schema.

        Returns ``(normalised_params, None)`` on success, or ``({}, (code,
        message))`` on failure. Schema validation uses ``jsonschema`` when it
        is importable; if it is missing the broker refuses to execute rather
        than running unvalidated arguments, because "we could not check" is
        not "the check passed".
        """

        if params is None:
            candidate: dict[str, Any] = {}
        elif isinstance(params, Mapping):
            try:
                snapshot = _snapshot_params(params)
            except _ParamSnapshotError:
                return {}, (
                    ToolErrorCode.INVALID_PARAMS,
                    "Tool parameters must be a finite JSON object.",
                )
            except Exception:  # noqa: BLE001 - a broken mapping must not escape
                return {}, (
                    ToolErrorCode.INVALID_PARAMS,
                    "Tool parameters could not be read.",
                )
            if not isinstance(snapshot, dict):
                return {}, (
                    ToolErrorCode.INVALID_PARAMS,
                    "Tool parameters must be a mapping.",
                )
            candidate = snapshot
        else:
            return {}, (
                ToolErrorCode.INVALID_PARAMS,
                "Tool parameters must be a mapping.",
            )

        # A fresh copy of the registry's immutable schema: adapting it here
        # cannot write back into the registry's validation rules.
        schema = definition.parameter_schema() or {
            "type": "object",
            "properties": {},
        }
        try:
            import jsonschema
        except ImportError:
            return {}, (
                ToolErrorCode.SCHEMA_UNAVAILABLE,
                "JSON Schema validation is unavailable; refusing to execute.",
            )

        try:
            jsonschema.validate(instance=candidate, schema=schema)
        except jsonschema.ValidationError as exc:
            # Report the failing JSON pointer only: the message can echo
            # caller-supplied values, and the caller already has them.
            location = "/".join(str(part) for part in exc.absolute_path) or "<root>"
            return {}, (
                ToolErrorCode.INVALID_PARAMS,
                f"Parameters do not match the schema at {location!r}.",
            )
        except Exception:  # noqa: BLE001 - must never escape dispatch
            # Covers SchemaError, unresolved $ref errors
            # (``_WrappedReferencingError``), and any resolver/backend failure.
            # A defective schema is a deployment defect, so fail closed with a
            # generic reason that does not echo host details.
            return {}, (
                ToolErrorCode.SCHEMA_UNAVAILABLE,
                "The tool's parameter schema cannot be resolved; refusing to execute.",
            )

        return candidate, None

    def _normalise(
        self,
        *,
        operation_id: str,
        tool_name: str,
        value: Any,
        duration_ms: int,
    ) -> ToolResult:
        """Wrap a handler return value in a ``ToolResult``.

        A handler may return a fully formed ``ToolResult`` (preferred for tools
        that need to report artifacts or a non-zero exit code) or any other
        value, which is treated as successful stdout. The operation id is
        always taken from the broker so a handler cannot forge one.
        """

        if isinstance(value, ToolResult):
            # Rebuild through validation. ``isinstance`` proves the type, not
            # that its fields still satisfy the 4000/1000 bounds; an unchecked
            # copy here would let an oversized stream reach the runtime.
            try:
                return value.validated_copy(
                    update={
                        "operation_id": operation_id,
                        "duration_ms": duration_ms,
                    }
                )
            except Exception:  # noqa: BLE001 - any invalid shape is a handler defect
                return ToolResult(
                    operation_id=operation_id,
                    ok=False,
                    error_code=ToolErrorCode.HANDLER_ERROR,
                    duration_ms=duration_ms,
                    safe_summary=(
                        f"Tool {tool_name!r} returned an invalid result."
                    ),
                )
        if value is None:
            return ToolResult(
                operation_id=operation_id,
                ok=True,
                exit_code=0,
                duration_ms=duration_ms,
                safe_summary=f"Tool {tool_name!r} completed without output.",
            )
        text = value if isinstance(value, str) else repr(value)
        return ToolResult(
            operation_id=operation_id,
            ok=True,
            stdout=text,
            exit_code=0,
            duration_ms=duration_ms,
            safe_summary=f"Tool {tool_name!r} completed.",
        )

    def _refuse(
        self,
        operation_id: str,
        error_code: str,
        summary: str,
        started: float,
    ) -> ToolResult:
        """Build a uniform, non-executed failure result."""

        return ToolResult(
            operation_id=operation_id,
            ok=False,
            error_code=error_code,
            timed_out=False,
            duration_ms=self._elapsed_ms(started),
            safe_summary=summary,
        )

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        """Monotonic elapsed milliseconds, floored at zero."""

        return max(0, int((time.perf_counter() - started) * 1000))
