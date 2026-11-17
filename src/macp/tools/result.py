"""Typed tool results consumed by the evaluator, the runtime, and the LLM.

``ToolResult`` is the single shape returned by every tool handler and by the
tool broker. It is deliberately boring and immutable so that the trusted
evaluator (Member D) can score runs from evidence without re-parsing free
text, and so that a model cannot mutate a result once it has been recorded.

Security invariant: ``stdout`` and ``stderr`` are truncated to
:data:`MAX_STREAM_CHARS` before the object exists. A runaway program that
prints gigabytes therefore cannot exhaust process memory or flood the model
context. The truncation marker records how much was withheld so a reviewer
can tell "no output" from "output suppressed".
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)

__all__ = ["MAX_SAFE_SUMMARY_CHARS", "MAX_STREAM_CHARS", "ToolResult"]

#: Hard cap on each captured stream, in characters. 4000 characters is roughly
#: 1k tokens of English or ~2.7k tokens of Chinese: enough to diagnose a
#: failure, small enough that several results still fit in a context window.
MAX_STREAM_CHARS = 4000

#: Hard cap on ``safe_summary``, which is the only free-text field intended for
#: direct inclusion in a prompt.
MAX_SAFE_SUMMARY_CHARS = 1000

TRUNCATION_TEMPLATE = "\n...[truncated: showing {shown} of {total} characters]"


def _inherited_totals(context: Any) -> dict[str, int]:
    """Read trusted truncation provenance from a validation context.

    Provenance is only ever supplied by :meth:`ToolResult.validated_copy`, for
    fields that the copy did not change. Raw text is never parsed for a total:
    a marker-looking suffix supplied by a handler must not be able to claim an
    original length it never had.
    """

    if not isinstance(context, Mapping):
        return {}
    raw = context.get("truncation_totals")
    if not isinstance(raw, Mapping):
        return {}
    return {
        key: value
        for key, value in raw.items()
        if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool)
    }


class ToolResult(BaseModel):
    """Outcome of one tool operation.

    Every field is either observed or explicitly unavailable. Missing values
    are ``None`` (or an empty collection), never a fabricated zero: a broker
    that could not run a handler must not look like a handler that exited 0.

    Fields:
        operation_id: Stable identifier of the operation, minted by the host.
            Used by the evaluator to join results with evidence records.
        ok: Whether the operation completed as requested. This is *not* a
            claim that the underlying task succeeded.
        error_code: Machine-readable failure class, e.g. ``UNAUTHORIZED``,
            ``UNKNOWN_TOOL``, ``INVALID_PARAMS``, ``HANDLER_ERROR``. ``None``
            when ``ok`` is true.
        stdout: Captured standard output, truncated to
            :data:`MAX_STREAM_CHARS`.
        stderr: Captured standard error, truncated to
            :data:`MAX_STREAM_CHARS`.
        exit_code: Process exit status when a process ran; ``None`` when the
            operation was refused before execution.
        timed_out: Whether the wall-clock budget was exhausted.
        duration_ms: Measured wall-clock duration in milliseconds.
        artifact_ids: Identifiers of immutable artifacts produced by the
            operation, in creation order. Stored as a tuple: ``frozen=True``
            freezes the model's fields, not a contained list, so a mutable
            list would let a handler mutate evidence after dispatch. Pydantic
            accepts a list on input and converts it.
        safe_summary: Short, reviewer-facing summary that is safe to place in
            a prompt. It must not contain host paths, credentials, or raw
            model output.

    The model is frozen: results are evidence, and evidence is append-only.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Original lengths recorded when this instance truncated a field. Kept
    #: private, so serialised output cannot round-trip fabricated provenance.
    _truncation_totals: dict[str, int] = PrivateAttr(default_factory=dict)

    operation_id: str = Field(min_length=1, max_length=256)
    ok: bool
    error_code: str | None = Field(default=None, max_length=128)
    stdout: str | None = None
    stderr: str | None = None
    exit_code: int | None = None
    timed_out: bool = False
    duration_ms: int = Field(default=0, ge=0)
    artifact_ids: tuple[str, ...] = ()
    safe_summary: str = ""

    @model_validator(mode="after")
    def _apply_output_bounds(self, info: ValidationInfo) -> ToolResult:
        """Cap every prompt-facing text field before the object is used.

        A field is left untouched only when the validation context carries
        provenance saying this instance already truncated it. Fresh text is
        always measured and re-capped, so a 4,052-character string that ends
        with a fake "showing 4000 of 12345678" marker is recorded as 4,052
        characters rather than trusted as 12 million.

        Provenance travels only through :meth:`validated_copy`, and only for
        fields that copy did not replace. It is never derived from the text, so
        there is no unbounded integer parsing and no way to forge a total from
        raw output.
        """

        self._truncation_totals.clear()
        self._truncation_totals.update(_inherited_totals(info.context))

        for field_name, limit in (
            ("stdout", MAX_STREAM_CHARS),
            ("stderr", MAX_STREAM_CHARS),
            ("safe_summary", MAX_SAFE_SUMMARY_CHARS),
        ):
            value = getattr(self, field_name)
            if value is None or len(value) <= limit:
                continue
            total = self._truncation_totals.get(field_name)
            if total is not None and total >= len(value):
                continue
            marker = TRUNCATION_TEMPLATE.format(shown=limit, total=len(value))
            object.__setattr__(self, field_name, value[:limit] + marker)
            self._truncation_totals[field_name] = len(value)
        return self

    @field_validator("artifact_ids", mode="after")
    @classmethod
    def _dedupe_artifacts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Drop duplicate artifact identifiers while preserving order.

        Duplicates would double-count an artifact in scoring and in handoff
        reporting; stable de-duplication keeps the result comparable across
        retries. The return value is a tuple so the result cannot be mutated
        through a shared list after it has been recorded.
        """

        seen: set[str] = set()
        unique: list[str] = []
        for artifact_id in value:
            if artifact_id and artifact_id not in seen:
                seen.add(artifact_id)
                unique.append(artifact_id)
        return tuple(unique)

    def validated_copy(self, update: Mapping[str, Any] | None = None) -> ToolResult:
        """Rebuild this result through full validation.

        ``BaseModel.model_copy(update=...)`` deliberately skips validators, so
        a 100,000-character ``stdout`` can be injected into an otherwise valid
        result. Any code that changes a result — especially at a trust
        boundary such as the broker — must use this method instead.

        Returns:
            A new, fully validated ``ToolResult``.
        """

        payload = self.model_dump()
        provenance = dict(self._truncation_totals)
        if update is not None:
            updates = dict(update)
            payload.update(updates)
            # A replaced field has no trusted history: measure it afresh.
            for field_name in updates:
                provenance.pop(field_name, None)
        return type(self).model_validate(
            payload, context={"truncation_totals": provenance}
        )

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> ToolResult:
        """Validated ``model_copy``.

        Overrides Pydantic's unchecked implementation so that even a caller
        that reaches for the familiar API cannot bypass the output bounds. A
        copy without updates still copies the model as usual.
        """

        # Rebuild rather than delegating to Pydantic's copy: the inherited
        # implementation does not validate, and it would share the private
        # provenance dict between the two instances.
        return self.validated_copy(update)

    @property
    def is_failure(self) -> bool:
        """Convenience predicate for callers that only branch on success."""

        return not self.ok
