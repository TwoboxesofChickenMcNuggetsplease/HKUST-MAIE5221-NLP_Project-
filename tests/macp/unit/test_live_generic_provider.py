"""Run-local model selection, bounded wire context and safe evidence."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest

from macp.workspace.live_generic import LiveGenericRuns
from macp.workspace.live_generic_hkgai import (
    HKCHAT_BASE_URL,
    HKCHAT_MODEL,
    GenericConfig,
    GenericProvider,
    _GenericReceipt,
)
from macp.workspace.midtest_b_adapter import COURSE_BASE_URL
from macp.workspace.midtest_provider import ProviderConfig, ProviderOriginDenied
from scripts.check_live_generic_acceptance import audit_run
from scripts.live_generic_server import LiveGenericServer

no_network = pytest.mark.usefixtures("week02_no_network")

SECRET = "synthetic-only-provider-credential"
CONFIG = {
    "api_key": SECRET,
    "model": "mock-model",
    "base_url": "https://api.deepseek.com/v1/chat/completions",
    "max_output_tokens": 222,
}
PRIOR = {
    "role": "Studio_1",
    "step_id": "write-1",
    "reply_id": "reply_" + "a" * 32,
    "text": "First draft.",
}
TURN = {
    "role": "Studio_1",
    "system": "Complete the assigned section.",
    "question": "  Prepare a production brief.\r\n",
    "previous": [PRIOR],
}


def completion(text):
    return httpx.Response(
        200, json={"choices": [{"finish_reason": "stop", "message": {"content": text}}]}
    )


def _reasoning(settings):
    return {k: settings[k] for k in ("thinking", "reasoning_effort") if k in settings}


def _metered(text, details, finish="stop", completed=222):
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": finish,
                    "message": {"content": text, "reasoning_content": SECRET},
                }
            ],
            "usage": {
                "prompt_tokens": 20,
                "completion_tokens": completed,
                "total_tokens": 242,
                "completion_tokens_details": details,
            },
        },
    )


@no_network
@pytest.mark.parametrize(
    "text,finish,count,error",
    [
        ("Done.", "stop", 0, None),
        ("A fragment", "length", 120, "truncated_reply"),
        ("", "length", 222, "empty_reply"),
    ],
)
def test_deepseek_records_only_the_reasoning_count(text, finish, count, error):
    details = {"reasoning_tokens": count, "private_metadata": SECRET}
    provider = GenericProvider(
        httpx.MockTransport(lambda _: _metered(text, details, finish)),
        config=GenericConfig(**CONFIG),
    )
    candidate, receipt = provider.send(**TURN)
    assert candidate == (text or None)
    assert receipt["error_type"] == error
    assert receipt["reasoning_tokens"] == count
    assert receipt["usage"] == {
        "prompt_tokens": 20,
        "completion_tokens": 222,
        "total_tokens": 242,
    }
    assert SECRET not in json.dumps(receipt)
    with pytest.raises(ValueError):
        _GenericReceipt.model_validate({**receipt, "reasoning_tokens": 223})


@no_network
@pytest.mark.parametrize(
    "base,details,completed",
    [
        (HKCHAT_BASE_URL, {"reasoning_tokens": 1}, 222),
        (CONFIG["base_url"], {"reasoning_tokens": 1}, None),
        (CONFIG["base_url"], [], 222),
        (CONFIG["base_url"], {}, 222),
        *[
            (CONFIG["base_url"], {"reasoning_tokens": value}, 222)
            for value in (None, True, -1, 223, 1.0, "1", {"value": 1})
        ],
    ],
)
def test_untrusted_or_unavailable_reasoning_usage_keeps_legacy_receipt(
    base, details, completed
):
    provider = GenericProvider(
        httpx.MockTransport(lambda _: _metered("OK", details, completed=completed)),
        config=GenericConfig(**{**CONFIG, "base_url": base}),
    )
    text, receipt = provider.send(**TURN)
    assert text == "OK" and "reasoning_tokens" not in receipt
    assert _GenericReceipt.model_validate(receipt).reasoning_tokens is None


@no_network
def test_deepseek_empty_output_journal_counts_usage_once(tmp_path):
    runs = LiveGenericRuns(
        tmp_path,
        transport=httpx.MockTransport(
            lambda _: _metered("", {"reasoning_tokens": 222}, "length")
        ),
    )
    runs.configure(CONFIG)
    run_id = uuid4().hex
    runs.submit(run_id, "Write a brief.")
    deadline = monotonic() + 6
    while (state := runs.status(run_id))["status"] in {"planning", "queued"}:
        assert monotonic() < deadline
        sleep(0.01)
    assert state["status"] == "failed" and state["calls"] == 1
    assert state["stages"][0]["receipt"]["reasoning_tokens"] == 222
    report = audit_run(tmp_path, run_id)
    assert report["empty_length_stops"] == 1
    assert report["usage"] == {
        "prompt_tokens": 20,
        "completion_tokens": 222,
        "total_tokens": 242,
    }
    _, export = runs.attachment(run_id, "export")
    assert SECRET.encode() not in export and b"reasoning_content" not in export
    for path in (tmp_path / run_id).iterdir():
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes()


@no_network
@pytest.mark.parametrize(
    "base,options,effort,purpose",
    [
        ("https://api.deepseek.com", {}, "low", "initial"),
        ("https://api.deepseek.com/v1", {}, "low", "continue"),
        (
            CONFIG["base_url"],
            {"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
            "high",
            "repair",
        ),
        ("https://api.deepseek.com/", {"reasoning_effort": "max"}, "max", "tool"),
        (CONFIG["base_url"], {"thinking": {"type": "disabled"}}, None, "retry"),
    ],
)
def test_deepseek_reasoning_matches_frozen_public_settings(
    base, options, effort, purpose
):
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return completion("Ready.")

    settings = GenericConfig(**{**CONFIG, "base_url": base, **options})
    provider = GenericProvider(httpx.MockTransport(handle), config=settings)
    expected = {"thinking": {"type": "enabled" if effort else "disabled"}}
    if effort:
        expected["reasoning_effort"] = effort
    public = provider.public_config()
    assert _reasoning(public) == expected
    public["thinking"]["type"] = "tampered"
    assert _reasoning(provider.public_config()) == expected
    text, receipt = provider.send(
        **TURN, purpose=purpose, prefix="Partial." if purpose == "continue" else ""
    )
    assert text == "Ready." and len(sent) == receipt["request_attempts"] == 1
    assert _reasoning(sent[0]) == expected
    assert "chat_template_kwargs" not in sent[0]
    assert SECRET not in json.dumps([public, sent, receipt])


@no_network
@pytest.mark.parametrize(
    "settings",
    [
        ProviderConfig(**CONFIG),
        GenericConfig(**{**CONFIG, "base_url": HKCHAT_BASE_URL}),
    ],
)
def test_legacy_and_other_gateway_requests_have_no_deepseek_controls(settings):
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return completion("OK")

    provider = GenericProvider(httpx.MockTransport(handle), config=settings)
    assert not _reasoning(provider.public_config())
    provider.send(**TURN)
    assert len(sent) == 1 and not _reasoning(sent[0])


@no_network
@pytest.mark.parametrize(
    "changes",
    [
        {"thinking": {"type": "disabled"}, "reasoning_effort": "low"},
        {"thinking": {"type": "enabled", "extra": "untrusted"}},
        {"thinking": {"type": "other"}},
        {"thinking": True},
        {"reasoning_effort": "medium"},
        {"reasoning_effort": {"value": "high"}},
        {"extra_body": {"model": "override"}},
        {"base_url": HKCHAT_BASE_URL, "reasoning_effort": "low"},
        {"base_url": HKCHAT_BASE_URL, "thinking": {"type": "disabled"}},
    ],
)
def test_invalid_or_misrouted_reasoning_settings_never_dispatch(changes):
    with pytest.raises(ValueError) as exc:
        GenericProvider(
            httpx.MockTransport(lambda _: pytest.fail("Unexpected dispatch.")),
            config=GenericConfig(**{**CONFIG, **changes}),
        )
    assert SECRET not in str(exc.value)


@no_network
@pytest.mark.parametrize(
    "gateway,options",
    [
        (CONFIG["base_url"], {}),
        (CONFIG["base_url"], {"thinking": {"type": "disabled"}}),
        (HKCHAT_BASE_URL, {}),
    ],
)
def test_stage_headroom_reaches_the_wire_without_lengthening_the_visible_reply(
    gateway, options
):
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return completion("OK")

    config = {**CONFIG, "base_url": gateway, **options}
    provider = GenericProvider(
        httpx.MockTransport(handle),
        config=GenericConfig(**{**config, "max_output_tokens": 65536}),
    )
    for stage, normal, extended, visible, long_visible in [
        ("planning", 8192, 9216, 1500, 1500),
        ("work", 12288, 32768, 1500, 4500),
        ("revision", 16384, 40960, 1000, 2000),
        ("synthesis", 24576, 49152, 3000, 6000),
    ]:
        for long_form in (False, True):
            _, receipt = provider.send(**TURN, kind=stage, long_form=long_form)
            payload = sent[-1]
            expected = extended if long_form else normal
            limit = long_visible if long_form else visible
            assert payload["max_tokens"] == receipt["max_output_tokens"] == expected
            assert (
                f"at most {limit} visible tokens" in payload["messages"][0]["content"]
            )
            if gateway != CONFIG["base_url"]:
                assert not _reasoning(payload)
    for bound, expected in [(None, 32768), (16384, 16384), (65536, 65536)]:
        capped = GenericProvider(
            httpx.MockTransport(handle),
            config=GenericConfig(**{**config, "max_output_tokens": bound}),
        )
        _, receipt = capped.send(
            **TURN, kind="synthesis", long_form=True, purpose="continue", prefix="Part"
        )
        assert sent[-1]["max_tokens"] == receipt["max_output_tokens"] == expected


@no_network
def test_stage_budgets_respond_to_complexity_format_and_operator_cap():
    sent = []

    def handle(request):
        sent.append(json.loads(request.content)["max_tokens"])
        return completion("OK")

    settings = GenericConfig(**{**CONFIG, "max_output_tokens": 54000})
    provider = GenericProvider(httpx.MockTransport(handle), config=settings)
    for kind in ("planning", "work", "revision", "synthesis"):
        _, receipt = provider.send(**TURN, kind=kind)
        assert sent[-1] == receipt["max_output_tokens"]
    assert sent[0] < sent[1] < sent[2] < sent[3]
    provider.send(**TURN, kind="synthesis", complexity=4)
    provider.send(**TURN, kind="synthesis", complexity=4, long_form=True)
    provider.send(**TURN, kind="synthesis", long_form=True, purpose="continue")
    assert sent[3] < sent[4] < sent[5] < sent[6] == 54000
    assert settings.max_output_tokens == 54000
    with pytest.raises(ValueError):
        ProviderConfig(**{**CONFIG, "max_output_tokens": 36000})
    for invalid in (
        {"max_output_tokens": 65537},
        {"max_request_bytes": 1048577},
        {"max_context_tokens": 1023},
    ):
        with pytest.raises(ValueError):
            GenericConfig(**{**CONFIG, **invalid})


@no_network
@pytest.mark.parametrize(
    "kind,purpose,long_form,limit",
    [
        ("planning", "initial", False, 1500),
        ("planning", "repair", True, 1500),
        ("work", "tool", False, 1500),
        ("work", "retry", True, 4500),
        ("revision", "repair", False, 1000),
        ("revision", "initial", True, 2000),
        ("synthesis", "initial", False, 3000),
        ("synthesis", "continue", True, 6000),
    ],
)
def test_reply_limit_is_per_call_and_part_of_the_signed_prompt(
    kind, purpose, long_form, limit
):
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return completion("OK")

    provider = GenericProvider(httpx.MockTransport(handle))
    turn = {**TURN, "system": "Stage heading.\nOriginal rules.\nFinal marker."}
    _, receipt = provider.send(
        **turn, kind=kind, purpose=purpose, long_form=long_form, complexity=5
    )
    payload = sent[0]
    assert payload["max_tokens"] == receipt["max_output_tokens"] > limit
    system, history, question = payload["messages"]
    prompt = system["content"]
    assert system["role"] == "system" and prompt.startswith("Stage heading.\n")
    assert prompt.count("Reply limit:") == 1
    assert f"at most {limit} visible tokens" in prompt
    assert prompt.endswith("\nOriginal rules.\nFinal marker.")
    assert receipt["role_prompt_sha256"] == hashlib.sha256(prompt.encode()).hexdigest()
    assert "Reply limit:" not in history["content"]
    assert question["content"] == turn["question"]


@no_network
def test_context_limit_reduces_generation_or_fails_before_sending():
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return completion("OK")

    settings = GenericConfig(
        **{**CONFIG, "max_context_tokens": 2048, "max_output_tokens": 8192}
    )
    provider = GenericProvider(httpx.MockTransport(handle), config=settings)
    _, receipt = provider.send(**TURN, kind="synthesis")
    assert 0 < receipt["max_output_tokens"] == sent[0]["max_tokens"] < 2048
    prompt = sent[0]["messages"][0]["content"]
    assert f"at most {sent[0]['max_tokens']} visible tokens" in prompt
    assert receipt["role_prompt_sha256"] == hashlib.sha256(prompt.encode()).hexdigest()
    assert sent[0]["messages"][-1]["content"] == TURN["question"]
    too_big = {**TURN, "previous": [{**PRIOR, "text": "x" * 2000}]}
    text, receipt = provider.send(**too_big)
    assert len(sent) == 1 and text is None
    assert receipt["error_type"] == "context_too_large"
    assert receipt["request_attempts"] == 0


@no_network
def test_generic_request_limit_preserves_large_history_without_slicing():
    sent = []
    history = [{**PRIOR, "text": "x" * 70000}]

    def handle(request):
        sent.append(json.loads(request.content)["messages"][1]["content"])
        return completion("OK")

    provider = GenericProvider(
        httpx.MockTransport(handle), config=GenericConfig(**CONFIG)
    )
    _, receipt = provider.send(**{**TURN, "previous": history})
    assert receipt["error_type"] is None
    assert json.loads(sent[0].split("\n", 1)[1])["authorized_group_history"] == history


@no_network
@pytest.mark.parametrize(
    "fragment, error",
    [
        ("A complete section and a par", "truncated_reply"),
        ("Echo " + SECRET, "reply_contains_credential"),
        ("Echo " + SECRET.replace("s", r"\u0073"), "reply_contains_credential"),
        ("", "empty_reply"),
        (None, "empty_reply"),
        ("broken\ud800", "invalid_provider_response"),
    ],
)
def test_only_safe_length_fragments_are_available_for_continuation(fragment, error):
    sent = []

    def handle(request):
        sent.append(request.url)
        data = {
            "choices": [{"finish_reason": "length", "message": {"content": fragment}}],
            "usage": {"completion_tokens": 222, "prompt_tokens": 20},
        }
        return httpx.Response(200, content=json.dumps(data).encode())

    provider = GenericProvider(
        httpx.MockTransport(handle), config=GenericConfig(**CONFIG)
    )
    candidate, receipt = provider.send(**TURN)
    assert len(sent) == receipt["request_attempts"] == 1
    assert receipt["error_type"] == error
    assert receipt["outcome"] == "http_response"
    assert receipt["reply_chars"] == 0 and receipt["finish_reason"] == "length"
    assert receipt["usage"]["completion_tokens"] == 222
    assert SECRET not in json.dumps(receipt)
    if error == "truncated_reply":
        assert candidate == fragment and receipt["partial_chars"] == len(fragment)
    else:
        assert candidate is None and receipt["partial_chars"] == 0


@no_network
@pytest.mark.parametrize(
    "error, outcome",
    [
        (httpx.ReadTimeout, "send_unknown"),
        (httpx.WriteError, "send_unknown"),
        (httpx.ConnectTimeout, "connect_not_sent"),
        (httpx.ConnectError, "connect_not_sent"),
    ],
)
def test_transport_errors_never_replay_or_expose_exception_data(error, outcome):
    sent = []

    def handle(request):
        sent.append(request.url)
        raise error(SECRET)

    provider = GenericProvider(
        httpx.MockTransport(handle), config=GenericConfig(**CONFIG)
    )
    text, receipt = provider.send(**TURN, purpose="continue")
    assert text is None and receipt["outcome"] == outcome
    assert len(sent) == receipt["request_attempts"] == 1
    assert SECRET not in json.dumps(receipt)


@no_network
def test_parallel_calls_keep_exact_history_and_settings(monkeypatch):
    monkeypatch.setattr(
        "macp.workspace.midtest_live._windows_key",
        lambda: pytest.fail("A configured gateway must not read the credential store."),
    )
    roles = ["orchestrator", "Studio_1", "design-consultant"]
    wait_for_all = Barrier(len(roles), timeout=5)

    def handle(request):
        wait_for_all.wait()
        assert str(request.url) == CONFIG["base_url"]
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        assert SECRET.encode() not in request.content
        payload = json.loads(request.content)
        assert payload["model"] == "mock-model" and payload["max_tokens"] == 222
        assert payload["stream"] is False and "chat_template_kwargs" not in payload
        prompt, context, original = payload["messages"]
        assert original == {"role": "user", "content": TURN["question"]}
        assert context["role"] == "user"
        assert json.loads(context["content"].split("\n", 1)[1]) == {
            "authorized_group_history": TURN["previous"]
        }
        assert "at most 222 visible tokens" in prompt["content"]
        return completion("Answer from " + prompt["content"].splitlines()[0])

    provider = GenericProvider(
        httpx.MockTransport(handle), config=ProviderConfig(**CONFIG)
    )
    view = provider.public_config()
    assert view == {
        "configured": True,
        "mode": "offline",
        "base_url": "https://api.deepseek.com/v1",
        "model": "mock-model",
        "max_output_tokens": 222,
    }
    view["model"] = "must-not-change-provider"

    def send(role):
        return provider.send(**{**TURN, "role": role, "system": role})

    with ThreadPoolExecutor(max_workers=len(roles)) as workers:
        results = list(workers.map(send, roles))
    assert len({receipt["request_id"] for _, receipt in results}) == len(roles)
    for role, (text, receipt) in zip(roles, results, strict=True):
        assert text == f"Answer from {role}" and receipt["target_role"] == role
        assert (
            receipt["provider"] == "openai-compatible"
            and receipt["model"] == "mock-model"
        )
        assert receipt["history_count"] == 1 and receipt["transport"] == "httpx_mock"
        assert receipt["usage"]["total_tokens"] is None
        assert SECRET not in json.dumps(receipt)


@no_network
@pytest.mark.parametrize(
    "settings, expected",
    [
        ({"base_url": "https://api.deepseek.com.invalid/v1"}, ProviderOriginDenied),
        ({"base_url": "http://api.deepseek.com"}, ValueError),
        ({"base_url": COURSE_BASE_URL}, ProviderOriginDenied),
        ({"base_url": COURSE_BASE_URL + "/"}, ProviderOriginDenied),
        ({"base_url": COURSE_BASE_URL + "/chat/completions"}, ProviderOriginDenied),
        ({"base_url": COURSE_BASE_URL + "?secret=anything"}, ValueError),
        (
            {"base_url": "https://test-new-api.hkchat.app.invalid/v1"},
            ProviderOriginDenied,
        ),
        ({"base_url": HKCHAT_BASE_URL + "/other"}, ProviderOriginDenied),
        ({"base_url": HKCHAT_BASE_URL + "?query=1"}, ValueError),
        ({"base_url": HKCHAT_BASE_URL, "model": "copy-" + SECRET}, ValueError),
        ({"model": "copy-" + SECRET}, ValueError),
    ],
)
def test_config_checks_origins_and_credential_before_dispatch(settings, expected):
    with pytest.raises(expected) as exc:
        GenericProvider(config=ProviderConfig(**{**CONFIG, **settings}))
    assert SECRET not in str(exc.value)


@no_network
@pytest.mark.parametrize(
    "change, expected",
    [
        ({"previous": [PRIOR, PRIOR]}, "invalid_group_history"),
        (
            {"previous": [{**PRIOR, "reply_id": f"reply_{i:032x}"} for i in range(17)]},
            "invalid_group_history",
        ),
        ({"previous": [{**PRIOR, "step_id": "../invalid"}]}, "invalid_group_history"),
        ({"previous": [{**PRIOR, "role": None}]}, "invalid_group_history"),
        ({"previous": [{**PRIOR, "reply_id": "reply_1"}]}, "invalid_group_history"),
        ({"previous": [{**PRIOR, "other": "data"}]}, "invalid_group_history"),
        ({"previous": [{**PRIOR, "text": "   "}]}, "invalid_group_history"),
        ({"previous": [{**PRIOR, "text": "x" * 65536}]}, "request_too_large"),
        ({"system": "\n" * 33000}, "role_prompt_unavailable"),
        ({"system": "x" + "\n" * 33000}, "request_too_large"),
        ({"question": "a" * 16385}, "invalid_current_question"),
        ({"system": SECRET}, "credential_in_input"),
        ({"question": "Access: " + SECRET}, "credential_in_input"),
        ({"previous": [{**PRIOR, "text": SECRET}]}, "credential_in_input"),
    ],
)
def test_invalid_context_is_never_sent(change, expected):
    provider = GenericProvider(
        httpx.MockTransport(lambda _: pytest.fail("Unexpected dispatch.")),
        config=ProviderConfig(**CONFIG),
    )
    text, receipt = provider.send(**{**TURN, **change})
    assert text is None and receipt["request_attempts"] == 0
    assert (
        receipt["error_type"] == expected and receipt["outcome"] == "preflight_not_sent"
    )
    assert SECRET not in json.dumps(receipt)


@no_network
def test_invalid_identifiers_cannot_escape_into_receipts():
    provider = GenericProvider(
        httpx.MockTransport(lambda _: pytest.fail("Unexpected dispatch."))
    )
    for role in (
        "",
        "a" * 65,
        "../outside",
        "a\n",
        1,
        "offline-placeholder-not-a-credential",
    ):
        with pytest.raises(ValueError, match="Invalid target role"):
            provider.send(**{**TURN, "role": role})


@no_network
@pytest.mark.parametrize(
    "key, code",
    [(None, "missing_hkgai_api_key"), ("has spaces", "invalid_hkgai_api_key")],
)
def test_unconfigured_preset_does_not_attempt_dispatch(monkeypatch, key, code):
    monkeypatch.setattr(
        "macp.workspace.midtest_live._windows_key",
        lambda: pytest.fail("Never reuse old Windows credentials."),
    )
    monkeypatch.setenv("HKGAI_API_KEY", SECRET)
    if key is None:
        monkeypatch.delenv("HKCHAT_API_KEY", raising=False)
    else:
        monkeypatch.setenv("HKCHAT_API_KEY", key)
    provider = GenericProvider()
    assert not provider.public_config()["configured"]
    assert provider.public_config()["base_url"] == HKCHAT_BASE_URL
    text, receipt = provider.send(**TURN)
    assert (
        text is None
        and receipt["request_attempts"] == 0
        and receipt["error_type"] == code
    )


@no_network
def test_preset_snapshot_and_reply_guard(monkeypatch):
    calls = []

    async def handle(_transport, request):
        calls.append(request.url)
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        payload = json.loads(request.content)
        assert payload["model"] == HKCHAT_MODEL
        assert _reasoning(payload) == {"thinking": {"type": "disabled"}}
        assert "chat_template_kwargs" not in payload
        return completion("Echo: " + SECRET)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    monkeypatch.setenv("HKGAI_API_KEY", "unrelated-legacy-credential")
    monkeypatch.setenv("HKCHAT_API_KEY", SECRET)
    provider = GenericProvider()
    monkeypatch.setenv("HKCHAT_API_KEY", "different-synthetic-key")
    text, receipt = provider.send(**TURN)
    assert calls == [httpx.URL("https://test-new-api.hkchat.app/v1/chat/completions")]
    assert text is None and receipt["error_type"] == "reply_contains_credential"
    assert receipt["reply_chars"] == 0 and receipt["request_attempts"] == 1
    assert SECRET not in json.dumps([provider.public_config(), receipt])


@no_network
def test_redirect_not_followed_and_no_provider_error_body_retained():
    calls = []

    def handle(request):
        calls.append(str(request.url))
        return httpx.Response(
            307, headers={"Location": HKCHAT_BASE_URL}, json={"error": SECRET}
        )

    provider = GenericProvider(
        httpx.MockTransport(handle), config=ProviderConfig(**CONFIG)
    )
    text, receipt = provider.send(**TURN)
    assert text is None and receipt["error_type"] == "provider_redirect"
    assert calls == [CONFIG["base_url"]] and SECRET not in json.dumps(receipt)


SETTINGS = "/api/provider-config"
CSRF = {"X-MACP-CSRF": "workspace-v1"}
OTHER = {
    "api_key": "second-synthetic-provider-credential",
    "base_url": HKCHAT_BASE_URL,
    "model": HKCHAT_MODEL,
    "max_output_tokens": 710,
}


@contextmanager
def loopback(root, handle):
    """Exercise actual local HTTP handlers, but only a mock model transport."""
    runs = LiveGenericRuns(root, transport=httpx.MockTransport(handle))
    with LiveGenericServer(runs, port=0) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        try:
            with httpx.Client(base_url=origin, trust_env=False, timeout=4) as client:
                yield client, {"Origin": origin}
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_provider_http_rejects_cross_site_and_invalid_writes(tmp_path):
    calls = []
    with loopback(tmp_path, calls.append) as (client, same_origin):
        headers = {**same_origin, **CSRF}
        initial = client.post(SETTINGS, json=CONFIG, headers=headers)
        assert initial.status_code == 200 and SECRET not in initial.text
        saved = initial.json()
        assert saved["configured"] and saved["model"] == CONFIG["model"]
        for head, settings, code in (
            (CSRF, OTHER, 403),
            ({**CSRF, "Origin": "https://other.invalid"}, OTHER, 403),
            (same_origin, OTHER, 403),
            ({**same_origin, "X-MACP-CSRF": "invalid"}, OTHER, 403),
            (headers, {**OTHER, "base_url": "https://gateway.invalid"}, 403),
            (headers, {**OTHER, "base_url": COURSE_BASE_URL}, 403),
            (headers, {**OTHER, "model": "echo-" + OTHER["api_key"]}, 400),
            (headers, {**OTHER, "max_output_tokens": 0}, 400),
        ):
            result = client.post(SETTINGS, headers=head, json=settings)
            assert result.status_code == code
            assert SECRET not in result.text and OTHER["api_key"] not in result.text
            assert client.get(SETTINGS).json() == saved
        assert not calls and not list(tmp_path.iterdir())


def test_deepseek_preview_keeps_reasoning_when_same_gateway_is_reconfigured(tmp_path):
    enabled = {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}
    disabled = {"thinking": {"type": "disabled"}}
    plan = {
        "intent": "Write a title.",
        "deliverable": "Text",
        "acceptance": ["One title."],
        "roles": [{"id": "writer", "name": "Writer", "responsibility": "Write."}],
        "steps": [{"id": "draft", "role": "writer", "task": "Draft a title."}],
    }
    responses = [
        json.dumps(plan),
        '{"text":"Spring"}',
        "@@FILE title.txt\nSpring\n@@END",
    ]
    sent = []

    def handle(request):
        sent.append(_reasoning(json.loads(request.content)))
        return completion(responses[(len(sent) - 1) % len(responses)])

    def wait(route, status):
        deadline = monotonic() + 6
        while monotonic() < deadline:
            state = client.get(route).json()
            assert state["status"] not in {"failed", "blocked"}, state["issue"]
            if state["status"] == status:
                return _reasoning(state["provider"])
            sleep(0.01)
        pytest.fail(f"Run did not reach {status}")

    with loopback(tmp_path, handle) as (client, origin):
        headers = {**origin, **CSRF}
        saved = client.post(SETTINGS, headers=headers, json={**CONFIG, **enabled})
        assert saved.status_code == 200 and _reasoning(saved.json()) == enabled
        rejected = client.post(
            SETTINGS, headers=headers, json={**CONFIG, **enabled, **disabled}
        )
        assert rejected.status_code == 400 and SECRET not in rejected.text
        assert client.get(SETTINGS).json() == saved.json() and not sent
        first = {"run_id": uuid4().hex, "question": "First title", "preview": True}
        route = "/api/runs/" + first["run_id"]
        assert client.post("/api/runs", headers=origin, json=first).status_code == 202
        assert wait(route, "awaiting_confirmation") == enabled
        updated = client.post(SETTINGS, headers=headers, json={**CONFIG, **disabled})
        assert updated.status_code == 200 and _reasoning(updated.json()) == disabled
        assert sent == [enabled]
        assert (
            client.post(route + "/confirm", headers=origin, json={}).status_code == 202
        )
        assert wait(route, "succeeded") == enabled
        second = {"run_id": uuid4().hex, "question": "Next title"}
        assert client.post("/api/runs", headers=origin, json=second).status_code == 202
        assert wait("/api/runs/" + second["run_id"], "succeeded") == disabled
    assert sent == [enabled] * 3 + [disabled] * 3


def test_provider_change_after_preview_affects_only_next_run(tmp_path):
    plan = {
        "intent": "Write a brief.",
        "deliverable": "Markdown",
        "acceptance": ["Include a headline."],
        "roles": [{"id": "author", "name": "Author", "responsibility": "Write."}],
        "steps": [{"id": "compose", "role": "author", "task": "Compose a headline."}],
    }
    responses = [
        json.dumps(plan),
        '{"text":"First draft."}',
        "@@FILE answer.md\n# Headline\n@@END",
    ]
    calls = []

    def handle(request):
        payload = json.loads(request.content)
        expected = CONFIG if len(calls) < 3 else OTHER
        assert request.headers["authorization"] == "Bearer " + expected["api_key"]
        assert all(
            c["api_key"].encode() not in request.content for c in (CONFIG, OTHER)
        )
        calls.append(
            (
                str(request.url),
                payload["model"],
                payload["max_tokens"],
                payload["messages"][-1]["content"],
            )
        )
        return completion(responses[(len(calls) - 1) % 3])

    def await_status(route, expected):
        deadline = monotonic() + 6
        while monotonic() < deadline:
            state = client.get(route).json()
            assert state["status"] not in {"failed", "blocked"}, state["issue"]
            if state["status"] == expected:
                return
            sleep(0.01)
        pytest.fail(f"Run did not reach {expected}")

    with loopback(tmp_path, handle) as (client, origin):
        headers = {**origin, **CSRF}
        first = {"run_id": uuid4().hex, "question": "First assignment", "preview": True}
        second = {"run_id": uuid4().hex, "question": "Next assignment"}
        route = "/api/runs/" + first["run_id"]
        assert client.post(SETTINGS, headers=headers, json=CONFIG).status_code == 200
        assert client.post("/api/runs", headers=origin, json=first).status_code == 202
        await_status(route, "awaiting_confirmation")
        assert client.post(SETTINGS, headers=headers, json=OTHER).status_code == 200
        assert client.post(route + "/confirm", json={}).status_code == 403
        assert len(calls) == 1
        assert (
            client.post(route + "/confirm", headers=origin, json={}).status_code == 202
        )
        await_status(route, "succeeded")
        assert client.post("/api/runs", headers=origin, json=second).status_code == 202
        await_status("/api/runs/" + second["run_id"], "succeeded")
    assert calls == (
        [
            (
                CONFIG["base_url"],
                CONFIG["model"],
                CONFIG["max_output_tokens"],
                first["question"],
            )
        ]
        * 3
        + [
            (
                HKCHAT_BASE_URL + "/chat/completions",
                HKCHAT_MODEL,
                OTHER["max_output_tokens"],
                second["question"],
            )
        ]
        * 3
    )
    for path in tmp_path.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert all(c["api_key"].encode() not in data for c in (CONFIG, OTHER))


@no_network
@pytest.mark.parametrize("explicit", [True, False])
def test_hkchat_continuation_quotes_exact_fragment_with_utf8_position(explicit):
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return completion("Ready.")

    options = {"thinking": {"type": "disabled"}}
    config = GenericConfig(
        **{
            **CONFIG,
            "base_url": HKCHAT_BASE_URL,
            "model": HKCHAT_MODEL,
            **(options if explicit else {}),
        }
    )
    provider = GenericProvider(httpx.MockTransport(handle), config=config)
    prefix = '@@WORK\n"Café"\npartial '
    provider.send(**TURN, purpose="continue", prefix=prefix)
    assert _reasoning(provider.public_config()) == _reasoning(sent[0]) == options
    assert "chat_template_kwargs" not in sent[0]
    saved, request = sent[0]["messages"][-2:]
    assert saved["role"] == "user"
    assert json.loads(saved["content"].split("\n", 1)[1]) == {"prefix": prefix}
    assert request["content"].endswith(f"@@CONTINUE {len(prefix.encode('utf-8'))}")
