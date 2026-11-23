"""Exercise the live wiring at its HTTP boundary without sending a provider request."""
import json
from zipfile import ZipFile

import httpx
import pytest

from macp.workspace.midtest_b_adapter import COURSE_MODEL
from macp.workspace.midtest_contract import ROLES
from macp.workspace.midtest_host import MidTestHost
from macp.workspace.midtest_live import live_adapter
from tests.macp.integration.test_midtest_b_host import denied, group, question
from tests.macp.integration.test_midtest_host import api


def role_archive(tmp_path, roles=ROLES):
    path = tmp_path / "course.zip"
    with ZipFile(path, "w") as archive:
        blocks = [f"## Test ({role})\n\n\x60\x60\x60text\nPrompt for {role}\n\x60\x60\x60\n" for role in roles]
        archive.writestr("scenario_1_software_engineering 2/01_role_initialization.md", "\n".join(blocks))
    return path


@pytest.mark.parametrize("status", [200, 401, 302, None])
def test_authenticated_live_turn_and_durable_replay(tmp_path, monkeypatch, week02_no_network, status):
    monkeypatch.setenv("HKGAI_API_KEY", "synthetic-only")
    monkeypatch.setattr("macp.workspace.midtest_live._windows_key", lambda: pytest.fail("Unexpected vault access"))
    monkeypatch.setenv("HKGAI_BASE_URL", "https://wrong.invalid")
    adapter = live_adapter(role_archive(tmp_path), 256)
    seen = []

    async def handle(_transport, request):
        seen.append(str(request.url))
        assert str(request.url) == "https://api1.hkgai.net/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer synthetic-only"
        payload = json.loads(request.content)
        assert (payload["model"], payload["max_tokens"], payload["messages"][0]) == (
            COURSE_MODEL, 256, {"role":"system", "content":"Prompt for lead"}
        )
        if status is None:
            raise httpx.ReadTimeout("Simulated timeout", request=request)
        return httpx.Response(status, headers={"location":"https://wrong.invalid"},
                              json={"choices":[{"finish_reason":"stop","message":{"content":"Received."}}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    state = tmp_path / "live"
    with MidTestHost(state, adapter=adapter) as host:
        call = api(host)
        gid = group(call, members=("member",))["group_id"]
        ask = question(gid, "first")
        denied(403, lambda: call("outsider","questions",body=ask))
        assert not seen
        result = call("owner","questions",body=ask)
        r = result["receipt"]
        assert result["provider"] == "hkgai" and r["transport"] == "https"
        assert r["http_status"] == status and r["request_attempts"] == 1
        assert (result["reply"] is not None) == (status == 200)
        assert result["hkgai"] == ("not_verified" if status is None else "http_response")
        if status == 200:
            assert result["reply"]["hkgai"] == "http_response" and len(result["artifacts"]) == 1
    with MidTestHost(state, adapter=adapter) as host:
        call = api(host)
        if status is None:
            denied(409, lambda: call("owner","questions",body=ask))
        else:
            assert call("owner","questions",body=ask) == result
        assert call("member","receipts",group_id=gid)["receipts"][0]["receipt"] == r
        denied(403, lambda: call("outsider","receipts",group_id=gid))
    assert len(seen) == 1
    with pytest.raises(ValueError, match="same live or offline mode"):
        MidTestHost(state)


@pytest.mark.parametrize(
    ("failure", "outcome", "sent", "code"),
    [
        (httpx.ConnectError, "connect_not_sent", False, "provider_connect_error"),
        (httpx.ConnectTimeout, "connect_not_sent", False, "provider_connect_timeout"),
        (httpx.WriteTimeout, "send_unknown", None, "provider_timeout"),
    ],
)
def test_live_connection_receipt_sets_durable_recovery_boundary(
    tmp_path, monkeypatch, week02_no_network, failure, outcome, sent, code,
):
    monkeypatch.setenv("HKGAI_API_KEY", "synthetic-only")
    adapter = live_adapter(role_archive(tmp_path), 128)
    hits = []

    async def handle(_transport, request):
        limits = request.extensions["timeout"]
        assert 0 < limits["connect"] < limits["read"]
        hits.append(request.url)
        if len(hits) == 1:
            raise failure("Synthetic private transport detail", request=request)
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": "Connection recovered."}}],
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    state = tmp_path / "live-recovery"
    with MidTestHost(state, adapter=adapter) as host:
        call = api(host)
        gid = group(call, members=("member",))["group_id"]
        cmd = question(gid, "first")
        result = call("owner", "questions", body=cmd)
        receipt = result["receipt"]
        assert (receipt["outcome"], receipt["request_sent"], receipt["error_type"]) == (outcome, sent, code)
        assert receipt["request_attempts"] == 1 and receipt["http_status"] is None
        assert all(value is None for value in receipt["usage"].values())
        assert result["hkgai"] == ("not_run" if sent is False else "not_verified")
        assert result["reply"] is None and result["artifacts"] == []
        assert len(hits) == 1

    with MidTestHost(state, adapter=adapter) as host:
        call = api(host)
        saved = call("member", "receipts", group_id=gid)["receipts"]
        assert len(saved) == 1 and saved[0]["receipt"] == receipt
        assert "Synthetic private transport detail" not in json.dumps((saved, result))
        fresh_cmd = question(gid, "second")
        if sent is False:
            assert call("owner", "questions", body=cmd) == result
            assert len(hits) == 1
            recovered = call("member", "questions", body=fresh_cmd)
            assert recovered["receipt"]["outcome"] == "publishable_text"
            assert recovered["reply"]["text"] == "Connection recovered."
            assert len(hits) == 2
        else:
            assert denied(409, lambda: call("owner", "questions", body=cmd)) == "adapter_outcome_unknown_no_replay"
            assert denied(409, lambda: call("member", "questions", body=fresh_cmd)) == "group_turn_unresolved"
            assert len(hits) == 1


def test_live_credentials_and_prompts_are_explicit(tmp_path, monkeypatch):
    archive = role_archive(tmp_path)
    monkeypatch.delenv("HKGAI_API_KEY", raising=False)
    monkeypatch.setattr("macp.workspace.midtest_live._windows_key", lambda: None)
    with pytest.raises(ValueError, match="HKGAI_API_KEY"):
        live_adapter(archive, None)
    monkeypatch.setattr("macp.workspace.midtest_live._windows_key", lambda: "synthetic-only")
    state = tmp_path / "offline"
    with MidTestHost(state):
        pass
    adapter = live_adapter(archive, None)
    with pytest.raises(ValueError, match="same live or offline mode"):
        MidTestHost(state, adapter=adapter)
    with pytest.raises(ValueError, match="define"):
        live_adapter(role_archive(tmp_path, ("dev",)), None)
