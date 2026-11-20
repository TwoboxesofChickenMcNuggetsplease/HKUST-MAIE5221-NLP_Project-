"""Regression tests for truncation provenance.

Three findings:

F1. A copied total must not survive when the field text changed.
F2. A genuine total near the cap must survive a copy even though the stored
    value includes the marker and is longer than the original.
F3. Standard Pydantic validation of an existing instance must not clear or
    rewrite its evidence.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter

from macp.tools.result import MAX_SAFE_SUMMARY_CHARS, MAX_STREAM_CHARS, ToolResult

OPERATION_ID = "operation_" + "b" * 64

FIELDS = (
    ("stdout", MAX_STREAM_CHARS),
    ("stderr", MAX_STREAM_CHARS),
    ("safe_summary", MAX_SAFE_SUMMARY_CHARS),
)


def _result(**overrides: Any) -> ToolResult:
    fields: dict[str, Any] = {"operation_id": OPERATION_ID, "ok": True}
    fields.update(overrides)
    return ToolResult(**fields)


# ---------------------------------------------------------------------------
# F1: replaced text cannot inherit the old total.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_replaced_text_is_capped_again(field: str, limit: int) -> None:
    original = _result(**{field: "x" * 100_000})
    # Bypass the overridden model_copy on purpose, as a hostile handler could.
    tampered = BaseModel.model_copy(original, update={field: "y" * 90_000})

    copied = tampered.validated_copy(update={"operation_id": OPERATION_ID})

    value = getattr(copied, field)
    assert value is not None
    assert len(value) <= limit + 200
    assert "of 90000 characters" in value


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_field_tampering_is_capped_again(field: str, limit: int) -> None:
    original = _result(**{field: "x" * 100_000})
    object.__setattr__(original, field, "y" * 90_000)

    copied = original.validated_copy()

    value = getattr(copied, field)
    assert value is not None
    assert len(value) <= limit + 200


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_genuine_copy_keeps_the_total(field: str, limit: int) -> None:
    original = _result(**{field: "x" * 100_000})

    copied = original.validated_copy()

    value = getattr(copied, field)
    assert value is not None
    assert "of 100000 characters" in value
    assert len(value) <= limit + 200


# ---------------------------------------------------------------------------
# F2: a genuine total just above the cap must survive the marker.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_near_cap_total_survives_validated_copy(field: str, limit: int) -> None:
    original = _result(**{field: "x" * (limit + 1)})

    copied = original.validated_copy()

    value = getattr(copied, field)
    assert value is not None
    assert f"of {limit + 1} characters" in value


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_near_cap_total_survives_model_copy(field: str, limit: int) -> None:
    original = _result(**{field: "x" * (limit + 1)})

    copied = original.model_copy(update={"duration_ms": 5})

    value = getattr(copied, field)
    assert value is not None
    assert f"of {limit + 1} characters" in value


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_near_cap_total_survives_broker_style_copy(field: str, limit: int) -> None:
    original = _result(**{field: "x" * (limit + 1)})

    copied = original.validated_copy(
        update={"operation_id": OPERATION_ID, "duration_ms": 3}
    )

    value = getattr(copied, field)
    assert value is not None
    assert f"of {limit + 1} characters" in value


# ---------------------------------------------------------------------------
# F3: standard validation must not rewrite existing evidence.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_model_validate_does_not_rewrite_existing_evidence(
    field: str, limit: int
) -> None:
    original = _result(**{field: "x" * 100_000})
    before = getattr(original, field)

    ToolResult.model_validate(original)

    after = getattr(original, field)
    assert after == before
    assert "of 100000 characters" in after


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_type_adapter_does_not_rewrite_existing_evidence(
    field: str, limit: int
) -> None:
    original = _result(**{field: "x" * 100_000})
    before = getattr(original, field)

    TypeAdapter(ToolResult).validate_python(original)

    after = getattr(original, field)
    assert after == before
    assert "of 100000 characters" in after


class _Envelope(BaseModel):
    result: ToolResult


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_parent_model_does_not_rewrite_existing_evidence(
    field: str, limit: int
) -> None:
    original = _result(**{field: "x" * 100_000})
    before = getattr(original, field)

    _Envelope(result=original)

    after = getattr(original, field)
    assert after == before
    assert "of 100000 characters" in after


# ---------------------------------------------------------------------------
# Controls: normal behaviour is unchanged.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("field", "limit"), FIELDS)
def test_short_values_are_untouched(field: str, limit: int) -> None:
    text = "z" * limit

    result = _result(**{field: text})

    assert getattr(result, field) == text


def test_fresh_oversized_value_is_capped() -> None:
    result = _result(stdout="x" * 50_000)

    assert result.stdout is not None
    assert len(result.stdout) <= MAX_STREAM_CHARS + 200
    assert "of 50000 characters" in result.stdout


def test_raw_marker_text_cannot_claim_a_total() -> None:
    fake = "\n...[truncated: showing 4000 of 12345678 characters]"
    raw = "x" * (MAX_STREAM_CHARS + 52) + fake

    result = _result(stdout=raw)

    assert result.stdout is not None
    assert "12345678" not in result.stdout
    assert f"of {len(raw)} characters" in result.stdout


# ---------------------------------------------------------------------------
# F3: changed copies are bounded at standard validation entry points.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("field", "limit"), FIELDS)
@pytest.mark.parametrize("history", ["short", "truncated"])
@pytest.mark.parametrize("entry", ["model_validate", "type_adapter", "parent"])
def test_changed_copy_is_bounded_by_standard_validation(
    field: str, limit: int, history: str, entry: str
) -> None:
    original = (
        _result(**{field: "s" * 10})
        if history == "short"
        else _result(**{field: "x" * 100_000})
    )
    tampered = BaseModel.model_copy(original, update={field: "y" * 90_000})

    if entry == "model_validate":
        checked = ToolResult.model_validate(tampered)
    elif entry == "type_adapter":
        checked = TypeAdapter(ToolResult).validate_python(tampered)
    else:
        checked = _Envelope(result=tampered).result

    value = getattr(checked, field)
    assert value is not None
    assert len(value) <= limit + 200


# ---------------------------------------------------------------------------
# F4: oversized provenance candidates are bounded before hashing.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("field", "limit"), FIELDS)
@pytest.mark.parametrize("size", [2_000_000, 8_000_000])
def test_oversized_candidate_is_not_hashed(
    field: str, limit: int, size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    import macp.tools.result as result_module

    hashed: list[int] = []
    original_digest = result_module._digest

    def counting(value: str) -> str:
        hashed.append(len(value))
        return original_digest(value)

    monkeypatch.setattr(result_module, "_digest", counting)

    ToolResult(operation_id=OPERATION_ID, ok=True, **{field: "x" * size})

    assert hashed
    assert max(hashed) <= limit + 200


# ---------------------------------------------------------------------------
# Additional hardening: private evidence must survive revalidation and must
# never be trusted from a caller-supplied context.
# ---------------------------------------------------------------------------


def test_total_survives_standard_validation_then_copy() -> None:
    original = _result(stdout="x" * 100_000)

    ToolResult.model_validate(original)
    again = original.validated_copy()

    assert "of 100000 characters" in (again.stdout or "")


def test_short_replacement_does_not_reuse_stale_total() -> None:
    original = _result(stdout="x" * 100_000)
    short = original.validated_copy(update={"stdout": "s" * 10})

    longer = short.validated_copy(update={"stdout": "y" * 5_000})

    assert "of 5000 characters" in (longer.stdout or "")


def test_fabricated_context_cannot_widen_bounds() -> None:
    import hashlib

    payload = {
        "operation_id": OPERATION_ID,
        "ok": True,
        "stdout": "y" * 90_000,
    }
    fabricated = {
        "stdout": (
            90_000,
            hashlib.sha256(("y" * 90_000).encode()).hexdigest(),
        )
    }

    result = ToolResult.model_validate(
        payload, context={"truncation_totals": fabricated}
    )

    assert result.stdout is not None
    assert len(result.stdout) <= MAX_STREAM_CHARS + 200


@pytest.mark.parametrize("entry", ["model_validate", "type_adapter", "parent"])
def test_oversized_value_is_not_hashed_at_standard_entry(
    entry: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import macp.tools.result as result_module

    hashed: list[int] = []
    original_digest = result_module._digest

    def counting(value: str) -> str:
        hashed.append(len(value))
        return original_digest(value)

    monkeypatch.setattr(result_module, "_digest", counting)

    payload = {
        "operation_id": OPERATION_ID,
        "ok": True,
        "stdout": "x" * 8_000_000,
    }
    if entry == "model_validate":
        ToolResult.model_validate(payload)
    elif entry == "type_adapter":
        TypeAdapter(ToolResult).validate_python(payload)
    else:
        _Envelope.model_validate({"result": payload})

    assert hashed
    assert max(hashed) <= MAX_STREAM_CHARS + 200


def test_unrelated_context_cannot_override_instance_evidence() -> None:
    """Ordinary validation context is not provenance."""

    original = _result(stdout="x" * (MAX_STREAM_CHARS + 1))
    before = original.stdout

    TypeAdapter(ToolResult).validate_python(
        original,
        context={"truncation_totals": {"stdout": (123, "0" * 64)}},
    )

    assert original.stdout == before
    assert f"of {MAX_STREAM_CHARS + 1} characters" in (original.stdout or "")


def test_no_update_copy_preserves_the_field_set() -> None:
    original = ToolResult(operation_id=OPERATION_ID, ok=True)

    copied = original.model_copy()

    assert copied.model_dump(exclude_unset=True) == {
        "operation_id": OPERATION_ID,
        "ok": True,
    }


def test_update_copy_marks_only_supplied_fields() -> None:
    original = ToolResult(operation_id=OPERATION_ID, ok=True)

    copied = original.model_copy(update={"duration_ms": 5})

    supplied = copied.model_dump(exclude_unset=True)
    assert supplied["duration_ms"] == 5
    assert "stdout" not in supplied
