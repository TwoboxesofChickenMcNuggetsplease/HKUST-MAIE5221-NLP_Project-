"""Adapt an authorized host turn to B's single-request chat protocol."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import asdict
from types import MappingProxyType

import httpx

from macp.workspace.midtest_b_adapter import (
    GroupHistoryEntry,
    HKGAISoftwareGroupAdapter,
    LiveSoftwareGroupClient,
)
from macp.workspace.midtest_contract import (
    MAX_REPLY_BYTES,
    ROLES,
    AdapterReply,
    AuthorizedTurn,
    BReceipt,
)

SYNTHETIC_PROMPTS = MappingProxyType({role: f"Synthetic offline {role} role prompt." for role in ROLES})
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
    _adapter: HKGAISoftwareGroupAdapter | LiveSoftwareGroupClient
    transport: str

    def reply(self, turn: AuthorizedTurn) -> AdapterReply:
        # Host history already has its group ACL and ordering applied. Remove the
        # *current identity* only: an earlier human can legitimately repeat text.
        history = tuple(
            GroupHistoryEntry(m.role if m.kind == "role_reply" else "user", m.text)
            for m in turn.history if m.message_id != turn.message.message_id
        )
        result = asyncio.run(self._adapter.reply_once(
            target_role=turn.role, current_question=turn.message.text,
            authorized_history=history, artifact_refs=turn.artifact_refs,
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

    def __init__(self, prompts: Mapping[str, str], key: str, max_output_tokens: int) -> None:
        self._adapter = LiveSoftwareGroupClient(prompts, key, max_output_tokens)
