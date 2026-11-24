"""Verify native course role identity through the authenticated HKGAI boundary."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from macp.workspace.midtest_b_adapter import (
    COURSE_MODEL,
    GroupHistoryEntry,
    LiveSoftwareGroupClient,
)
from macp.workspace.midtest_b_bridge import LiveBGroupAdapter
from macp.workspace.midtest_host import MidTestHost
from macp.workspace.midtest_roles import FUND_ROLES, NEWSROOM_ROLES, ROLES
from tests.macp.integration.test_midtest_b_host import (
    denied,
    group,
    model_response,
    question,
)
from tests.macp.integration.test_midtest_host import api


@pytest.mark.parametrize(
    ("roles", "other_role", "enable_thinking"),
    [(NEWSROOM_ROLES, "fund_manager", False), (FUND_ROLES, "chief_editor", None)],
)
def test_exact_native_role_on_wire_in_history_and_receipts(
    tmp_path, monkeypatch, week02_no_network, roles, other_role, enable_thinking,
):
    prompts = {role: f"Official role fixture for {role}" for role in roles}
    adapter = LiveBGroupAdapter(prompts, "synthetic-only", 256, enable_thinking=enable_thinking)
    wire = []

    async def handle(_transport, request):
        assert str(request.url) == "https://api1.hkgai.net/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer synthetic-only"
        payload = json.loads(request.content)
        assert payload["model"] == COURSE_MODEL
        assert payload["stream"] is False
        assert payload["max_tokens"] == 256
        if enable_thinking is None:
            assert "chat_template_kwargs" not in payload
        else:
            assert payload["chat_template_kwargs"] == {"enable_thinking": False}
        wire.append(payload["messages"])
        return model_response(f"Reply {len(wire)}")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    state = tmp_path / "live"
    lead, peer, *_ = roles
    with MidTestHost(state, adapter=adapter, roles=roles) as host:
        call = api(host)
        team = group(call, members=("member",))
        gid = team["group_id"]
        assert tuple(team["roles"]) == roles
        assert len(set(team["roles"].values())) == 4
        assert denied(400, lambda: call(
            "owner", "questions", body=question(gid, "first", other_role),
        )) == "invalid_request"
        assert denied(409, lambda: call(
            "owner", "questions", body=question(gid, "first", peer),
        )) == "first_question_requires_group_lead"
        denied(403, lambda: call("outsider", "questions", body=question(gid, "first", lead)))
        assert not wire

        cmd = question(gid, "first", lead, "First team task")
        first = call("owner", "questions", body=cmd)
        second = call("member", "questions", body=question(gid, "next", peer, "Second team task"))
        for result, role in ((first, lead), (second, peer)):
            assert result["provider"] == "hkgai"
            assert result["input"]["role"] == result["reply"]["role"] == result["receipt"]["target_role"] == role
            assert result["reply"]["author_id"] == team["roles"][role]
            assert result["receipt"]["outcome"] == "publishable_text"
        assert wire[0] == [{"role": "system", "content": prompts[lead]},
                           {"role": "user", "content": "First team task"}]
        assert wire[1][0] == {"role": "system", "content": prompts[peer]}
        assert json.loads(wire[1][1]["content"].split("\n", 1)[1])["authorized_group_history"] == [
            {"author": "user", "content": "First team task"},
            {"author": lead, "content": "Reply 1"},
        ]

        other_gid = group(call, key="another-team")["group_id"]
        assert denied(403, lambda: call("owner", "answers", body={
            "group_id": other_gid, "reply_to": first["reply"]["message_id"],
            "text": "Cross group answer", "idempotency_key": "cross-group",
        })) == "group_scope_denied"
        denied(403, lambda: call("member", "history", group_id=other_gid))
        denied(403, lambda: call("member", "receipts", group_id=other_gid))
        assert call("owner", "receipts", group_id=other_gid)["receipts"] == []
        call("owner", "questions", body=question(other_gid, "isolated", lead, "Isolated team task"))
        assert len(wire[2]) == 2  # No prior messages or artifact refs from the first group.

    with pytest.raises(ValueError, match="same course roster"):
        MidTestHost(state, adapter=adapter)
    with MidTestHost(state, adapter=adapter, roles=roles) as host:
        call = api(host)
        assert call("member", "group", group_id=gid) == team
        assert call("owner", "questions", body=cmd) == first
        assert [row["receipt"]["target_role"] for row in call(
            "member", "receipts", group_id=gid,
        )["receipts"]] == [lead, peer]
        assert [msg["role"] for msg in call("member", "history", group_id=gid)["messages"]] == [
            lead, lead, peer, peer,
        ]
    assert len(wire) == 3


def test_foreign_role_author_rejected_before_transport(week02_no_network):
    client = LiveSoftwareGroupClient({"chief_editor": "Newsroom prompt"}, "synthetic-only", 256)
    result = asyncio.run(client.reply_once(
        target_role="chief_editor",
        current_question="Newsroom task",
        authorized_history=(GroupHistoryEntry("fund_manager", "Different roster"),),
        artifact_refs=(),
    ))
    assert result.receipt.error_type == "invalid_group_history"
    assert result.receipt.request_attempts == 0


def test_legacy_state_reopens_only_with_software_roster(tmp_path):
    state = tmp_path / "legacy"
    with MidTestHost(state) as host:
        team = group(api(host))
        host.db.execute("DROP TABLE mt_course_roster")  # Recreate the original DB shape in scratch state.
    with pytest.raises(ValueError, match="same course roster"):
        MidTestHost(state, roles=NEWSROOM_ROLES)
    with MidTestHost(state) as host:
        call = api(host)
        assert tuple(team["roles"]) == ROLES
        assert call("owner", "group", group_id=team["group_id"]) == team
        assert denied(409, lambda: call(
            "owner", "questions", body=question(team["group_id"], "first", "dev"),
        )) == "first_question_requires_lead"


@pytest.mark.parametrize("roles", [NEWSROOM_ROLES[::-1], ("lead", "reporter", "qa", "release")])
def test_constructor_rejects_an_unknown_ordered_roster_before_writes(tmp_path, roles):
    state = tmp_path / "invalid"
    with pytest.raises(ValueError, match="exact supported"):
        MidTestHost(state, roles=roles)
    assert not state.exists()
