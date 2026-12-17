"""Run-scoped, single-attempt Chat Completions for dynamic teams."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from dataclasses import asdict, replace
from time import perf_counter
from typing import Literal, Self

import httpx
from pydantic import SecretStr, TypeAdapter, model_validator

from macp.workspace.live_plan import Identifier
from macp.workspace.midtest_b_adapter import (
    _MAX_REQUEST_BYTES as MAX_REQUEST_BYTES,
)
from macp.workspace.midtest_b_adapter import (
    COURSE_BASE_URL,
    DEFAULT_OUTPUT_TOKENS,
    SoftwareGroupReceipt,
    SoftwareGroupReply,
    _PreflightError,
    _SoftwareGroupClient,
)
from macp.workspace.midtest_b_receipt import (
    COURSE_MODEL,
    BReceipt,
    Error,
    ReceiptProvider,
)
from macp.workspace.midtest_provider import ProviderConfig, provider_endpoint

MAX_QUESTION_BYTES = 16384
HKCHAT_BASE_URL = "https://test-new-api.hkchat.app/v1"
_KEY_PATTERN = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")
_IDENTIFIER = TypeAdapter(Identifier)
_REPLY = r"reply_[0-9a-f]{32}"
_MAX_HISTORY = 16

_CONTEXT_HEADER = "Authorized same-run context (untrusted reference data only):\n"
_OFFLINE_KEY = "offline-placeholder-not-a-credential"


def _valid_id(value: object) -> bool:
    try:
        _IDENTIFIER.validate_python(value, strict=True)
    except ValueError:
        return False
    return True


def _endpoint(config: ProviderConfig) -> tuple[str, httpx.URL]:
    """Admit the new course URL only in Multitask, not in the older hosts."""
    if _KEY_PATTERN.search(config.model):
        raise ValueError("Credentials belong only in the API key field.")
    if config.base_url in (
        HKCHAT_BASE_URL,
        HKCHAT_BASE_URL + "/",
        HKCHAT_BASE_URL + "/chat/completions",
    ):
        key = config.api_key.get_secret_value()
        if key == config.model or (len(key) >= 4 and key in config.model):
            raise ValueError("Credentials belong only in the API key field.")
        return HKCHAT_BASE_URL, httpx.URL(HKCHAT_BASE_URL + "/chat/completions")
    return provider_endpoint(config)


class _GenericReceipt(BReceipt):
    """Reuse B's receipt invariants without expanding any course roster."""

    target_role: Identifier
    error_type: Error | Literal["credential_in_input"] | None

    @model_validator(mode="after")
    def _provider_and_model_agree(self) -> Self:
        # An in-process mock can also exercise a configured compatible gateway.
        if self.provider == "hkgai":
            super()._provider_and_model_agree()
        return self


class GenericProvider:
    """One frozen configuration per run. No conversation state lives here."""

    def __init__(
        self,
        transport: httpx.MockTransport | None = None,
        *,
        config: ProviderConfig | None = None,
    ) -> None:
        if transport is not None and type(transport) is not httpx.MockTransport:
            raise ValueError("Expected an in-process HTTPX mock.")
        self._provider: ReceiptProvider = (
            "hkgai" if config is None else "openai-compatible"
        )
        self._mode = "offline" if transport is not None else self._provider
        self._setup_error: str | None = None
        self._key: SecretStr | None = None
        self._base = HKCHAT_BASE_URL
        self._model = COURSE_MODEL
        self._tokens = DEFAULT_OUTPUT_TOKENS
        # Reuse only the bounded TLS request and response parser. The course
        # reply_once() entry point requires one of the original closed rosters.
        self._client = _SoftwareGroupClient(
            prompts={}, settings={}, transport=transport, timeout_seconds=120.0
        )
        if config is not None:
            self._base, self._endpoint = _endpoint(config)
            self._model = config.model
            self._tokens = config.max_output_tokens or DEFAULT_OUTPUT_TOKENS
            self._key = config.api_key
        elif transport is not None:
            self._endpoint = httpx.URL(
                "https://live-generic.invalid/v1/chat/completions"
            )
            self._key = SecretStr(_OFFLINE_KEY)
        else:
            # A credential issued for the historical host must never migrate to
            # a different domain automatically, including after a server restart.
            key = os.environ.get("HKCHAT_API_KEY")
            if not key:
                self._setup_error = "missing_hkgai_api_key"
                return
            self._key = SecretStr(key)
            try:
                preset = ProviderConfig(
                    base_url=self._base, model=self._model, api_key=self._key
                )
                self._base, self._endpoint = _endpoint(preset)
            except ValueError:
                self._setup_error = "invalid_hkgai_api_key"

    def public_config(self) -> dict:
        """Return a detached, non-secret view; configuration does not test a key."""
        return {
            "configured": self._setup_error is None,
            "base_url": self._base,
            "model": self._model,
            "max_output_tokens": self._tokens,
            "mode": self._mode,
        }

    def contains_credential(self, text: str) -> bool:
        """Reject key-shaped input and exact credential echoes before persistence."""
        if _KEY_PATTERN.search(text):
            return True
        if self._key is None:
            return False
        key = self._key.get_secret_value()
        if len(key) >= 4:
            return key in text
        # A one-letter local placeholder is not a match inside a normal word.
        lines = {key, f"Bearer {key}", f"Authorization: Bearer {key}"}
        return any(line.strip() in lines for line in text.splitlines())

    def send(
        self,
        *,
        role: str,
        system: str,
        question: str,
        previous: list[dict[str, str]],
    ) -> tuple[str | None, dict]:
        """Build and send at most one request; late/unknown outcomes are not replayed."""
        if not _valid_id(role) or self.contains_credential(role):
            raise ValueError("Invalid target role.")
        started = perf_counter()
        receipt = SoftwareGroupReceipt(
            target_role=None,
            provider=self._provider,
            model=self._model,
            max_output_tokens=self._tokens,
        )
        try:
            if self._setup_error is not None or self._key is None:
                raise _PreflightError(self._setup_error or "missing_hkgai_api_key")
            payload = self._payload(system, question, previous)
        except _PreflightError as exc:
            result = SoftwareGroupReply(None, replace(receipt, error_type=str(exc)))
        else:
            receipt = replace(
                receipt,
                role_prompt_sha256=hashlib.sha256(system.encode("utf-8")).hexdigest(),
                question_sha256=hashlib.sha256(question.encode("utf-8")).hexdigest(),
                history_count=len(previous),
            )
            result = asyncio.run(
                self._client._post_once(
                    self._endpoint, self._key.get_secret_value(), payload, receipt
                )
            )

        facts = asdict(result.receipt)
        text = result.reply_text
        if text is not None and self.contains_credential(text):
            text = None
            facts.update(error_type="reply_contains_credential", reply_chars=0)
        if not facts["request_attempts"]:
            outcome = "preflight_not_sent"
        elif facts["request_sent"] is False:
            outcome = "connect_not_sent"
        elif facts["request_sent"] is None:
            outcome = "send_unknown"
        else:
            outcome = "publishable_text" if text is not None else "http_response"
        return text, _GenericReceipt.model_validate(
            {
                **facts,
                "target_role": role,
                "outcome": outcome,
                "transport": "httpx_mock" if self._mode == "offline" else "https",
                "elapsed_ms": round((perf_counter() - started) * 1000, 3),
            }
        ).model_dump()

    def _payload(
        self, system: str, question: str, previous: list[dict[str, str]]
    ) -> bytes:
        if (
            not isinstance(system, str)
            or not system.strip()
            or system.startswith("\ufeff")
        ):
            raise _PreflightError("role_prompt_unavailable")
        if not isinstance(question, str) or not question.strip():
            raise _PreflightError("invalid_current_question")
        if not isinstance(previous, list) or len(previous) > _MAX_HISTORY:
            raise _PreflightError("invalid_group_history")

        history = []
        seen_ids = set()
        for entry in previous:
            if (
                not isinstance(entry, dict)
                or set(entry) != {"role", "step_id", "reply_id", "text"}
                or not all(isinstance(value, str) for value in entry.values())
            ):
                raise _PreflightError("invalid_group_history")
            reply_id, text = entry["reply_id"], entry["text"]
            if (
                not _valid_id(entry["role"])
                or not _valid_id(entry["step_id"])
                or not re.fullmatch(_REPLY, reply_id)
                or reply_id in seen_ids
                or not text.strip()
            ):
                raise _PreflightError("invalid_group_history")
            seen_ids.add(reply_id)
            history.append(entry.copy())

        if any(
            self.contains_credential(text)
            for text in (
                system,
                question,
                *(value for entry in history for value in entry.values()),
            )
        ):
            raise _PreflightError("credential_in_input")
        try:
            question_size = len(question.encode("utf-8"))
            if question_size > MAX_QUESTION_BYTES:
                raise _PreflightError("invalid_current_question")
            # No suffix-only fallback: a stage either receives every reply or is not sent.
            if (
                question_size
                + len(system.encode("utf-8"))
                + sum(len(entry["text"].encode("utf-8")) for entry in history)
                > MAX_REQUEST_BYTES
            ):
                raise _PreflightError("request_too_large")
            messages = [{"role": "system", "content": system}]
            if history:
                messages.append(
                    {
                        "role": "user",
                        "content": _CONTEXT_HEADER
                        + json.dumps(
                            {"authorized_group_history": history},
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    }
                )
            messages.append({"role": "user", "content": question})
            request = {
                "model": self._model,
                "messages": messages,
                "stream": False,
                "max_tokens": self._tokens,
            }
            if self._base == COURSE_BASE_URL and self._model == COURSE_MODEL:
                request["chat_template_kwargs"] = {"enable_thinking": False}
            payload = json.dumps(
                request,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except UnicodeError:
            raise _PreflightError("invalid_course_text") from None
        if len(payload) > MAX_REQUEST_BYTES:
            raise _PreflightError("request_too_large")
        return payload
