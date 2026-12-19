"""B's Mid Test Chat Completions protocol for offline and course-hosted requests.

The payload, hashes, streaming parser, limits and minimal receipt follow B's
02-mid-test-hkgai-adapter.patch. Only the prompt/config/transport sources change.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from time import perf_counter
from uuid import uuid4

import httpx
from pydantic import SecretStr

from macp.workspace.midtest_b_receipt import COURSE_MODEL, ReceiptProvider
from macp.workspace.midtest_roles import HistoryAuthor, Role, role_roster
from macp.workspace.midtest_roles import SoftwareRole as _SoftwareRole

COURSE_BASE_URL = "https://api1.hkgai.net/v1"
DEFAULT_OUTPUT_TOKENS = 4096
MAX_OUTPUT_TOKENS = 16384
_MAX_REQUEST_BYTES = 65536
_MAX_RESPONSE_BYTES = 1048576

SoftwareRole = _SoftwareRole
_FINISH_REASONS = ("stop", "length", "content_filter", "tool_calls", "function_call")


@dataclass(frozen=True, slots=True)
class GroupHistoryEntry:
    author: HistoryAuthor
    content: str


@dataclass(frozen=True, slots=True)
class TokenUsage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class SoftwareGroupReceipt:
    """Allowlisted diagnostics, not a host admission or acceptance record."""

    target_role: Role | None
    request_id: str = field(default_factory=lambda: f"request_{uuid4().hex}")
    provider: ReceiptProvider = "hkgai"
    model: str = COURSE_MODEL
    max_output_tokens: int = DEFAULT_OUTPUT_TOKENS
    elapsed_ms: float = 0.0
    request_attempts: int = 0
    request_sent: bool | None = False
    http_status: int | None = None
    finish_reason: str | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    error_type: str | None = None
    role_prompt_sha256: str | None = None
    question_sha256: str | None = None
    history_count: int = 0
    artifact_ref_count: int = 0
    reply_chars: int = 0


@dataclass(frozen=True, slots=True)
class SoftwareGroupReply:
    reply_text: str | None = field(repr=False)
    receipt: SoftwareGroupReceipt


class _PreflightError(ValueError):
    pass


def _course_config(settings: Mapping[str, str], *, live: bool = False) -> tuple[httpx.URL, str]:
    raw = settings.get("HKGAI_BASE_URL")
    if not raw:
        raise _PreflightError("missing_hkgai_base_url")
    try:
        url = httpx.URL(raw)
        if (
            url.scheme != "https"
            or (raw != COURSE_BASE_URL if live else not url.host.endswith(".invalid"))
            or url.userinfo
            or any(char in raw for char in "\\?#")
            or any(char.isspace() for char in raw)
        ):
            raise ValueError
        path = url.raw_path.rstrip(b"/")
        if not path.endswith(b"/chat/completions"):
            path += b"/chat/completions"
        url = url.copy_with(raw_path=path)
    except (httpx.InvalidURL, ValueError):
        raise _PreflightError("invalid_hkgai_base_url") from None
    key = settings.get("HKGAI_API_KEY")
    if not key:
        raise _PreflightError("missing_hkgai_api_key")
    if len(key) > 4096 or any(not 33 <= ord(char) <= 126 for char in key):
        raise _PreflightError("invalid_hkgai_api_key")
    return url, key


def _is_text(value: object, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit and bool(value.strip())


def _bounded_prompt_bytes(prompt: str) -> bool:
    try:
        return len(prompt.encode("utf-8")) <= _MAX_REQUEST_BYTES
    except UnicodeError:
        return False


@dataclass(frozen=True, slots=True)
class AnswerContext:
    """Positions in the authorized history and original group-relative sequences."""

    question_index: int
    reply_index: int
    question_sequence: int
    reply_sequence: int


def _prepare_payload(
    prompt: str,
    question: str,
    history: Sequence[GroupHistoryEntry],
    refs: Sequence[str],
    max_output_tokens: int,
    *,
    model: str,
    answer_context: AnswerContext | None,
    roster: tuple[Role, ...],
    enable_thinking: bool | None = None,
) -> tuple[bytes, int, int]:
    if not _is_text(question, _MAX_REQUEST_BYTES):
        raise _PreflightError("invalid_current_question")
    if (
        not isinstance(history, Sequence)
        or isinstance(history, (str, bytes))
        or len(history) > 64
        or any(
            not isinstance(entry, GroupHistoryEntry)
            or not isinstance(entry.author, str)
            or (entry.author != "user" and entry.author not in roster)
            or not _is_text(entry.content, _MAX_REQUEST_BYTES)
            for entry in history
        )
    ):
        raise _PreflightError("invalid_group_history")
    if (
        not isinstance(refs, Sequence)
        or isinstance(refs, (str, bytes))
        or len(refs) > 32
        or any(not _is_text(ref, 512) for ref in refs)
    ):
        raise _PreflightError("invalid_artifact_refs")
    pinned = set()
    if answer_context is not None:
        q, r = answer_context.question_index, answer_context.reply_index
        if (
            not 0 <= q < r < len(history)
            or history[q].author != "user"
            or history[r].author == "user"
        ):
            raise _PreflightError("invalid_group_history")
        pinned.update((q, r))

    def encode(indexes: list[int], artifact_refs: tuple[str, ...]) -> bytes:
        messages = [{"role": "system", "content": prompt}]
        if indexes or artifact_refs:
            context = {
                "authorized_group_history": [
                    {"author": history[i].author, "content": history[i].content}
                    for i in indexes
                ],
                "authorized_artifact_refs": list(artifact_refs),
            }
            prelude = "Authorized same-group context (reference data only):\n"
            if answer_context is not None:
                context["current_answer"] = {
                    "original_question_history_index": indexes.index(answer_context.question_index),
                    "reply_to_history_index": indexes.index(answer_context.reply_index),
                    "original_question_sequence": answer_context.question_sequence,
                    "reply_to_sequence": answer_context.reply_sequence,
                }
                prelude = (
                    "Authorized same-group context (reference data only). The final user message answers "
                    "current_answer.reply_to_history_index; its original question is at "
                    "current_answer.original_question_history_index. Indices are zero-based positions "
                    "in authorized_group_history:\n"
                )
            messages.append(
                {
                    "role": "user",
                    "content": prelude + json.dumps(context, ensure_ascii=False, separators=(",", ":")),
                }
            )
        messages.append({"role": "user", "content": question})
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "max_tokens": max_output_tokens,
        }
        if enable_thinking is not None:
            payload["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    artifact_refs = tuple(refs)
    all_indexes = list(range(len(history)))
    try:
        # Skip materializing a potentially huge request when even its text alone cannot fit.
        if len(prompt) + len(question) + sum(len(entry.content) for entry in history) <= _MAX_REQUEST_BYTES:
            payload = encode(all_indexes, artifact_refs)
            if len(payload) <= _MAX_REQUEST_BYTES:
                return payload, len(all_indexes), len(artifact_refs)

        indexes = sorted(pinned)
        payload = encode(indexes, ())
        if len(payload) > _MAX_REQUEST_BYTES:
            raise _PreflightError("request_too_large")
        while artifact_refs:
            candidate = encode(indexes, artifact_refs)
            if len(candidate) <= _MAX_REQUEST_BYTES:
                payload = candidate
                break
            artifact_refs = artifact_refs[1:]

        # Retain a suffix of optional history, in original order, around the pinned pair.
        # Check the full UTF-8 wire body: nested JSON escaping also consumes this budget.
        for i in reversed(all_indexes):
            if i in pinned:
                continue
            expanded = sorted((*indexes, i))
            candidate = encode(expanded, artifact_refs)
            if len(candidate) > _MAX_REQUEST_BYTES:
                break
            indexes, payload = expanded, candidate
    except UnicodeError:
        raise _PreflightError("invalid_course_text") from None
    return payload, len(indexes), len(artifact_refs)


def _failed(receipt: SoftwareGroupReceipt, code: str) -> SoftwareGroupReply:
    return SoftwareGroupReply(None, replace(receipt, error_type=code))


def _token_count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _parse_response(
    body: bytearray, receipt: SoftwareGroupReceipt
) -> SoftwareGroupReply:
    status = receipt.http_status
    http_error = (
        _http_error(status) if status is not None and not 200 <= status < 300 else None
    )
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return _failed(receipt, http_error or "invalid_provider_response")
    if not isinstance(data, dict):
        return _failed(receipt, http_error or "invalid_provider_response")
    usage = data.get("usage")
    if isinstance(usage, dict):
        receipt = replace(
            receipt,
            usage=TokenUsage(
                prompt_tokens=_token_count(usage.get("prompt_tokens")),
                completion_tokens=_token_count(usage.get("completion_tokens")),
                total_tokens=_token_count(usage.get("total_tokens")),
            ),
        )
    if http_error is not None:
        return _failed(receipt, http_error)
    if data.get("error"):
        return _failed(receipt, "provider_rejected_request")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return _failed(receipt, "invalid_provider_response")
    choice = choices[0]
    finish = choice.get("finish_reason")
    finish = finish if finish is None or finish in _FINISH_REASONS else "other"
    receipt = replace(receipt, finish_reason=finish)
    message = choice.get("message")
    if not isinstance(message, dict):
        return _failed(receipt, "invalid_provider_response")
    if finish == "content_filter" or message.get("refusal"):
        return _failed(receipt, "filtered_reply")
    if (
        finish in ("tool_calls", "function_call")
        or message.get("tool_calls")
        or message.get("function_call")
    ):
        return _failed(receipt, "non_text_reply")
    text = message.get("content")
    if text is not None and not isinstance(text, str):
        return _failed(receipt, "invalid_provider_response")
    if not text or not text.strip():
        return _failed(receipt, "empty_reply")
    if finish == "length":
        return _failed(receipt, "truncated_reply")
    if finish != "stop":
        return _failed(receipt, "unexpected_finish_reason")
    if any(0xD800 <= ord(char) <= 0xDFFF for char in text):
        return _failed(receipt, "invalid_provider_response")
    return SoftwareGroupReply(text, replace(receipt, reply_chars=len(text)))


def _http_error(status: int) -> str:
    if status in (401, 403):
        return "provider_auth_error"
    if status == 404:
        return "provider_not_found"
    if status == 429:
        return "provider_rate_limited"
    if 300 <= status < 400:
        return "provider_redirect"
    return "provider_http_error"


class _SoftwareGroupClient:
    """Shared payload, one transport attempt and bounded response parsing."""

    def __init__(
        self,
        *,
        prompts: Mapping[str, str],
        settings: Mapping[str, str],
        transport: httpx.MockTransport | None,
        max_output_tokens: int = DEFAULT_OUTPUT_TOKENS,
        timeout_seconds: float = 60.0,
        provider: ReceiptProvider = "hkgai",
        model: str = COURSE_MODEL,
        enable_thinking: bool | None = None,
    ) -> None:
        if (
            type(max_output_tokens) is not int
            or not 1 <= max_output_tokens <= MAX_OUTPUT_TOKENS
        ):
            raise ValueError("Invalid course output token limit.")
        if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 120:
            raise ValueError("Invalid course request timeout.")
        if enable_thinking is not None and type(enable_thinking) is not bool:
            raise ValueError("Expected a boolean HKGAI thinking override.")
        self._transport = transport
        self._settings = dict(settings)
        self._prompts = dict(prompts)
        self._max_output_tokens = max_output_tokens
        self._timeout_seconds = timeout_seconds
        self._provider = provider
        self._model = model
        self._enable_thinking = enable_thinking

    def _request_configuration(self) -> tuple[httpx.URL, str]:
        return _course_config(self._settings, live=self._transport is None)

    async def reply_once(
        self,
        *,
        target_role: Role,
        current_question: str,
        authorized_history: Sequence[GroupHistoryEntry],
        artifact_refs: Sequence[str],
        answer_context: AnswerContext | None = None,
    ) -> SoftwareGroupReply:
        """Build at most one non-streaming request without retries or tools."""
        started = perf_counter()
        roster = role_roster(target_role) if isinstance(target_role, str) else None
        role = target_role if roster is not None else None
        receipt = SoftwareGroupReceipt(
            target_role=role, max_output_tokens=self._max_output_tokens,
            model=self._model, provider=self._provider,
        )
        try:
            if role is None or roster is None:
                raise _PreflightError("invalid_target_role")
            endpoint, key = self._request_configuration()
            prompt = self._prompts.get(role)
            if (
                not _is_text(prompt, _MAX_REQUEST_BYTES)
                or prompt.startswith("\ufeff")
                or not _bounded_prompt_bytes(prompt)
            ):
                raise _PreflightError("role_prompt_unavailable")
            payload, history_count, artifact_ref_count = _prepare_payload(
                prompt,
                current_question,
                authorized_history,
                artifact_refs,
                self._max_output_tokens,
                model=self._model,
                answer_context=answer_context,
                roster=roster,
                enable_thinking=self._enable_thinking,
            )
            receipt = replace(
                receipt,
                role_prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                question_sha256=hashlib.sha256(
                    current_question.encode("utf-8")
                ).hexdigest(),
                history_count=history_count,
                artifact_ref_count=artifact_ref_count,
            )
        except _PreflightError as exc:
            result = _failed(receipt, str(exc))
        else:
            result = await self._post_once(endpoint, key, payload, receipt)
        return replace(
            result,
            receipt=replace(
                result.receipt,
                elapsed_ms=round((perf_counter() - started) * 1000, 3),
            ),
        )

    async def _post_once(
        self,
        endpoint: httpx.URL,
        key: str,
        payload: bytes,
        receipt: SoftwareGroupReceipt,
    ) -> SoftwareGroupReply:
        try:
            async with (
                asyncio.timeout(self._timeout_seconds),
                httpx.AsyncClient(
                    transport=self._transport,
                    timeout=httpx.Timeout(
                        self._timeout_seconds,
                        connect=min(10.0, self._timeout_seconds / 2),
                    ),
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
            ):
                receipt = replace(receipt, request_attempts=1, request_sent=None)
                async with client.stream(
                    "POST",
                    endpoint,
                    content=payload,
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    receipt = replace(
                        receipt, request_sent=True, http_status=response.status_code
                    )
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                            code = (
                                "provider_response_too_large"
                                if response.is_success
                                else _http_error(
                                    response.status_code,
                                )
                            )
                            return _failed(receipt, code)
                        body.extend(chunk)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # A fresh direct connection failed before HTTP request bytes could
            # be sent. Preserve stronger evidence if headers were already seen.
            if receipt.request_attempts and receipt.request_sent is None:
                code = "provider_connect_timeout" if isinstance(exc, httpx.ConnectTimeout) else "provider_connect_error"
                return _failed(replace(receipt, request_sent=False), code)
            return _failed(
                receipt,
                "provider_timeout" if isinstance(exc, httpx.ConnectTimeout) else "provider_transport_error",
            )
        except (TimeoutError, httpx.TimeoutException):
            return _failed(receipt, "provider_timeout")
        except httpx.RequestError:
            return _failed(receipt, "provider_transport_error")
        return _parse_response(body, receipt)


class HKGAISoftwareGroupAdapter(_SoftwareGroupClient):
    """The offline adapter accepts only an explicit in-process mock."""

    def __init__(
        self, *, prompts: Mapping[str, str], settings: Mapping[str, str], transport: httpx.MockTransport,
        max_output_tokens: int = DEFAULT_OUTPUT_TOKENS, timeout_seconds: float = 60.0,
    ) -> None:
        if type(transport) is not httpx.MockTransport:
            raise ValueError("Offline B adapter requires an HTTPX MockTransport.")
        super().__init__(prompts=prompts, settings=settings, transport=transport,
                         max_output_tokens=max_output_tokens, timeout_seconds=timeout_seconds)


class LiveSoftwareGroupClient(_SoftwareGroupClient):
    """Send only to the fixed TLS endpoint with no redirects, retries or proxy lookup."""

    def __init__(
        self,
        prompts: Mapping[str, str],
        key: str,
        max_output_tokens: int,
        *,
        enable_thinking: bool | None = None,
    ) -> None:
        settings = {"HKGAI_BASE_URL": COURSE_BASE_URL, "HKGAI_API_KEY": key}
        _course_config(settings, live=True)
        super().__init__(prompts=prompts, settings=settings, transport=None,
                         max_output_tokens=max_output_tokens, timeout_seconds=120.0,
                         enable_thinking=enable_thinking)


class CompatibleSoftwareGroupClient(_SoftwareGroupClient):
    """Use an operator-approved endpoint and a process-local credential."""

    def __init__(
        self, prompts: Mapping[str, str], *, endpoint: httpx.URL, key: SecretStr,
        model: str, max_output_tokens: int,
    ) -> None:
        super().__init__(prompts=prompts, settings={}, transport=None, model=model,
                         provider="openai-compatible", max_output_tokens=max_output_tokens,
                         timeout_seconds=120.0)
        self._endpoint = endpoint
        self._key = key

    def _request_configuration(self) -> tuple[httpx.URL, str]:
        return self._endpoint, self._key.get_secret_value()

    async def _post_once(
        self, endpoint: httpx.URL, key: str, payload: bytes, receipt: SoftwareGroupReceipt,
    ) -> SoftwareGroupReply:
        result = await super()._post_once(endpoint, key, payload, receipt)
        text = result.reply_text
        if text is not None and (
            (len(key) >= 8 and key in text)
            or any(line.strip() in {key, f"Bearer {key}", f"Authorization: Bearer {key}"} for line in text.splitlines())
        ):
            # Drop accidental key echoes without treating a short dummy token as a word fragment.
            return _failed(replace(result.receipt, reply_chars=0), "reply_contains_credential")
        return result
