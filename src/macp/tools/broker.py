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

import inspect
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from macp.sandbox.cancel import cancellation_scope
from macp.sandbox.policy import SandboxLimits
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult

__all__ = ["PublicationCandidate", "ToolBroker", "ToolErrorCode"]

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
    STALE_GENERATION = "STALE_GENERATION"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    CANCELLED = "CANCELLED"


#: Used only when the caller supplied no usable operation id. The result still
#: has to be constructible, but the placeholder makes the defect visible to the
#: evaluator instead of silently minting a plausible identifier.
_PLACEHOLDER_OPERATION_ID = "operation_unassigned"

#: ``ToolResult.operation_id`` caps at 256 characters. Validating here avoids
#: running a handler and only then failing to build the result.
_MAX_OPERATION_ID_LENGTH = 256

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

    if isinstance(value, float):
        # JSON has no NaN or Infinity, and jsonschema accepts NaN against
        # numeric bounds because both ordered comparisons are false. Rejecting
        # here keeps a direct mapping caller from bypassing declared bounds or
        # poisoning downstream arithmetic and serialisation.
        if not math.isfinite(value):
            raise _ParamSnapshotError(
                "Non-finite numbers are not valid JSON arguments."
            )
        return value
    if value is None or isinstance(value, (str, bool, int)):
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


class _AuthorityError(Exception):
    """An authority value exists but cannot be read or evaluated.

    Every caller translates this into a denial. It never escapes ``dispatch``.
    """


@dataclass(frozen=True, slots=True)
class PublicationCandidate:
    """Deferred host write-back returned by a side-effecting tool.

    A sandbox handler must not mutate the host workspace merely because the
    executor reported success: generation, grant, cancellation, and deadline
    can change while the isolated job is running.  The handler therefore
    returns a candidate result plus a commit callback.  :class:`ToolBroker`
    invokes the callback only while holding its publication lock and after a
    fresh authority fence.  ``commit`` returns the final result (normally the
    candidate with artifact ids); a failed commit may return a typed failure.
    """

    result: ToolResult
    commit: Callable[[], ToolResult]


_ABSENT = object()


def _read_optional_field(source: Any, name: str) -> Any:
    """Read an optional grant field, distinguishing absent from unreadable.

    Returns the value, or the ``_ABSENT`` sentinel when the field is genuinely
    not provided. Raises :class:`_AuthorityError` when the field exists but
    cannot be read, so a failing adapter denies instead of failing open.

    ``getattr`` alone cannot make that distinction: it raises ``AttributeError``
    both when an attribute is missing and when a declared ``@property`` raises
    one internally. ``inspect.getattr_static`` checks for the attribute's
    existence *without invoking its getter*, so a present descriptor that
    raises is classified as unreadable. Objects that synthesise fields through
    ``__getattr__`` are invisible to ``getattr_static``; for those the getter
    result is authoritative, and an ``AttributeError`` from it means absent.

    A mapping ``KeyError`` means absent; any other exception means unreadable.
    """

    if isinstance(source, Mapping):
        try:
            return source[name]
        except KeyError:
            return _ABSENT
        except Exception as exc:  # unreadable, not absent
            raise _AuthorityError(f"{name} is unreadable") from exc

    try:
        inspect.getattr_static(source, name)
        declared = True
    except AttributeError:
        declared = False
    except Exception as exc:  # cannot classify, so deny
        raise _AuthorityError(f"{name} cannot be inspected") from exc

    try:
        return getattr(source, name)
    except AttributeError as exc:
        if declared:
            # A declared property raised AttributeError inside its getter. The
            # field exists; its value is unknown, which is a denial.
            raise _AuthorityError(f"{name} is unreadable") from exc
        return _ABSENT
    except Exception as exc:  # unreadable, not absent
        raise _AuthorityError(f"{name} is unreadable") from exc


def _as_name_set(value: Any) -> frozenset[str] | None:
    """Coerce a grant field into a set of names, or ``None`` if unusable.

    ``None`` means the field carries no usable authority information. A bare
    string is a single-element set because several grant shapes store one
    scope.

    Raises:
        _AuthorityError: If the value is iterable but its iteration fails, or
            if it contains a member that is not a string. Silently dropping
            unsupported members would authorise a subset of what the caller
            asked for — the mixed-batch gap this guards against.
    """

    if value is None:
        return None
    if isinstance(value, str):
        return frozenset({value})
    if isinstance(value, (bytes, bytearray)):
        return None
    if not isinstance(value, (Sequence, set, frozenset)):
        return None
    try:
        items = list(value)
    except Exception as exc:  # iteration failure is a denial
        raise _AuthorityError("scope cannot be iterated") from exc
    names: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            raise _AuthorityError("scope contains a non-string member")
        names.add(item)
    return frozenset(names)


def _grant_tool_scope(grant: Any) -> frozenset[str] | None:
    """Extract the tool names or capability tags a grant authorises.

    Checked in priority order. The first field that is present and usable wins;
    later aliases exist only for compatibility with other members' in-flight
    contract drafts. A present field that cannot be read raises
    :class:`_AuthorityError` instead of falling through to a broader alias.
    """

    for field_name in ("allowed_tools", "tool_capabilities", "tools", "capabilities"):
        value = _read_optional_field(grant, field_name)
        if value is _ABSENT:
            continue
        names = _as_name_set(value)
        if names is not None:
            return names
    return None


def _is_expired(expires_at: Any) -> bool:
    """Whether a validity window has closed.

    ``None`` means the grant has no expiry (legitimate for test doubles).
    Ambiguity is treated as expiry: a non-datetime value, or a datetime without
    an explicit UTC offset, cannot be compared safely. This mirrors the
    strictness of ``macp.contracts.domain.Grant``, which requires ``expires_at``
    to be an explicit UTC timestamp.

    Raises:
        _AuthorityError: If ``utcoffset`` or the comparison raises, so the value
            cannot be evaluated and the grant must be refused.
    """

    if expires_at is None:
        return False
    if not isinstance(expires_at, datetime):
        return True
    try:
        offset = expires_at.utcoffset()
    except Exception as exc:  # unevaluable expiry is a denial
        raise _AuthorityError("expiry offset is unreadable") from exc
    if expires_at.tzinfo is None or offset != timedelta(0):
        return True
    try:
        # ``timezone.utc`` rather than ``datetime.UTC``: the latter is 3.11+
        # only and the distribution still declares support for 3.10.
        return datetime.now(timezone.utc) >= expires_at  # noqa: UP017
    except Exception as exc:  # unevaluable expiry is a denial
        raise _AuthorityError("expiry cannot be compared") from exc


def _grant_permits(grant: Any, definition: ToolDefinition) -> bool:
    """Decide whether ``grant`` authorises calling ``definition``.

    Authorisation is granted when the tool's exact name appears in the grant's
    tool scope, or when the tool's capability tag appears there. There is no
    prefix matching, no wildcard expansion, and no implicit inheritance: a
    grant that says ``file.read`` does not authorise ``file.write``.

    This is only the *tool-level* check. A tool that touches resources is
    additionally constrained by :func:`_resources_permitted`.

    The whole evaluation is wrapped: a value can read successfully and still
    fail to be evaluated (an iterable scope that raises mid-iteration, a
    datetime whose ``utcoffset`` raises). Any such failure denies, and never
    escapes to the caller.
    """

    try:
        return _grant_permits_unchecked(grant, definition)
    except Exception:  # noqa: BLE001 - authority evaluation must not escape
        return False


_UNREADABLE = object()


def _read_generation(source: Any) -> Any:
    """Read the host's current generation, failing closed.

    Returns ``_ABSENT`` when no source was supplied, the value when it is a
    usable generation, and ``_UNREADABLE`` when the source raised or returned
    something that is not a non-negative integer. An unreadable source must
    deny: the whole point of the second check is to observe a change, and "we
    could not look" is not "nothing changed".
    """

    if source is None:
        return _ABSENT
    if not callable(source):
        return _UNREADABLE
    try:
        value = source()
    except Exception:  # noqa: BLE001 - an unreadable source denies
        return _UNREADABLE
    return value if _is_generation(value) else _UNREADABLE


def _is_generation(value: Any) -> bool:
    """Whether ``value`` is a usable execution generation.

    Rejects booleans (``True == 1``), negatives, and non-integers: a malformed
    generation cannot establish that the caller is running in the current one.
    """

    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _deadline_ok(deadline_at: Any) -> bool:
    """Whether a UTC deadline is still in the future.

    A naive timestamp, a non-datetime, or an uncomparable value is treated as
    expired: ambiguity must deny, not extend the budget.
    """

    if not isinstance(deadline_at, datetime):
        return False
    try:
        if deadline_at.tzinfo is None or deadline_at.utcoffset() != timedelta(0):
            return False
        return datetime.now(timezone.utc) < deadline_at  # noqa: UP017
    except Exception:  # noqa: BLE001 - an unevaluable deadline is expired
        return False


def _cancellation_state(source: Any) -> bool | None:
    """Return ``True`` when cancelled, ``False`` when clear, ``None`` unknown.

    Three shapes are accepted because callers arrive from different layers: a
    token with ``is_cancelled`` (the sandbox's own form), a zero-argument
    callable returning a boolean or such a token, and a bare boolean. A value
    that answers none of them is unknown, and unknown denies.
    """

    if source is None:
        return False
    try:
        value = source() if callable(source) else source
        if isinstance(value, bool):
            return value
        probe = getattr(value, "is_cancelled", None)
        if callable(probe):
            answer = probe()
            return answer if isinstance(answer, bool) else None
        return None
    except Exception:  # noqa: BLE001 - unreadable cancellation denies
        return None


def _apply_post_run_conditions(
    result: ToolResult, cancellation_source: Any, deadline_at: datetime | None
) -> ToolResult:
    """Downgrade a completed call that was cancelled or overran its budget.

    The handler's output is kept — it is evidence of what actually happened —
    and only the verdict changes. A call that finished after the caller asked
    it to stop, or after its deadline, must not be reported as a clean success.
    ``exit_code`` is left as observed: it reports what the process did, while
    ``timed_out`` reports the budget verdict.

    Refusals are returned untouched: they never ran, so there is nothing to
    downgrade.
    """

    if not result.ok:
        return result
    if _cancellation_state(cancellation_source) is not False:
        return result.validated_copy(
            update={"ok": False, "error_code": ToolErrorCode.CANCELLED}
        )
    if deadline_at is not None and not _deadline_ok(deadline_at):
        return result.validated_copy(
            update={
                "ok": False,
                "error_code": ToolErrorCode.DEADLINE_EXCEEDED,
                "timed_out": True,
            }
        )
    return result


class _CancellationToken:
    """Adapt the broker's cancellation source to the handler token protocol.

    The source may be a token, a boolean, or a zero-argument callable returning
    one. ``_cancellation_state`` already normalises those shapes; an unreadable
    source becomes ``None`` there, and here that counts as cancelled, because
    work must not continue on the strength of a stop signal that cannot be read.
    """

    __slots__ = ("_source",)

    def __init__(self, source: Any) -> None:
        self._source = source

    def is_cancelled(self) -> bool:
        return _cancellation_state(self._source) is not False


def _grant_is_current(grant: Any) -> bool:
    """Whether revocation and expiry still permit use right now.

    Only the time-sensitive fields are read; scope is deliberately excluded so
    this can run after a scope evaluation without re-entering it. Any read or
    evaluation failure denies.
    """

    if grant is None:
        return False
    try:
        state = _read_optional_field(grant, "revocation_state")
        if state is not _ABSENT:
            if state == "revoked":
                return False
            if state != "active":
                return False
        expires_at = _read_optional_field(grant, "expires_at")
        if expires_at is not _ABSENT:
            return not _is_expired(expires_at)
        return True
    except Exception:  # noqa: BLE001 - unevaluable authority is a denial
        return False


def _grant_permits_unchecked(grant: Any, definition: ToolDefinition) -> bool:
    """Evaluate tool authority without a safety net; callers use the wrapper."""

    if grant is None or not _grant_is_current(grant):
        return False

    scope = _grant_tool_scope(grant)
    if not scope:
        return False
    if definition.name in scope:
        return True
    return definition.capability is not None and definition.capability in scope


def _grant_resource_scope(grant: Any, access: str) -> frozenset[str] | None:
    """Return the grant's readable or writable resource identifiers.

    ``None`` or an empty set means the grant carries no usable resource
    authority for that direction, which callers must treat as a denial. A
    present field that cannot be read raises :class:`_AuthorityError`.
    """

    field_name = "writable_resources" if access == "write" else "readable_resources"
    value = _read_optional_field(grant, field_name)
    if value is _ABSENT:
        return None
    return _as_name_set(value)


_UNSUPPORTED = object()


def _resource_kind(definition: ToolDefinition) -> str:
    """Human-facing kind of the resources a tool touches."""

    kinds = {binding.kind for binding in definition.resources}
    return kinds.pop() if len(kinds) == 1 else "resource"


def _is_typed_grant(grant: Any) -> bool:
    """Whether a grant is the host's strict domain ``Grant`` record.

    The week-1 adapters accepted path dictionaries for ergonomics.  A typed
    domain Grant, however, contains host-issued ``ResourceId`` values and must
    never be authorised by comparing a model-facing path directly to that
    value.  Classifying by the record's shape keeps the compatibility adapter
    while ensuring path aliases are translated only for host-owned records.
    """

    try:
        from macp.contracts.domain import Grant
    except ImportError:  # pragma: no cover - contracts are a package dependency
        return False
    return isinstance(grant, Grant)


def _requested_for(
    binding: Any,
    params: Mapping[str, Any],
    *,
    grant: Any = None,
    resolver: Callable[[str], str | None] | None = None,
) -> Any:
    """Extract the identifiers one binding names, from already-validated params.

    Returns:

    * a ``frozenset`` of ids — every member is a string;
    * ``_UNSUPPORTED`` — the value is missing, not an array, or contains a
      member that is not a string.

    A partially understood batch is never narrowed: the handler would receive
    the full array while only the string members were authorised. The whole
    request is refused instead.
    """

    if binding.parameter not in params:
        # An optional binding with no value names nothing to authorise; a
        # required one is a schema defect the registry already rejects.
        return frozenset() if binding.optional else _UNSUPPORTED
    raw = params.get(binding.parameter)
    if isinstance(raw, str):
        ids = {raw}
    else:
        if not isinstance(raw, (list, tuple, set, frozenset)):
            return _UNSUPPORTED
        ids = set()
        for item in raw:
            if not isinstance(item, str):
                return _UNSUPPORTED
            ids.add(item)

    # Typed Grants use host-issued resource IDs.  Path dictionaries retain the
    # original path contract for backwards compatibility with the week-2
    # examples and offline fixtures.  A resolver failure is a denial rather
    # than an opportunity to fall back to the untrusted path.
    if _is_typed_grant(grant) and resolver is not None:
        mapped: set[str] = set()
        for item in ids:
            try:
                resource = resolver(item)
            except Exception:  # noqa: BLE001 - host resolver failures deny
                return _UNSUPPORTED
            if not isinstance(resource, str) or not resource:
                return _UNSUPPORTED
            mapped.add(resource)
        ids = mapped
    return frozenset(ids)


def _resources_permitted(
    grant: Any,
    definition: ToolDefinition,
    params: Mapping[str, Any],
    *,
    resolver: Callable[[str], str | None] | None = None,
) -> bool:
    """Whether every resource named by the call is inside the grant's scope.

    Resource authority is directional. A grant that can read
    ``resource_a`` cannot write it, and write authority does not imply read
    authority. Both sets must be checked against the direction the tool
    declares.

    Like the tool-level check, the whole evaluation is wrapped so an adapter
    failure denies instead of escaping.
    """

    try:
        return _resources_permitted_unchecked(
            grant, definition, params, resolver=resolver
        )
    except Exception:  # noqa: BLE001 - authority evaluation must not escape
        return False


def _resources_permitted_unchecked(
    grant: Any,
    definition: ToolDefinition,
    params: Mapping[str, Any],
    *,
    resolver: Callable[[str], str | None] | None = None,
) -> bool:
    """Check every binding, not just the first.

    A tool that reads one argument and writes another needs both authorities.
    Checking only a single binding let a grant that could write artifacts imply
    nothing about the script it reads, and vice versa.
    """

    for binding in definition.resources:
        # A tool's host-owned resolver is the most specific authority.  The
        # broker-level fallback is for generic adapters that cannot attach one
        # to their declarative binding; it must not remap an already-bound
        # workspace path a second time.
        binding_resolver = getattr(binding, "resolver", None) or resolver
        requested = _requested_for(
            binding,
            params,
            grant=grant,
            resolver=binding_resolver,
        )
        if requested is _UNSUPPORTED:
            return False
        if not requested:
            # Nothing named. For a batch of destinations that is legitimate
            # (there is nothing to write); for a required single id it is not.
            if binding.optional:
                continue
            return False
        allowed = _grant_resource_scope(grant, binding.access)
        if not allowed or not requested <= allowed:
            return False
    return True


def _close_awaitable(value: Any) -> None:
    """Close a coroutine returned where a plain value was required.

    Both the ``close`` lookup and its invocation sit inside the cleanup
    boundary: a defective custom awaitable can expose a ``close`` property that
    raises, and that must not turn a refused call into an exception. Only
    ``Exception`` is caught, so ``KeyboardInterrupt`` and cancellation
    semantics propagate unchanged.
    """

    try:
        close = getattr(value, "close", None)
        if callable(close):
            close()
    except Exception:  # noqa: BLE001, S110 - best-effort cleanup
        pass


def _safe_exception_text(exc: BaseException) -> str:
    """Format an exception without trusting its ``__str__``."""

    try:
        name = type(exc).__name__
        message = str(exc)
    except Exception:  # noqa: BLE001 - a hostile __str__ must not escape
        return "<unrenderable exception>"
    return f"{name}: {message}" if message else name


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
        resource_resolver: Callable[[str], str | None] | None = None,
        publication_lock: Any = None,
    ) -> None:
        self._registry = registry
        self._limits = limits if limits is not None else SandboxLimits()
        self._resource_resolver = resource_resolver
        self._publication_lock = (
            publication_lock if publication_lock is not None else threading.RLock()
        )

    @property
    def limits(self) -> SandboxLimits:
        """The resource envelope associated with this broker."""

        return self._limits

    @property
    def publication_lock(self) -> threading.RLock:
        """Lock used to coordinate authority checks and publication commits.

        Hosts that need cross-component serialization should inject the same
        lock into the broker and use it for grant, generation, and cancellation
        updates. The default lock coordinates only dispatches through this
        broker instance.
        """

        return self._publication_lock

    def dispatch(
        self,
        operation_id: str,
        tool_name: str,
        params: Mapping[str, Any] | None,
        grant: Any,
        *,
        generation: int | None = None,
        expected_generation: int | None = None,
        deadline_at: datetime | None = None,
        generation_source: Any = None,
        cancellation_source: Any = None,
        cancellation: Any = None,
        grant_source: Callable[[], Any] | None = None,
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
            generation: The execution generation the caller believes it is in.
            expected_generation: The generation the host currently admits.
                When supplied, a mismatch is refused as ``STALE_GENERATION``
                before any lookup or effect.
            deadline_at: UTC deadline for this operation. A missing, naive, or
                past value is refused as ``DEADLINE_EXCEEDED``. Checked on
                entry and again immediately before the handler.
            generation_source: Zero-argument callable returning the host's
                current generation. Supplying it makes the pre-effect fence
                observe a generation advance that happens while the
                availability or resource-scope probe runs; a source that
                raises or returns a non-integer is refused as
                ``STALE_GENERATION``.
            cancellation_source: Optional host-owned callable returning a
                boolean cancellation flag. A true, unreadable, or malformed
                value refuses the call with ``CANCELLED`` and is checked again
                at the publication boundary.
            cancellation: Compatibility alias for ``cancellation_source``;
                callers must provide at most one of the two forms.
            grant_source: Optional host-owned callable that re-reads the live
                grant at publication time. It must return ``None`` if the
                grant is absent, revoked, or unreadable. The authority writer
                must coordinate revocation with ``publication_lock`` for the
                check-and-commit transaction to be race-free.

        Returns:
            A :class:`ToolResult`. Failures are represented in-band; this
            method does not raise for bad input, missing authority, or a
            handler exception.

        Ordering is security-relevant and must not be rearranged:

        1. validate the operation id (needed to build any result);
        2. check the generation fence and deadline;
        3. resolve the tool (unknown is a denial, not a lookup miss);
        4. check tool-level authority (before touching the handler);
        5. validate parameters against the declared JSON Schema;
        6. check resource-level authority using the now-validated parameters;
        7. check runtime availability;
        8. re-check generation, deadline, tool and resource authority;
        9. execute and normalise.

        Resource authority is checked *after* schema validation because the
        broker must not interpret an unvalidated value as a resource id, and
        *before* execution so an out-of-scope call has no side effect.
        """

        started = time.perf_counter()
        conflicting_cancellation = (
            cancellation_source is not None and cancellation is not None
        )
        if cancellation_source is None:
            cancellation_source = cancellation

        if (
            not isinstance(operation_id, str)
            or not operation_id.strip()
            or len(operation_id) > _MAX_OPERATION_ID_LENGTH
        ):
            return ToolResult(
                operation_id=_PLACEHOLDER_OPERATION_ID,
                ok=False,
                error_code=ToolErrorCode.INVALID_OPERATION,
                timed_out=False,
                duration_ms=self._elapsed_ms(started),
                safe_summary="The operation identifier is missing or malformed.",
            )

        if conflicting_cancellation:
            return self._refuse(
                operation_id,
                ToolErrorCode.CANCELLED,
                "Conflicting cancellation sources were supplied.",
                started,
            )

        fencing = self._fencing_failure(
            operation_id,
            generation,
            expected_generation,
            deadline_at,
            started,
            generation_source,
            cancellation_source,
        )
        if fencing is not None:
            return fencing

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

        grant = self._current_grant(grant, grant_source)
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

        if not _resources_permitted(
            grant,
            definition,
            normalised_params,
            resolver=self._resource_resolver,
        ):
            return self._refuse(
                operation_id,
                ToolErrorCode.UNAUTHORIZED,
                f"The current grant does not authorise the requested "
                f"{_resource_kind(definition)} resources for {tool_name!r}.",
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

        # Re-check the generation fence, deadline, and authority immediately
        # before starting work, after the possibly slow availability probe. A
        # grant can expire while prerequisites are being checked; this is
        # admission of not-yet-started work, not interruption of a running
        # handler.
        fencing = self._fencing_failure(
            operation_id,
            generation,
            expected_generation,
            deadline_at,
            started,
            generation_source,
            cancellation_source,
        )
        if fencing is not None:
            return fencing

        grant = self._current_grant(grant, grant_source)
        if not _grant_permits(grant, definition):
            return self._refuse(
                operation_id,
                ToolErrorCode.UNAUTHORIZED,
                "The current grant is no longer valid.",
                started,
            )

        # Resource authority can be withdrawn independently of tool authority,
        # so it must be re-checked against the same snapshot after the probe.
        if not _resources_permitted(
            grant,
            definition,
            normalised_params,
            resolver=self._resource_resolver,
        ):
            return self._refuse(
                operation_id,
                ToolErrorCode.UNAUTHORIZED,
                "The current grant no longer authorises the requested resources.",
                started,
            )

        # The final scope read can itself be slow. Recheck the whole fence and
        # the time-sensitive authority fields after it, so an adapter that
        # finishes reading after expiry, revocation, a generation change, or
        # the deadline cannot start the handler. This narrows the
        # adapter-read window; it is not a claim of atomic, race-free
        # authorisation.
        fencing = self._fencing_failure(
            operation_id,
            generation,
            expected_generation,
            deadline_at,
            started,
            generation_source,
            cancellation_source,
        )
        if fencing is not None:
            return fencing

        if not _grant_is_current(grant):
            return self._refuse(
                operation_id,
                ToolErrorCode.UNAUTHORIZED,
                "The current grant is no longer valid.",
                started,
            )

        try:
            # A handler that runs a container needs to poll the same stop
            # signal the broker fences on. Handlers keep their signatures; the
            # token travels in a context variable that is restored afterwards,
            # so nested dispatch cannot leak one scope into another. With no
            # source at all the scope installs ``NullToken``, so a handler can
            # always ask without a ``None`` check.
            scope_token = (
                None
                if cancellation_source is None
                else _CancellationToken(cancellation_source)
            )
            with cancellation_scope(scope_token):
                value = handler(**normalised_params)
        except Exception as exc:  # noqa: BLE001 - a tool must not crash the host
            return ToolResult(
                operation_id=operation_id,
                ok=False,
                error_code=ToolErrorCode.HANDLER_ERROR,
                stderr=_safe_exception_text(exc),
                timed_out=False,
                duration_ms=self._elapsed_ms(started),
                safe_summary=f"Tool {tool_name!r} raised inside its handler.",
            )

        if isinstance(value, PublicationCandidate):
            # Executor output is only a candidate until publication.  Repeat
            # every host-owned fence while holding one lock across the check
            # and commit so a cooperating authority writer cannot revoke the
            # grant between those two operations.
            with self._publication_lock:
                fencing = self._fencing_failure(
                    operation_id,
                    generation,
                    expected_generation,
                    deadline_at,
                    started,
                    generation_source,
                    cancellation_source,
                )
                if fencing is not None:
                    return fencing
                try:
                    current_grant = grant_source() if grant_source is not None else grant
                except Exception:  # noqa: BLE001 - unreadable authority denies
                    current_grant = None
                if (
                    not _grant_permits(current_grant, definition)
                    or not _grant_is_current(current_grant)
                ):
                    return self._refuse(
                        operation_id,
                        ToolErrorCode.UNAUTHORIZED,
                        "The current grant is no longer valid.",
                        started,
                    )
                if not _resources_permitted(
                    current_grant,
                    definition,
                    normalised_params,
                    resolver=self._resource_resolver,
                ):
                    return self._refuse(
                        operation_id,
                        ToolErrorCode.UNAUTHORIZED,
                        "The current grant no longer authorises the requested resources.",
                        started,
                    )
                # Resolver callbacks and authority adapters may be slow. Read
                # time-varying fences again after them, immediately before the
                # commit, while the shared publication lock is still held.
                fencing = self._fencing_failure(
                    operation_id,
                    generation,
                    expected_generation,
                    deadline_at,
                    started,
                    generation_source,
                    cancellation_source,
                )
                if fencing is not None:
                    return fencing
                try:
                    current_grant = grant_source() if grant_source is not None else grant
                except Exception:  # noqa: BLE001 - unreadable authority denies
                    current_grant = None
                if not _grant_permits(current_grant, definition) or not _grant_is_current(
                    current_grant
                ):
                    return self._refuse(
                        operation_id,
                        ToolErrorCode.UNAUTHORIZED,
                        "The current grant is no longer valid.",
                        started,
                    )
                try:
                    published = value.commit()
                except Exception as exc:  # noqa: BLE001 - publication is in-band
                    return ToolResult(
                        operation_id=operation_id,
                        ok=False,
                        error_code=ToolErrorCode.HANDLER_ERROR,
                        stderr=_safe_exception_text(exc),
                        duration_ms=self._elapsed_ms(started),
                        safe_summary="Tool output could not be published.",
                    )
            return _apply_post_run_conditions(
                self._normalise(
                    operation_id=operation_id,
                    tool_name=tool_name,
                    value=published,
                    duration_ms=self._elapsed_ms(started),
                ),
                cancellation_source,
                deadline_at,
            )

        return _apply_post_run_conditions(
            self._normalise(
                operation_id=operation_id,
                tool_name=tool_name,
                value=value,
                duration_ms=self._elapsed_ms(started),
            ),
            cancellation_source,
            deadline_at,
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

        Rendering happens inside a failure boundary. ``repr`` (and anything
        else that inspects a hostile return object) can raise, and that must
        become a failed result rather than an exception out of ``dispatch``.
        """

        try:
            return self._normalise_value(
                operation_id=operation_id,
                tool_name=tool_name,
                value=value,
                duration_ms=duration_ms,
            )
        except Exception:  # noqa: BLE001 - rendering must not escape
            return ToolResult(
                operation_id=operation_id,
                ok=False,
                error_code=ToolErrorCode.HANDLER_ERROR,
                duration_ms=duration_ms,
                safe_summary=(
                    f"Tool {tool_name!r} returned an unrenderable value."
                ),
            )

    def _normalise_value(
        self,
        *,
        operation_id: str,
        tool_name: str,
        value: Any,
        duration_ms: int,
    ) -> ToolResult:
        """Convert one handler return value; callers wrap failures."""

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

        if inspect.isawaitable(value):
            # A coroutine is not a result. Treating its repr as stdout would
            # report success for work that never ran.
            _close_awaitable(value)
            return ToolResult(
                operation_id=operation_id,
                ok=False,
                error_code=ToolErrorCode.HANDLER_ERROR,
                duration_ms=duration_ms,
                safe_summary=(
                    f"Tool {tool_name!r} returned an awaitable; "
                    "the broker is synchronous."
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
        if isinstance(value, str):
            text = value
        else:
            try:
                text = repr(value)
            except Exception:  # noqa: BLE001 - a hostile repr is a tool defect
                return ToolResult(
                    operation_id=operation_id,
                    ok=False,
                    error_code=ToolErrorCode.HANDLER_ERROR,
                    duration_ms=duration_ms,
                    safe_summary=(
                        f"Tool {tool_name!r} returned an unrenderable value."
                    ),
                )
        return ToolResult(
            operation_id=operation_id,
            ok=True,
            stdout=text,
            exit_code=0,
            duration_ms=duration_ms,
            safe_summary=f"Tool {tool_name!r} completed.",
        )

    def _fencing_failure(
        self,
        operation_id: str,
        generation: int | None,
        expected_generation: int | None,
        deadline_at: datetime | None,
        started: float,
        generation_source: Any = None,
        cancellation_source: Any = None,
    ) -> ToolResult | None:
        """Return a refusal when the execution fence is no longer valid.

        `None` means both checks passed, or were not requested. A missing
        generation never satisfies an expected one, and an ambiguous deadline
        is treated as expired.
        """

        # ``True == 1`` in Python, so a boolean generation must be refused
        # explicitly rather than compared as an integer.
        if expected_generation is not None:
            malformed = not (
                _is_generation(generation) and _is_generation(expected_generation)
            )
            if malformed or generation != expected_generation:
                return self._refuse(
                    operation_id,
                    ToolErrorCode.STALE_GENERATION,
                    "The execution generation is stale.",
                    started,
                )

        # A static pair cannot observe a generation advance while the
        # availability or scope probe runs: both values were captured by the
        # caller. When the host supplies a reader, the comparison is against
        # the value read *now*, which is what the pre-effect fence claims.
        live = _read_generation(generation_source)
        if live is _UNREADABLE:
            return self._refuse(
                operation_id,
                ToolErrorCode.STALE_GENERATION,
                "The current execution generation could not be read.",
                started,
            )
        if live is not _ABSENT and (
            not _is_generation(generation) or generation != live
        ):
            return self._refuse(
                operation_id,
                ToolErrorCode.STALE_GENERATION,
                "The execution generation is stale.",
                started,
            )
        if deadline_at is not None and not _deadline_ok(deadline_at):
            return self._refuse(
                operation_id,
                ToolErrorCode.DEADLINE_EXCEEDED,
                "The operation deadline has passed.",
                started,
            )
        cancellation = _cancellation_state(cancellation_source)
        if cancellation is None or cancellation:
            return self._refuse(
                operation_id,
                ToolErrorCode.CANCELLED,
                "The operation has been cancelled.",
                started,
            )
        return None

    @staticmethod
    def _current_grant(grant: Any, source: Any) -> Any:
        """Read live authority when the host supplied a grant resolver."""

        if source is None:
            return grant
        if not callable(source):
            return None
        try:
            return source()
        except Exception:  # noqa: BLE001 - unreadable authority denies
            return None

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
