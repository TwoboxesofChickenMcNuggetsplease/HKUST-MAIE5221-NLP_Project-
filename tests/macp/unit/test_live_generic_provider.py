"""Run-local model selection, bounded wire context and safe evidence."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest

from macp.workspace.live_generic import LiveGenericRuns
from macp.workspace.live_generic_hkgai import HKCHAT_BASE_URL, GenericProvider
from macp.workspace.midtest_b_adapter import COURSE_BASE_URL
from macp.workspace.midtest_b_receipt import COURSE_MODEL
from macp.workspace.midtest_provider import ProviderConfig, ProviderOriginDenied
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
        return completion("Answer from " + prompt["content"])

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
        assert payload["model"] == "t2_hkgai-v3_fp8_1m_e7"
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
            307, headers={"Location": COURSE_BASE_URL}, json={"error": SECRET}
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
    "base_url": COURSE_BASE_URL,
    "model": COURSE_MODEL,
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
            (headers, {**OTHER, "model": "echo-" + OTHER["api_key"]}, 400),
            (headers, {**OTHER, "max_output_tokens": 0}, 400),
        ):
            result = client.post(SETTINGS, headers=head, json=settings)
            assert result.status_code == code
            assert SECRET not in result.text and OTHER["api_key"] not in result.text
            assert client.get(SETTINGS).json() == saved
        assert not calls and not list(tmp_path.iterdir())


@pytest.mark.parametrize("gateway", [HKCHAT_BASE_URL, COURSE_BASE_URL])
def test_provider_change_after_preview_affects_only_next_run(tmp_path, gateway):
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
        assert (
            client.post(
                SETTINGS, headers=headers, json={**OTHER, "base_url": gateway}
            ).status_code
            == 200
        )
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
                gateway + "/chat/completions",
                COURSE_MODEL,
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
