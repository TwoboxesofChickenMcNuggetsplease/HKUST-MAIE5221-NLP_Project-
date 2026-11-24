"""Bounded transport metadata the host can store and return to group members."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from macp.workspace.midtest_roles import Role

COURSE_MODEL = "t2_hkgai-v3_fp8_1m_e7"
ReceiptProvider = Literal["hkgai", "openai-compatible"]
ModelID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}$")]


class _Record(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, revalidate_instances="always"
    )


Count = Annotated[int, Field(ge=0, le=2**63 - 1)]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Outcome = Literal[
    "preflight_not_sent", "connect_not_sent", "send_unknown", "http_response", "publishable_text"
]
Error = Literal[
    "invalid_target_role",
    "role_prompt_unavailable",
    "missing_hkgai_base_url",
    "invalid_hkgai_base_url",
    "missing_hkgai_api_key",
    "invalid_hkgai_api_key",
    "invalid_current_question",
    "invalid_group_history",
    "invalid_artifact_refs",
    "request_too_large",
    "invalid_course_text",
    "provider_connect_timeout",
    "provider_connect_error",
    "provider_timeout",
    "provider_transport_error",
    "provider_response_too_large",
    "invalid_provider_response",
    "provider_rejected_request",
    "provider_auth_error",
    "provider_not_found",
    "provider_rate_limited",
    "provider_redirect",
    "provider_http_error",
    "filtered_reply",
    "non_text_reply",
    "empty_reply",
    "truncated_reply",
    "unexpected_finish_reason",
    "reply_too_large",
    "reply_contains_credential",
]


class BUsage(_Record):
    prompt_tokens: Count | None
    completion_tokens: Count | None
    total_tokens: Count | None


class BReceipt(_Record):
    """B's local correlation ID is not a provider ID, budget hold or replay key."""

    outcome: Outcome
    transport: Literal["httpx_mock", "https"] = "httpx_mock"
    provider: ReceiptProvider
    model: ModelID
    target_role: Role
    request_id: Annotated[str, Field(pattern=r"^request_[0-9a-f]{32}$")]
    max_output_tokens: Annotated[int, Field(ge=1, le=16384)]
    elapsed_ms: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    request_attempts: Annotated[int, Field(ge=0, le=1)]
    request_sent: bool | None
    http_status: Annotated[int, Field(ge=100, le=599)] | None
    finish_reason: (
        Literal[
            "stop", "length", "content_filter", "tool_calls", "function_call", "other"
        ]
        | None
    )
    usage: BUsage
    error_type: Error | None
    role_prompt_sha256: Digest | None
    question_sha256: Digest | None
    history_count: Annotated[int, Field(ge=0, le=16)]
    artifact_ref_count: Annotated[int, Field(ge=0, le=32)]
    reply_chars: Annotated[int, Field(ge=0, le=1048576)]

    @model_validator(mode="after")
    def _provider_and_model_agree(self) -> BReceipt:
        if self.provider == "hkgai" and self.model != COURSE_MODEL:
            raise ValueError("A course receipt must identify the fixed course model.")
        if self.transport == "httpx_mock" and self.provider != "hkgai":
            raise ValueError("A mock receipt must identify the offline course adapter.")
        return self

    @model_validator(mode="after")
    def _facts_agree(self) -> BReceipt:
        if self.request_attempts == 0:
            expected = "preflight_not_sent"
            valid = self.request_sent is False and self.http_status is None
        elif self.request_sent is False:
            expected = "connect_not_sent"
            valid = self.http_status is None
        elif self.request_sent is None:
            expected = "send_unknown"
            valid = self.http_status is None
        else:
            expected = (
                "publishable_text" if self.error_type is None else "http_response"
            )
            valid = self.request_sent is True and self.http_status is not None
        if self.outcome != expected or not valid:
            raise ValueError(
                "Receipt outcome disagrees with the transport observations."
            )
        if (self.outcome == "connect_not_sent") != (
            self.error_type in {"provider_connect_timeout", "provider_connect_error"}
        ):
            raise ValueError("Only a proven connection failure can mark a transport attempt unsent.")
        if self.http_status is None and (
            self.finish_reason is not None
            or self.reply_chars
            or any(value is not None for value in self.usage.model_dump().values())
        ):
            raise ValueError(
                "No response headers were observed; provider measurements must remain absent."
            )
        if self.outcome == "publishable_text":
            if not (
                200 <= self.http_status < 300
                and self.finish_reason == "stop"
                and self.reply_chars > 0
            ):
                raise ValueError("No complete text candidate.")
        elif self.error_type is None or (
            self.reply_chars and self.error_type != "reply_too_large"
        ):
            raise ValueError("No safe explanation for the missing reply.")
        if self.request_attempts and (
            self.question_sha256 is None or self.role_prompt_sha256 is None
        ):
            raise ValueError("A transport attempt must identify its prepared inputs.")
        return self
