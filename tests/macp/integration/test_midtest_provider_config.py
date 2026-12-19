"""Authenticated provider configuration without an external provider or real key."""

import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.client import HTTPConnection

import httpx
import pytest

from macp.workspace.midtest import MidTestHTTPServer, main
from macp.workspace.midtest_host import PREFIX, MidTestHost
from macp.workspace.midtest_live import configurable_adapter
from macp.workspace.service import CSRF_HEADER_VALUE, read_member_tokens
from tests.macp.integration.test_midtest_b_host import denied, group, question
from tests.macp.integration.test_midtest_hkgai import role_archive
from tests.macp.integration.test_midtest_host import api

ROUTE = "provider-config"
COURSE_BASE = "https://api1.hkgai.net/v1"
DEEPSEEK_ORIGIN = "https://api.deepseek.com"
EXAMPLE_ORIGIN = "https://gateway.example"
FIRST_KEY = "synthetic-provider-credential-first"
SECOND_KEY = "synthetic-provider-credential-second"
EMPTY = {"configured": False, "base_url": None, "model": None, "max_output_tokens": 256}
FIRST = {"base_url": COURSE_BASE, "model": "mock-course-model", "api_key": FIRST_KEY}


@pytest.fixture
def provider_archive(tmp_path, monkeypatch):
    def unexpected_vault_access():
        pytest.fail("Configurable mode must not read the operator vault.")

    monkeypatch.setattr("macp.workspace.midtest_live._windows_key", unexpected_vault_access)
    return role_archive(tmp_path)


@pytest.mark.parametrize("deepseek_base", [DEEPSEEK_ORIGIN, DEEPSEEK_ORIGIN + "/v1"])
def test_provider_configuration_applies_to_next_turn_and_never_persists_key(
    tmp_path, monkeypatch, week02_no_network, provider_archive, deepseek_base,
):
    seen = []
    second_endpoint = f"{deepseek_base}/chat/completions"

    async def handle(_transport, request):
        payload = json.loads(request.content)
        seen.append((str(request.url), payload["model"], payload["max_tokens"]))
        expected_key = FIRST_KEY if len(seen) == 1 else SECOND_KEY
        assert request.headers["authorization"] == "Bearer " + expected_key
        assert all(key.encode() not in request.content for key in (FIRST_KEY, SECOND_KEY))
        assert payload["messages"][0] == {"role": "system", "content": "Prompt for lead"}
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": "Ready."}}]},
        )

    def new_adapter():
        return configurable_adapter(provider_archive, 256)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    state = tmp_path / "configured"
    with MidTestHost(state, adapter=new_adapter()) as host:
        call = api(host)
        assert call("owner", ROUTE) == EMPTY
        gid = group(call, members=("member",))["group_id"]
        first = question(gid, "first", text="Synthetic first question.")
        assert denied(503, lambda: call("owner", "questions", body=first)) == "provider_not_configured"
        assert call("owner", "history", group_id=gid)["messages"] == []
        assert call("owner", "receipts", group_id=gid)["receipts"] == []

        initial_view = {"configured": True, "base_url": COURSE_BASE, "model": FIRST["model"],
                        "max_output_tokens": 256}
        assert call("owner", ROUTE, body=FIRST) == initial_view
        assert call("owner", ROUTE) == initial_view
        # Supplying replacement values without an explicit key must leave the old configuration intact.
        assert denied(400, lambda: call("owner", ROUTE, body={
            "base_url": second_endpoint, "model": "should-not-be-applied",
        })) == "invalid_request"
        assert call("owner", ROUTE) == initial_view and not seen

        first_result = call("owner", "questions", body=first)
        assert first_result["provider"] == "openai-compatible"
        assert first_result["reply"]["text"] == "Ready."
        assert first_result["receipt"]["provider"] == "openai-compatible"
        assert first_result["receipt"]["model"] == FIRST["model"]
        assert first_result["receipt"]["http_status"] == 200

        second = {"base_url": second_endpoint, "model": "deepseek-chat", "api_key": SECOND_KEY,
                  "max_output_tokens": 512}
        view = call("owner", ROUTE, body=second)
        assert set(view) == set(EMPTY) and view["model"] == second["model"]
        assert view["base_url"] == deepseek_base
        assert view["max_output_tokens"] == 512 and call("owner", ROUTE) == view
        assert call("owner", "questions", body=first) == first_result
        assert len(seen) == 1
        next_result = call("member", "questions", body=question(gid, "second"))
        assert next_result["receipt"]["model"] == second["model"]
        assert seen == [
            (COURSE_BASE + "/chat/completions", FIRST["model"], 256),
            (second_endpoint, second["model"], 512),
        ]

    with MidTestHost(state, adapter=new_adapter()) as host:
        call = api(host)
        assert call("owner", ROUTE) == EMPTY
        assert call("owner", "questions", body=first) == first_result
        assert denied(503, lambda: call("owner", "questions", body=question(gid, "third"))) == (
            "provider_not_configured"
        )
        stored = call("member", "receipts", group_id=gid)["receipts"]
        assert [record["receipt"]["model"] for record in stored] == [FIRST["model"], second["model"]]
        assert len(seen) == 2
    for path in state.iterdir():
        if path.is_file():
            assert all(key.encode() not in path.read_bytes() for key in (FIRST_KEY, SECOND_KEY))


def test_provider_configuration_access_and_validation(tmp_path, week02_no_network, provider_archive):
    adapter = configurable_adapter(provider_archive, 256)
    with MidTestHost(tmp_path / "live", adapter=adapter) as host:
        call = api(host)
        for body in (None, FIRST):
            assert denied(401, partial(call, "anonymous", ROUTE, body=body)) == "authentication_required"
            for user in ("member", "outsider"):
                assert denied(403, partial(call, user, ROUTE, body=body)) == "scope_denied"
        for invalid in (
            {"base_url": "http://api1.hkgai.net/v1"},
            {"base_url": "https://synthetic:secret@api1.hkgai.net/v1"},
            {"base_url": COURSE_BASE + "?token=synthetic"},
            {"base_url": "https://127.0.0.1/v1"},
            {"base_url": "https://api1.hkgai.net/chat/completions"},
            {"base_url": DEEPSEEK_ORIGIN + "/other/chat/completions"},
            {"model": ""},
            {"model": "model/" + FIRST_KEY},
            {"base_url": COURSE_BASE + "/access-" + FIRST_KEY},
            {"api_key": "has whitespace"},
            {"max_output_tokens": 0},
            {"unexpected": "field"},
        ):
            assert denied(400, partial(call, "owner", ROUTE, body={**FIRST, **invalid})) == "invalid_request"
        for base_url in (
            EXAMPLE_ORIGIN + "/v1",
            "https://api.deepseek.com.example/v1",
            "https://api.deepseek.com:8443/v1",
        ):
            assert denied(403, partial(call, "owner", ROUTE, body={**FIRST, "base_url": base_url})) == (
                "provider_origin_denied"
            )
        assert call("owner", ROUTE) == EMPTY

    with MidTestHost(tmp_path / "offline") as host:
        call = api(host)
        for body in (None, FIRST):
            assert denied(409, partial(call, "owner", ROUTE, body=body)) == "provider_configuration_disabled"


def test_cli_cannot_approve_another_gateway(provider_archive):
    with pytest.raises(SystemExit) as error:
        main(["serve", "--provider", "openai-compatible", "--course-archive", str(provider_archive),
              "--allow-provider-origin", EXAMPLE_ORIGIN])
    assert error.value.code == 2


def test_provider_reply_cannot_publish_the_configured_credential(
    tmp_path, monkeypatch, week02_no_network, provider_archive,
):
    async def handle(_transport, _request):
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "stop", "message": {"content": "Echo: " + FIRST_KEY},
        }]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    state = tmp_path / "state"
    with MidTestHost(state, adapter=configurable_adapter(provider_archive, 256)) as host:
        call = api(host)
        call("owner", ROUTE, body=FIRST)
        gid = group(call)["group_id"]
        result = call("owner", "questions", body=question(gid, "test"))
        assert result["reply"] is None and result["artifacts"] == []
        assert result["receipt"]["error_type"] == "reply_contains_credential"
        assert result["receipt"]["http_status"] == 200
        assert FIRST_KEY not in json.dumps(call("owner", "history", group_id=gid))
    assert FIRST_KEY.encode() not in (state / "midtest.sqlite3").read_bytes()


def test_short_placeholder_key_does_not_suppress_a_normal_reply(
    tmp_path, monkeypatch, week02_no_network, provider_archive,
):
    async def handle(_transport, _request):
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "stop", "message": {"content": "Ready."},
        }]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    with MidTestHost(tmp_path / "state", adapter=configurable_adapter(provider_archive, 256)) as host:
        call = api(host)
        call("owner", ROUTE, body={**FIRST, "api_key": "a"})
        gid = group(call)["group_id"]
        assert call("owner", "questions", body=question(gid, "test"))["reply"]["text"] == "Ready."


def test_provider_configuration_http_requires_authenticated_same_origin_mutation(
    tmp_path, provider_archive,
):
    adapter = configurable_adapter(provider_archive, 256)
    with (
        MidTestHost(tmp_path / "state", adapter=adapter) as host,
        MidTestHTTPServer(host, 0) as server,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        server.timeout = 5
        token = read_member_tokens(host.token_file)["tokens"]["owner"]
        headers = {"Authorization": "Bearer " + token, "Origin": server.origin}
        post_headers = {**headers, "Content-Type": "application/json"}

        def exchange(method, request_headers, body):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                conn.request(method, PREFIX + ROUTE, headers=request_headers, body=body)
                response = conn.getresponse()
                return response.status, dict(response.getheaders()), json.load(response)
            finally:
                conn.close()

        def request(method, request_headers, body=None):
            raw = json.dumps(body).encode() if body is not None else None
            result = pool.submit(exchange, method, request_headers, raw)
            server.handle_request()  # Keep SQLite on the thread that opened it.
            status, response_headers, response = result.result(timeout=8)
            assert response_headers["Cache-Control"] == "no-store"
            assert "Access-Control-Allow-Origin" not in response_headers
            assert FIRST_KEY not in json.dumps(response)
            return status, response.get("data", response.get("error"))

        assert request("GET", {"Origin": server.origin}) == (401, "authentication_required")
        assert request("POST", post_headers, FIRST) == (403, "csrf_header_required")
        authorized = {**post_headers, "X-MACP-CSRF": CSRF_HEADER_VALUE}
        assert request("POST", {**authorized, "Origin": EXAMPLE_ORIGIN}, FIRST) == (403, "origin_denied")
        assert request("GET", headers) == (200, EMPTY)
        status, view = request("POST", authorized, FIRST)
        assert status == 200 and view == {**EMPTY, "configured": True, "base_url": COURSE_BASE,
                                         "model": FIRST["model"]}
        assert request("GET", headers) == (200, view)
