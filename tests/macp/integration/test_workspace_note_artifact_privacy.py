"""A note-bearing Coder cannot declassify its own output into a Reviewer payload."""

from __future__ import annotations

import json
import secrets

import pytest

from macp.adapters.fake import FakeProvider
from macp.contracts.domain import AclEntry
from macp.runtime.coder_proposals import read_patch
from macp.runtime.evidence import CheckOrigin
from macp.runtime.fixture_catalog import scripted_fixture
from macp.workspace import fixture_host
from macp.workspace.driver import ScriptedCoderProvider
from tests.macp.integration.test_fixture_host import BoundaryDouble, submit
from tests.macp.integration.test_workspace_host_notes import note


@pytest.mark.parametrize(
    "case",
    ["public-pinned", "coder-inserts-own-note", "old-permissive-acl", "pinned-rework"],
)
def test_only_public_pinned_patch_can_leave_a_note_bearing_coder(
    tmp_path, monkeypatch, week02_no_network, case
):
    inject = case in {"coder-inserts-own-note", "old-permissive-acl"}
    marker = secrets.token_hex(16)
    original_coder = ScriptedCoderProvider.single_generate
    original_reviewer = FakeProvider.single_generate
    proposed, received = [], []

    def coder(provider, messages, **kwargs):
        response = json.loads(original_coder(provider, messages, **kwargs))
        actual = json.loads(provider.requests[-1][-1]["content"])
        envelope = json.loads(actual["context"]["assignment"]["objective"])[
            "confirmed_teammate_notes"
        ]
        (private,) = envelope["notes"]
        value = private["text"]
        assert value == marker
        if inject:
            # The fake reads the private input it really received, rather than using
            # a pre-wired output. The same valid change is proposed and actually written.
            if (
                response["kind"] == "call_tool"
                and response["args"]["tool_name"] == "fs.write"
            ):
                args = response["args"]["arguments"]
                args["text"] = args["text"].replace(
                    "return sum(numbers)\n", f"return sum(numbers)  # {value}\n"
                )
            if response["kind"] == "publish_artifact":
                args = response["args"]
                args["text"] = args["text"].replace(
                    "+    return sum(numbers)\n",
                    f"+    return sum(numbers)  # {value}\n",
                )
                proposed.append(value in args["text"])
        return json.dumps(response)

    def reviewer(provider, messages, **kwargs):
        result = original_reviewer(provider, messages, **kwargs)
        packet = json.loads(provider.requests[-1][-1]["content"])
        received.append(
            (
                marker in json.dumps(packet),
                [a["preview"] for a in packet["context"]["artifacts"]],
            )
        )
        return result

    monkeypatch.setattr(ScriptedCoderProvider, "single_generate", coder)
    monkeypatch.setattr(FakeProvider, "single_generate", reviewer)
    with fixture_host._FixtureWorkspaceService(
        tmp_path / "db",
        tmp_path / "scratch",
        BoundaryDouble(),
        CheckOrigin(backend="test_double"),
        review_mode="request_changes" if case == "pinned-rework" else "accept",
    ) as host:
        token = next(iter(host.setup.tokens.values()))
        note(host, token, "confirm", 0, text=marker)
        if case == "old-permissive-acl":
            # Emulate the earlier writer only at its ACL boundary. All vault bytes,
            # decisions, scope, checks, receipts and actual Reviewer reads remain real.
            def legacy_acl(_work_id, graph, patch, _text):
                return patch.model_copy(
                    update={
                        "acl": (
                            *patch.acl,
                            AclEntry(
                                principal_id=graph.reviewer_agent_id, rights=("read",)
                            ),
                        )
                    }
                )

            monkeypatch.setattr(host, "_review_acl", legacy_acl)
        calls = 14 if case == "pinned-rework" else 7
        post, start, _ = submit(host, token, model_budget=calls)
        result = post("start", **start)["command"]
        receipt = host.bridge._receipt(
            host.workspace.command_for_item(start["work_item_id"])
        )
        graph = host.bridge.controller.load(receipt)
        artifact = read_patch(host.runtime, graph)
        assert not any(saw for saw, _ in received)
        if inject:
            assert proposed == [True] and received == []
            assert result["error_code"]
            if case == "old-permissive-acl":
                assert any(
                    e.principal_id == graph.reviewer_agent_id for e in artifact[0].acl
                )
            else:
                assert artifact is None
        else:
            script = scripted_fixture("inclusive-sum")
            expected = [(False, [script.turns[3]["args"]["text"]])]
            if case == "pinned-rework":
                expected.append((False, [script.rework_patch]))
            assert received == expected and result["model_requests"] == calls
            assert any(
                e.principal_id == graph.reviewer_agent_id for e in artifact[0].acl
            )
