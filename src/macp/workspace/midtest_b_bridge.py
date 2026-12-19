"""Adapt an authorized host turn to B's single-request chat protocol."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import asdict
from types import MappingProxyType

import httpx

from macp.workspace.midtest_b_adapter import (
    MAX_OUTPUT_TOKENS,
    AnswerContext,
    CompatibleSoftwareGroupClient,
    GroupHistoryEntry,
    HKGAISoftwareGroupAdapter,
    LiveSoftwareGroupClient,
)
from macp.workspace.midtest_contract import (
    MAX_REPLY_BYTES,
    AdapterReply,
    AuthorizedTurn,
    BReceipt,
)
from macp.workspace.midtest_provider import (
    ProviderConfig,
    provider_endpoint,
)
from macp.workspace.midtest_roles import ALL_ROLES

SYNTHETIC_PROMPTS = MappingProxyType({role: f"Synthetic offline {role} role prompt." for role in ALL_ROLES})
_SYNTHETIC_SETTINGS = MappingProxyType({
    "HKGAI_BASE_URL": "https://midtest.invalid/v1/",
    "HKGAI_API_KEY": "offline-placeholder-not-a-credential",
})


def _canned_completion(_: httpx.Request) -> httpx.Response:
    # This is intentionally fixed. Do not open a socket, use a private course
    # prompt, echo the input, or make simulated usage appear to be billed usage.
    return httpx.Response(200, json={"choices": [{
        "finish_reason": "stop",
        "message": {"content": "Offline mock: which acceptance criterion should the group check?"},
    }]})


class _BGroupAdapter:
    _adapter: HKGAISoftwareGroupAdapter | LiveSoftwareGroupClient | CompatibleSoftwareGroupClient | None
    transport: str

    def reply(self, turn: AuthorizedTurn) -> AdapterReply:
        if self._adapter is None:
            raise ValueError("No compatible provider is configured.")
        # Host history already has its group ACL and ordering applied. Remove the
        # *current identity* only: an earlier human can legitimately repeat text.
        previous = tuple(m for m in turn.history if m.message_id != turn.message.message_id)
        history = tuple(
            GroupHistoryEntry(m.role if m.kind == "role_reply" else "user", m.text)
            for m in previous
        )
        answer_context = None
        if turn.message.kind == "answer":
            # The host has already pinned both messages from the same authorized
            # group. Refer to them by position/sequence without sending host IDs.
            question = next((i for i, m in enumerate(previous)
                             if m.kind == "question" and m.question_id == turn.message.question_id), None)
            reply = next((i for i, m in enumerate(previous)
                          if m.kind == "role_reply" and m.message_id == turn.message.reply_to
                          and m.question_id == turn.message.question_id and m.role == turn.role), None)
            if question is None or reply is None:
                raise ValueError("The authorized answer context is incomplete.")
            answer_context = AnswerContext(question, reply, previous[question].sequence, previous[reply].sequence)
        result = asyncio.run(self._adapter.reply_once(
            target_role=turn.role, current_question=turn.message.text,
            authorized_history=history, artifact_refs=turn.artifact_refs,
            answer_context=answer_context,
        ))
        facts = asdict(result.receipt)
        text = result.reply_text
        if text is not None and len(text.encode("utf-8")) > MAX_REPLY_BYTES:
            # B received a complete reply; A cannot publish it. Keep the real
            # character count in the safe receipt, never an edited partial reply.
            facts["error_type"] = "reply_too_large"
            text = None
        if not result.receipt.request_attempts:
            outcome = "preflight_not_sent"
        elif result.receipt.request_sent is False:
            outcome = "connect_not_sent"
        elif result.receipt.request_sent is None:
            outcome = "send_unknown"
        else:
            outcome = "publishable_text" if text is not None else "http_response"
        return AdapterReply(text=text, receipt=BReceipt.model_validate(
            {**facts, "outcome": outcome, "transport": self.transport}
        ))


class OfflineBGroupAdapter(_BGroupAdapter):
    transport = "httpx_mock"

    def __init__(
        self, *, transport: httpx.MockTransport | None = None,
        prompts: Mapping[str, str] | None = None, configured: bool = True,
        timeout_seconds: float = 60.0,
    ) -> None:
        self._adapter = HKGAISoftwareGroupAdapter(
            prompts=SYNTHETIC_PROMPTS if prompts is None else prompts,
            settings=_SYNTHETIC_SETTINGS if configured else {},
            transport=httpx.MockTransport(_canned_completion) if transport is None else transport,
            timeout_seconds=timeout_seconds,
        )


class LiveBGroupAdapter(_BGroupAdapter):
    transport = "https"

    def __init__(
        self,
        prompts: Mapping[str, str],
        key: str,
        max_output_tokens: int,
        *,
        enable_thinking: bool | None = None,
    ) -> None:
        self._adapter = LiveSoftwareGroupClient(prompts, key, max_output_tokens, enable_thinking=enable_thinking)


class ConfigurableLiveBGroupAdapter(_BGroupAdapter):
    """Single host-owned configuration; never stores the credential in group state."""

    transport = "https"

    def __init__(self, prompts: Mapping[str, str], max_output_tokens: int) -> None:
        if type(max_output_tokens) is not int or not 1 <= max_output_tokens <= MAX_OUTPUT_TOKENS:
            raise ValueError("Invalid default output token limit.")
        self._adapter = None
        self._prompts = dict(prompts)
        self._default_limit = max_output_tokens
        self._status: dict[str, str | int | bool | None] = {
            "configured": False,
            "base_url": None,
            "model": None,
            "max_output_tokens": max_output_tokens,
        }

    @property
    def configured(self) -> bool:
        return self._adapter is not None

    def configuration(self) -> dict[str, str | int | bool | None]:
        return dict(self._status)

    def configure(self, config: ProviderConfig) -> dict[str, str | int | bool | None]:
        base_url, endpoint = provider_endpoint(config)
        limit = self._default_limit if config.max_output_tokens is None else config.max_output_tokens
        adapter = CompatibleSoftwareGroupClient(
            self._prompts, endpoint=endpoint, key=config.api_key, model=config.model, max_output_tokens=limit,
        )
        self._adapter = adapter
        self._status = {
            "configured": True,
            "base_url": base_url,
            "model": config.model,
            "max_output_tokens": limit,
        }
        return self.configuration()
