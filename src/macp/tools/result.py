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

import re
from collections.abc import Mapping
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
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

#: Recognises a marker this module produced. Used to keep revalidation
#: idempotent: a 4,000-character prefix that already carries "showing 4000 of
#: 100000" must not be re-truncated into "showing 4000 of 4050", which would
#: destroy the original-size evidence.
_TRUNCATION_PATTERN = re.compile(
    r"\n\.\.\.\[truncated: showing (\d+) of (\d+) characters\]$"
)

#: ``len(marker)`` for the largest possible total. Bounds the accepted
#: already-truncated shape so a marker cannot be used to smuggle extra bytes.
_MARKER_HEADROOM = len(
    TRUNCATION_TEMPLATE.format(shown=10**9, total=10**9)
) + 64


def _is_already_truncated(value: str, limit: int) -> bool:
    """Whether ``value`` has exactly the shape this module emits.

    Accepts only a marker with the expected ``shown`` value, a ``total`` at
    least as large as ``shown``, and a total length of ``limit`` plus the
    marker itself. Anything else is treated as fresh oversized text and is
    truncated again, so a forged marker cannot carry more than the cap.
    """

    match = _TRUNCATION_PATTERN.search(value)
    if match is None:
        return False
    shown, total = int(match.group(1)), int(match.group(2))
    if shown != limit or total < shown:
        return False
    marker = match.group(0)
    if len(marker) > _MARKER_HEADROOM:
        return False
    return len(value) == limit + len(marker)


def _apply_bounds(value: str, limit: int) -> str:
    """Cap ``value`` at ``limit`` characters, idempotently.

    A value that already carries a valid marker is returned unchanged, which
    preserves the original total across copies. Truncation is by Unicode code
    point, so a multi-byte character is never split.
    """

    if len(value) <= limit:
        return value
    if _is_already_truncated(value, limit):
        return value
    marker = TRUNCATION_TEMPLATE.format(shown=limit, total=len(value))
    return value[:limit] + marker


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
    def _apply_output_bounds(self) -> ToolResult:
        """Cap every prompt-facing text field before the object is used.

        Runs as a model validator rather than a field validator so the three
        fields share one rule and so revalidation of an already-truncated value
        is idempotent. ``object.__setattr__`` is required because the model is
        frozen; this is the only place the validator mutates it.
        """

        for field_name, limit in (
            ("stdout", MAX_STREAM_CHARS),
            ("stderr", MAX_STREAM_CHARS),
            ("safe_summary", MAX_SAFE_SUMMARY_CHARS),
        ):
            value = getattr(self, field_name)
            if value is None:
                continue
            bounded = _apply_bounds(value, limit)
            if bounded != value:
                object.__setattr__(self, field_name, bounded)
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
        if update is not None:
            payload.update(dict(update))
        return type(self).model_validate(payload)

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

        if update is None:
            return super().model_copy(deep=deep)
        return self.validated_copy(update)

    @property
    def is_failure(self) -> bool:
        """Convenience predicate for callers that only branch on success."""

        return not self.ok
