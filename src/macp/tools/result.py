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

import hashlib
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

#: Upper bound on the marker text itself. A value longer than ``limit`` plus
#: this cannot be one this module produced, so it is bounded without hashing.
_MAX_MARKER_CHARS = 128


def _digest(value: str) -> str:
    """Fingerprint of one bounded field value.

    ``surrogatepass`` keeps arbitrary Python strings hashable: an exception
    message can contain an unpaired surrogate, and a strict UTF-8 encode would
    raise from inside result construction, escaping the handler-error boundary.
    """

    return hashlib.sha256(
        value.encode("utf-8", errors="surrogatepass")
    ).hexdigest()


_TruncationEvidence = tuple[int, str]


def _copy_provenance(
    context: Any,
) -> tuple[dict[str, _TruncationEvidence], tuple[str, ...]]:
    """Read provenance and replaced fields supplied by ``validated_copy``.

    Only a context tagged with ``provenance_origin == "validated_copy"`` is
    trusted. Ordinary validation context is ignored, so a caller cannot
    override an instance's own recorded evidence by passing an unrelated
    ``truncation_totals`` entry to ``model_validate`` or ``TypeAdapter``.

    Each evidence entry is ``(original_total, digest_of_bounded_value)``. The
    total is metadata; the digest proves the field still holds the text that
    produced it. Raw text is never parsed for a total.
    """

    if not isinstance(context, Mapping):
        return {}, ()
    if context.get("provenance_origin") != "validated_copy":
        return {}, ()

    evidence: dict[str, _TruncationEvidence] = {}
    raw = context.get("truncation_totals")
    if isinstance(raw, Mapping):
        for key, entry in raw.items():
            if not isinstance(key, str):
                continue
            if not isinstance(entry, tuple) or len(entry) != 2:
                continue
            total, digest = entry
            if (
                isinstance(total, int)
                and not isinstance(total, bool)
                and isinstance(digest, str)
            ):
                evidence[key] = (total, digest)

    replaced_raw = context.get("replaced_fields")
    replaced: tuple[str, ...] = ()
    if isinstance(replaced_raw, (tuple, list, set, frozenset)):
        replaced = tuple(
            item for item in replaced_raw if isinstance(item, str)
        )
    return evidence, replaced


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

    #: Original length and value fingerprint recorded when this instance
    #: truncated a field. Kept private, so serialised output cannot round-trip
    #: fabricated provenance.
    _truncation_totals: dict[str, tuple[int, str]] = PrivateAttr(
        default_factory=dict
    )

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

        A field keeps its recorded total only when the digest of its current
        text matches the digest stored with that total. Evidence comes from
        this instance and from the copy context; a copied result whose text was
        replaced fails the digest check and is bounded again, while a genuine
        result revalidated through any standard Pydantic entry point keeps its
        evidence unchanged.

        Oversized values are bounded *before* hashing. A provenance candidate
        longer than ``limit + marker`` cannot be a bounded value this module
        produced, so it is truncated without allocating a second copy of the
        full input.
        """

        inherited, replaced = _copy_provenance(info.context)
        totals: dict[str, tuple[int, str]] = dict(self._truncation_totals)
        # A field replaced by the copy has no trusted history.
        for field_name in replaced:
            totals.pop(field_name, None)
        totals.update(inherited)

        for field_name, limit in (
            ("stdout", MAX_STREAM_CHARS),
            ("stderr", MAX_STREAM_CHARS),
            ("safe_summary", MAX_SAFE_SUMMARY_CHARS),
        ):
            value = getattr(self, field_name)
            if value is None or len(value) <= limit:
                # No evidence is needed for an in-bounds field. Dropping any
                # stale entry keeps the record consistent with the value.
                totals.pop(field_name, None)
                continue
            evidence = totals.get(field_name)
            if (
                evidence is not None
                and len(value) <= limit + _MAX_MARKER_CHARS
                and evidence[1] == _digest(value)
            ):
                # Same bounded text this provenance describes; keep the total.
                continue
            marker = TRUNCATION_TEMPLATE.format(shown=limit, total=len(value))
            bounded = value[:limit] + marker
            object.__setattr__(self, field_name, bounded)
            totals[field_name] = (len(value), _digest(bounded))

        # Replace the private mapping instead of clearing it in place. Pydantic
        # may hand a revalidated object the same private dict as the original;
        # mutating it would erase the original's evidence even though its text
        # never changed.
        self._truncation_totals = totals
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
        updates: dict[str, Any] = {}
        replaced: tuple[str, ...] = ()
        if update is not None:
            updates = dict(update)
            payload.update(updates)
            replaced = tuple(updates)
            # A replaced field has no trusted history: measure it afresh.
            for field_name in replaced:
                provenance.pop(field_name, None)
        copied = type(self).model_validate(
            payload,
            context={
                "provenance_origin": "validated_copy",
                "truncation_totals": provenance,
                "replaced_fields": replaced,
            },
        )
        # A full dump makes every default look explicitly supplied. Restore the
        # original field-set semantics, adding only keys the update provided.
        fields_set = set(self.__pydantic_fields_set__)
        fields_set.update(updates)
        object.__setattr__(copied, "__pydantic_fields_set__", fields_set)
        return copied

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
