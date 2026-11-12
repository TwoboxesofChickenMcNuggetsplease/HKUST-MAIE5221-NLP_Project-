"""Containment tests for ``ToolResult``.

Two properties matter to the platform: an oversized stream must be cut down
before the object exists, and a result must be immutable evidence once built.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from macp.tools.result import (
    MAX_SAFE_SUMMARY_CHARS,
    MAX_STREAM_CHARS,
    ToolResult,
)


def _result(**overrides: object) -> ToolResult:
    fields: dict[str, object] = {
        "operation_id": "operation_" + "b" * 64,
        "ok": True,
        "exit_code": 0,
    }
    fields.update(overrides)
    return ToolResult(**fields)  # type: ignore[arg-type]


def test_defaults_for_unavailable_fields_are_none_or_empty() -> None:
    result = _result()

    assert result.error_code is None
    assert result.stdout is None
    assert result.stderr is None
    assert result.timed_out is False
    assert result.duration_ms == 0
    assert result.artifact_ids == []
    assert result.safe_summary == ""
    assert result.is_failure is False


def test_short_streams_are_preserved_verbatim() -> None:
    text = "x" * MAX_STREAM_CHARS

    result = _result(stdout=text, stderr=text)

    assert result.stdout == text
    assert result.stderr == text
    assert "truncated" not in result.stdout


def test_oversized_stdout_is_truncated_with_a_marker() -> None:
    text = "a" * (MAX_STREAM_CHARS + 1234)

    result = _result(stdout=text)

    assert result.stdout is not None
    assert result.stdout.startswith("a" * MAX_STREAM_CHARS)
    assert f"showing {MAX_STREAM_CHARS} of {len(text)} characters" in result.stdout
    assert len(result.stdout) < len(text)


def test_oversized_stderr_is_truncated_independently() -> None:
    result = _result(stderr="e" * 10_000)

    assert result.stderr is not None
    assert result.stderr.count("truncated: showing") == 1
    assert "of 10000 characters" in result.stderr


def test_truncation_never_splits_a_unicode_code_point() -> None:
    # "é" is two UTF-8 bytes but one code point; the cap is counted in code
    # points, so the retained prefix must end on a complete character.
    text = "a" * (MAX_STREAM_CHARS - 1) + "éééé"

    result = _result(stdout=text)

    assert result.stdout is not None
    head = result.stdout.split("\n...[truncated", 1)[0]
    assert len(head) == MAX_STREAM_CHARS
    # The retained prefix must still be valid, complete text.
    assert head.isprintable()
    assert head.endswith("é")


def test_oversized_safe_summary_is_capped() -> None:
    result = _result(safe_summary="s" * (MAX_SAFE_SUMMARY_CHARS + 50))

    assert len(result.safe_summary) > MAX_SAFE_SUMMARY_CHARS
    assert "truncated: showing" in result.safe_summary


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _result(shell_command="rm -rf /")


def test_result_is_frozen_evidence() -> None:
    result = _result()

    with pytest.raises(ValidationError):
        result.ok = False  # type: ignore[misc]


def test_negative_duration_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _result(duration_ms=-1)


def test_artifact_ids_are_deduplicated_in_order() -> None:
    result = _result(artifact_ids=["artifact_b", "artifact_a", "artifact_b", ""])

    assert result.artifact_ids == ["artifact_b", "artifact_a"]


def test_empty_operation_id_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ToolResult(operation_id="", ok=True)


def test_failure_result_can_carry_no_process_evidence() -> None:
    result = _result(ok=False, error_code="UNAUTHORIZED", exit_code=None)

    assert result.is_failure is True
    assert result.exit_code is None
    assert result.stdout is None
