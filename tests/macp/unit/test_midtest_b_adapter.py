"""B's 28 adapter cases ported to explicit synthetic inputs, plus offline-boundary checks."""

from __future__ import annotations

import asyncio
import hashlib
import json
import socket
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path
from typing import cast

import httpx
import pytest

from macp.workspace import midtest
from macp.workspace.midtest_b_adapter import (
    COURSE_MODEL,
    GroupHistoryEntry,
    HistoryAuthor,
    HKGAISoftwareGroupAdapter,
    SoftwareGroupReply,
    SoftwareRole,
)

RequestHandler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]

_PRIVATE_KEY = "private-test-bearer"
_BASE_URL = "https://course.invalid/gateway/v1/"
_QUESTION = "  First question \u7b2c\u4e00\u9898?\r\n"
_REPLY = "  A mock response.\n"


def _completion(
    content: str | None = _REPLY,
    *,
    finish: str | None = "stop",
    usage: dict | None = None,
    **message_fields: object,
) -> dict:
    return {
        "id": "private-gateway-id",
        "choices": [
            {
                "message": {"content": content, **message_fields},
                "finish_reason": finish,
            }
        ],
        "usage": {"prompt_tokens": 18, "completion_tokens": 7, "total_tokens": 25}
        if usage is None
        else usage,
    }


@pytest.fixture(autouse=True)
def no_external_network(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows asyncio creates its local control pipe via socketpair. No DNS or
    # model traffic is permitted, and this fixture never reads/mutates API keys.
    in_pair = ContextVar("b_test_socketpair", default=False)
    original_pair, original_connect = socket.socketpair, socket.socket.connect

    def denied(*args, **kwargs):
        pytest.fail("Offline adapter attempted to use the network")

    def pair(*args, **kwargs):
        token = in_pair.set(True)
        try:
            return original_pair(*args, **kwargs)
        finally:
            in_pair.reset(token)

    def connect(sock, addr):
        return original_connect(sock, addr) if in_pair.get() else denied()

    monkeypatch.setattr(socket, "socketpair", pair)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(socket, "getaddrinfo", denied)


class _Case:
    def __init__(self):
        self.prompts = {role: f"Original {role} prompt.\r\n" for role in ("lead", "dev", "qa", "release")}
        self.settings = {"HKGAI_BASE_URL": _BASE_URL, "HKGAI_API_KEY": _PRIVATE_KEY}
        self.transport = httpx.MockTransport(lambda _: pytest.fail("Unexpected mock request."))

    def record(self, handler: RequestHandler) -> list[httpx.Request]:
        requests: list[httpx.Request] = []

        async def handle(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            result = handler(request)
            return result if isinstance(result, httpx.Response) else await result

        self.transport = httpx.MockTransport(handle)
        return requests

    def adapter(self, *, timeout_seconds: float = 60.0) -> HKGAISoftwareGroupAdapter:
        return HKGAISoftwareGroupAdapter(
            prompts=self.prompts, settings=self.settings, transport=self.transport,
            timeout_seconds=timeout_seconds,
        )


@pytest.fixture
def case() -> _Case:
    return _Case()


async def _first_turn(case: _Case) -> SoftwareGroupReply:
    return await case.adapter().reply_once(
        target_role="lead",
        current_question=_QUESTION,
        authorized_history=(),
        artifact_refs=(),
    )


async def test_first_question_uses_exact_lead_prompt_and_single_question(
    case: _Case,
) -> None:
    del case.prompts["qa"]  # Non-target prompts need not exist.
    requests = case.record(lambda _: httpx.Response(200, json=_completion()))
    result = await _first_turn(case)
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == f"{_BASE_URL}chat/completions"
    assert request.headers["authorization"] == f"Bearer {_PRIVATE_KEY}"
    assert json.loads(request.content) == {
        "model": "t2_hkgai-v3_fp8_1m_e7",
        "stream": False,
        "max_tokens": 4096,
        "messages": [
            {"role": "system", "content": "Original lead prompt.\r\n"},
            {"role": "user", "content": _QUESTION},
        ],
    }
    assert result.reply_text == _REPLY
    receipt = result.receipt
    assert receipt.model == COURSE_MODEL
    assert receipt.request_attempts == 1 and receipt.request_sent is True
    assert receipt.http_status == 200 and receipt.finish_reason == "stop"
    assert receipt.error_type is None and receipt.reply_chars == len(_REPLY)
    assert receipt.usage.total_tokens == 25
    assert (
        receipt.role_prompt_sha256
        == hashlib.sha256(b"Original lead prompt.\r\n").hexdigest()
    )
    assert receipt.question_sha256 == hashlib.sha256(_QUESTION.encode()).hexdigest()
    assert receipt.history_count == receipt.artifact_ref_count == 0
    assert not any(
        value in repr(result) for value in (_PRIVATE_KEY, _REPLY, _QUESTION, _BASE_URL)
    )


@pytest.mark.parametrize("role", ["lead", "dev", "qa", "release"])
async def test_only_target_role_has_system_privilege_and_history_stays_ordered(
    role: SoftwareRole,
    case: _Case,
) -> None:
    requests = case.record(lambda _: httpx.Response(200, json=_completion()))
    adapter = case.adapter()
    history = (
        GroupHistoryEntry("user", "An earlier question"),
        GroupHistoryEntry("dev", "A previous answer"),
        GroupHistoryEntry("qa", "A check result"),
    )
    refs = ("artifact/candidate@v2", "check/last-run")
    result = await adapter.reply_once(
        target_role=role,
        current_question=_QUESTION,
        authorized_history=history,
        artifact_refs=refs,
    )
    assert result.receipt.history_count == 3 and result.receipt.artifact_ref_count == 2
    messages = json.loads(requests[0].content)["messages"]
    assert [message["role"] for message in messages] == ["system", "user", "user"]
    assert messages[0]["content"] == f"Original {role} prompt.\r\n"
    context = json.loads(messages[1]["content"].split("\n", 1)[1])
    assert context == {
        "authorized_group_history": [asdict(entry) for entry in history],
        "authorized_artifact_refs": list(refs),
    }
    assert messages[2]["content"] == _QUESTION
    assert sum(_QUESTION in message["content"] for message in messages) == 1
    await adapter.reply_once(
        target_role=role,
        current_question="New unrelated input",
        authorized_history=(),
        artifact_refs=(),
    )
    assert len(json.loads(requests[1].content)["messages"]) == 2


@pytest.mark.parametrize(
    "base_url",
    [
        None,
        "http://course.invalid/",
        "https://user:pw@course.invalid/",
        "https://course.invalid/?key=secret",
        "https://course.invalid/#tag",
    ],
)
async def test_unconfigured_or_unsafe_endpoint_is_rejected_before_transport(
    base_url: str | None,
    case: _Case,
) -> None:
    if base_url is None:
        del case.settings["HKGAI_BASE_URL"]
    else:
        case.settings["HKGAI_BASE_URL"] = base_url
    requests = case.record(lambda _: pytest.fail("No request should be made"))
    result = await _first_turn(case)
    assert not requests and result.reply_text is None
    assert result.receipt.request_attempts == 0 and result.receipt.request_sent is False
    assert result.receipt.error_type == (
        "missing_hkgai_base_url" if base_url is None else "invalid_hkgai_base_url"
    )
    assert result.receipt.usage.total_tokens is None


async def test_missing_key_stops_even_if_other_provider_credentials_exist(
    case: _Case,
) -> None:
    del case.settings["HKGAI_API_KEY"]
    case.settings["OPENAI_API_KEY"] = "unrelated-test-bearer"
    requests = case.record(lambda _: pytest.fail("No request should be made"))
    result = await _first_turn(case)
    assert not requests and result.receipt.error_type == "missing_hkgai_api_key"
    assert result.receipt.request_sent is False


async def test_unavailable_original_role_prompt_cannot_fall_back_to_another_role(
    case: _Case,
) -> None:
    del case.prompts["lead"]
    requests = case.record(lambda _: pytest.fail("No request should be made"))
    result = await _first_turn(case)
    assert not requests and result.receipt.error_type == "role_prompt_unavailable"
    assert result.receipt.request_sent is False


async def test_history_cannot_supply_system_messages_and_oversize_input_never_sends(
    case: _Case,
) -> None:
    requests = case.record(lambda _: pytest.fail("No request should be made"))
    adapter = case.adapter()
    invalid = await adapter.reply_once(
        target_role="lead",
        current_question=_QUESTION,
        authorized_history=(
            GroupHistoryEntry(cast(HistoryAuthor, "system"), "Untrusted"),
        ),
        artifact_refs=(),
    )
    large = await adapter.reply_once(
        target_role="lead",
        current_question="\u3a10" * 24576,
        authorized_history=(),
        artifact_refs=(),
    )
    assert not requests and invalid.receipt.error_type == "invalid_group_history"
    assert large.receipt.error_type == "request_too_large"


@pytest.mark.parametrize(
    "content,finish,error",
    [
        (None, "length", "empty_reply"),
        (" \r\n", "stop", "empty_reply"),
        ("Partial answer", "length", "truncated_reply"),
        (None, "content_filter", "filtered_reply"),
        (None, "tool_calls", "non_text_reply"),
        ("Candidate", "private-unexpected-status", "unexpected_finish_reason"),
    ],
)
async def test_no_publishable_text_keeps_safe_finish_reason_and_usage(
    content: str | None,
    finish: str,
    error: str,
    case: _Case,
) -> None:
    case.settings["HKGAI_BASE_URL"] = f"{_BASE_URL}chat/completions"
    requests = case.record(
        lambda _: httpx.Response(
            200,
            json=_completion(
                content,
                finish=finish,
                usage={"prompt_tokens": 18, "completion_tokens": True},
                reasoning_content="private chain not a publishable answer",
            ),
        )
    )
    result = await _first_turn(case)
    assert len(requests) == 1 and str(requests[0].url) == f"{_BASE_URL}chat/completions"
    assert result.reply_text is None and result.receipt.reply_chars == 0
    assert result.receipt.error_type == error
    assert result.receipt.finish_reason == (
        "other" if finish.startswith("private-") else finish
    )
    assert asdict(result.receipt.usage) == {
        "prompt_tokens": 18,
        "completion_tokens": None,
        "total_tokens": None,
    }
    assert "private" not in json.dumps(asdict(result.receipt))


@pytest.mark.parametrize(
    "status,error",
    [
        (307, "provider_redirect"),
        (401, "provider_auth_error"),
        (404, "provider_not_found"),
        (429, "provider_rate_limited"),
        (500, "provider_http_error"),
    ],
)
async def test_http_rejections_and_redirects_do_not_leak_errors_or_retry(
    status: int,
    error: str,
    case: _Case,
) -> None:
    requests = case.record(
        lambda _: httpx.Response(
            status,
            headers={"Location": "https://different.invalid/"},
            json={
                "error": {"type": "private-server-type", "message": _PRIVATE_KEY},
                "usage": {"prompt_tokens": 9},
            },
        )
    )
    result = await _first_turn(case)
    assert len(requests) == result.receipt.request_attempts == 1
    assert result.receipt.request_sent is True and result.receipt.http_status == status
    assert result.receipt.error_type == error and result.reply_text is None
    assert (
        result.receipt.finish_reason is None
        and result.receipt.usage.total_tokens is None
    )
    assert result.receipt.usage.prompt_tokens == 9
    assert _PRIVATE_KEY not in repr(result) and "private-server-type" not in repr(
        result
    )


async def test_timeout_without_headers_is_not_confirmation_of_send(
    case: _Case,
) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(_PRIVATE_KEY, request=request)

    requests = case.record(timeout)
    result = await _first_turn(case)
    assert len(requests) == result.receipt.request_attempts == 1
    assert result.receipt.request_sent is None and result.receipt.http_status is None
    assert result.receipt.error_type == "provider_timeout" and _PRIVATE_KEY not in repr(
        result
    )


def test_even_a_programmatic_adapter_must_use_the_exact_mock_transport(case: _Case) -> None:
    with pytest.raises(ValueError, match="MockTransport"):
        HKGAISoftwareGroupAdapter(
            prompts=case.prompts, settings=case.settings, transport=cast(httpx.MockTransport, object()),
        )


async def test_public_endpoint_is_rejected_even_if_explicitly_supplied(case: _Case) -> None:
    case.settings["HKGAI_BASE_URL"] = "https://example.org/v1"
    requests = case.record(lambda _: pytest.fail("No request should be made"))
    result = await _first_turn(case)
    assert not requests and result.receipt.error_type == "invalid_hkgai_base_url"
    assert result.receipt.request_attempts == 0 and result.receipt.request_sent is False


async def test_end_to_end_deadline_bounds_a_stalled_request(
    case: _Case,
) -> None:
    async def stalled(_: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError("The transport was not cancelled.")

    requests = case.record(stalled)
    result = await case.adapter(timeout_seconds=0.1).reply_once(
        target_role="lead",
        current_question=_QUESTION,
        authorized_history=(),
        artifact_refs=(),
    )
    assert len(requests) == 1 and result.receipt.request_attempts == 1
    assert result.receipt.error_type == "provider_timeout"
    assert result.receipt.request_sent is None


@pytest.mark.parametrize(
    "body,error",
    [
        (b"gateway sent a private HTML page", "invalid_provider_response"),
        (b" " * 1048577, "provider_response_too_large"),
    ],
)
async def test_bad_response_body_does_not_escape_into_receipt(
    body: bytes,
    error: str,
    case: _Case,
) -> None:
    requests = case.record(lambda _: httpx.Response(200, content=body))
    result = await _first_turn(case)
    assert len(requests) == 1 and result.reply_text is None
    assert result.receipt.error_type == error and result.receipt.request_sent is True
    assert "gateway sent" not in repr(result.receipt)


@pytest.mark.parametrize("command", ["ask", "answer"])
def test_cli_submits_exact_synthetic_file_without_opening_any_transport(tmp_path, monkeypatch, command):
    text = "  e\u0301 / \u9898\r\nsecond\n\t"
    source = tmp_path / "synthetic.txt"
    source.write_bytes(text.encode("utf-8"))
    trace = []

    def capture(args, method, route, payload):
        trace.append((method, route, payload["text"]))
        return 200, {}

    monkeypatch.setattr(midtest, "_http_request", capture)
    selector = ["--role", "qa"] if command == "ask" else ["--reply-to", "msg_synthetic"]
    argv = [command, "--key", "k1", "--group", "g1", *selector, "--text-file", str(source)]
    assert midtest.main(argv) == 0
    route = "questions" if command == "ask" else "answers"
    assert trace == [("POST", midtest.PREFIX + route, text)]
    with pytest.raises(SystemExit, match="2"):
        midtest.main([*argv, "--text", "ambiguous"])
    assert len(trace) == 1


@pytest.mark.parametrize("raw", [
    b"\xef\xbb\xbfno BOM", b"\xff", b"binary\x00", b" \t\n", b"x" * 2049, b"x" * 8193,
], ids=["bom", "invalid_utf8", "nul", "blank", "char_limit", "byte_limit"])
def test_invalid_file_rejected_before_cli_dispatch(tmp_path, monkeypatch, raw):
    source = tmp_path / "synthetic.txt"
    source.write_bytes(raw)
    monkeypatch.setattr(midtest, "_http_request", lambda *_: pytest.fail("Invalid input was sent"))
    with pytest.raises(SystemExit, match="2"):
        midtest.main(["ask", "--key", "k1", "--group", "g1", "--role", "qa", "--text-file", str(source)])


@pytest.mark.parametrize("unsafe", ["CON", "a.txt:hidden", "../input.txt", r"\\offline.invalid\share\a"])
def test_unsafe_path_rejected_before_filesystem_lookup(monkeypatch, unsafe):
    monkeypatch.setattr(Path, "lstat", lambda *_: pytest.fail("Unsafe input path reached the filesystem"))
    with pytest.raises(ValueError, match="Unsafe"):
        midtest._read_text_file(Path(unsafe))


def test_directory_is_not_an_input_file(tmp_path):
    with pytest.raises(ValueError, match="regular text file"):
        midtest._read_text_file(tmp_path)
