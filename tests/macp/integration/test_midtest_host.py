"""Actual fake Mid Test, including two host processes and the authenticated loopback CLI."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from urllib.parse import urlencode, urlsplit

import pytest

from macp.workspace.midtest import main
from macp.workspace.midtest_contract import ROLES, FakeGroupAdapter
from macp.workspace.midtest_host import PREFIX, MidTestHost
from macp.workspace.midtest_roles import FUND_ROLES, NEWSROOM_ROLES
from macp.workspace.service import (
    APIError,
    _open_private_token_file,
    read_member_tokens,
)


@contextmanager
def serving(state, *, provider="fake", scenario=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        (str(Path(__file__).resolve().parents[3] / "src"), env.get("PYTHONPATH", ""))
    )
    for key in ("HKGAI_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        env.pop(key, None)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "macp.workspace.midtest",
            "serve",
            "--port",
            "0",
            "--provider",
            provider,
            "--state",
            str(state),
            *(["--scenario", scenario] if scenario else []),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    out = Queue()
    reader = Thread(target=lambda: out.put(process.stdout.readline()), daemon=True)
    reader.start()
    try:
        try:
            line = out.get(timeout=15)
        except Empty:
            pytest.fail("Mid Test did not announce its loopback port.")
        assert line, "Mid Test process stopped before binding a port."
        info = json.loads(line)
        assert info["provider"] == provider and info["hkgai"] == "not_run"
        yield info["api"]
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        reader.join(timeout=2)
        process.stdout.close()
        process.stderr.close()


@pytest.mark.parametrize(
    ("provider", "scenario", "roles"),
    [("fake", "newsroom", NEWSROOM_ROLES), ("b-mock", "fund", FUND_ROLES)],
)
def test_nonsoftware_roster_through_the_loopback_cli(tmp_path, capsys, provider, scenario, roles):
    state = tmp_path / scenario
    with serving(state, provider=provider, scenario=scenario) as url:
        def cli(command, *args, status=0):
            assert main([command, "--url", url, "--state", str(state), *args]) == status
            response = json.loads(capsys.readouterr().out)
            return response["error" if status else "data"]

        group = cli("create-group", "--name", "Course team", "--key", "team")
        assert tuple(group["roles"]) == roles
        assert cli("group", "--group", group["group_id"]) == group
        lead, specialist, *_ = roles

        def ask(role, key, status=0):
            return cli("ask", "--group", group["group_id"], "--role", role,
                       "--text", "What is the acceptance criterion?", "--key", key, status=status)

        assert ask("lead", "wrong-roster", 1) == "invalid_request"
        assert ask(specialist, "not-first", 1) == "first_question_requires_group_lead"
        first = ask(lead, "first")
        assert first["reply"]["role_id"] == group["roles"][lead]
        second = ask(specialist, "second")
        assert second["reply"]["role"] == specialist
        if provider == "b-mock":
            assert second["receipt"]["target_role"] == specialist
            assert second["receipt"]["outcome"] == "publishable_text"


def test_cli_questions_membership_and_artifact_survive_actual_process_restart(
    tmp_path, capsys, record_property
):
    state = tmp_path / "midtest"

    def cli(url, cmd, *args, user="owner", status=0):
        assert (
            main([cmd, "--url", url, "--state", str(state), "--user", user, *args])
            == status
        )
        reply = json.loads(capsys.readouterr().out)
        return reply["error"] if status else reply["data"]

    with serving(state) as url:
        created = cli(
            url,
            "create-group",
            "--name",
            "Software",
            "--invite",
            "member",
            "--key",
            "group-one",
        )
        assert (
            tuple(created["roles"]) == ROLES
            and len(set(created["roles"].values())) == 4
        )
        group = created["group_id"]
        assert (
            cli(
                url,
                "ask",
                "--group",
                group,
                "--role",
                "qa",
                "--text",
                "Not first",
                "--key",
                "wrong",
                status=1,
            )
            == "first_question_requires_lead"
        )
        args = (
            "--group",
            group,
            "--role",
            "lead",
            "--text",
            "Specify the release checks.",
            "--key",
            "q1",
        )
        first = cli(url, "ask", *args)
        assert cli(url, "ask", *args) == first
        assert first["provider"] == first["reply"]["provider"] == "fake"
        assert first["reply"]["hkgai"] == "not_run"
        assert first["reply"]["author_id"] == created["roles"]["lead"]
        assert first["reply"]["reply_to"] == first["input"]["message_id"]
        aid = first["artifacts"][0]["artifact_id"]
        assert (
            cli(url, "history", "--group", group, user="outsider", status=1)
            == "group_scope_denied"
        )
        assert (
            cli(
                url,
                "artifact",
                "--group",
                group,
                "--artifact-id",
                aid,
                user="outsider",
                status=1,
            )
            == "group_scope_denied"
        )

        assert (
            cli(
                url,
                "ask",
                "--group",
                group,
                "--role",
                "lead",
                "--text",
                "Invalid",
                "--key",
                "bad",
                user="outsider",
                status=1,
            )
            == "group_scope_denied"
        )
        # A member can operate with only their own credential and no access to the host's directory.
        personal = tmp_path / "member-only.json"
        tokens = read_member_tokens(state / "member-tokens.json")["tokens"]
        with _open_private_token_file(personal, create=True) as stream:
            json.dump({"tokens": {"member": tokens["member"]}}, stream)
        assert (
            cli(
                url,
                "group",
                "--group",
                group,
                "--state",
                str(tmp_path / "no-host-state"),
                "--token-file",
                str(personal),
                user="member",
            )
            == created
        )
        conn = HTTPConnection("127.0.0.1", urlsplit(url).port, timeout=3)
        try:
            conn.request(
                "POST",
                PREFIX + "questions",
                body=b"{}",
                headers={
                    "Authorization": "Bearer " + tokens["owner"],
                    "Content-Type": "application/json",
                },
            )
            denied = conn.getresponse()
            assert (
                denied.status == 403
                and json.loads(denied.read())["error"] == "csrf_header_required"
            )
        finally:
            conn.close()

    # New process, same database and private tokens. No replay to rebuild the first reply.
    with serving(state) as url:
        assert cli(url, "group", "--group", group, user="member") == created
        assert cli(url, "ask", *args) == first
        follow = cli(
            url,
            "answer",
            "--group",
            group,
            "--reply-to",
            first["reply"]["message_id"],
            "--text",
            "Require a reviewed test.",
            "--key",
            "follow",
            user="member",
        )
        assert follow["reply"]["role_id"] == created["roles"]["lead"]
        assert follow["input"]["question_id"] == first["input"]["question_id"]
        second = cli(
            url,
            "ask",
            "--group",
            group,
            "--role",
            "qa",
            "--text",
            "Describe test coverage.",
            "--key",
            "q2",
            user="member",
        )
        assert (
            second["input"]["question_number"] == 2
            and second["reply"]["role_id"] == created["roles"]["qa"]
        )
        history = cli(url, "history", "--group", group, user="member")["messages"]
        assert [m["sequence"] for m in history] == [1, 2, 3, 4, 5, 6]
        assert [m["kind"] for m in history] == [
            "question",
            "role_reply",
            "answer",
            "role_reply",
            "question",
            "role_reply",
        ]
        assert (
            history[1]["message_id"] == first["reply"]["message_id"]
            and history[1]["artifacts"] == first["artifacts"]
        )
        assert (
            cli(url, "history", "--group", group, "--after", "2", "--limit", "2")[
                "messages"
            ]
            == history[2:4]
        )
        artifact = cli(
            url, "artifact", "--group", group, "--artifact-id", aid, user="member"
        )
        assert (
            artifact["message_id"] == first["reply"]["message_id"]
            and artifact["text"] == "Specify the release checks."
        )
        assert (
            artifact["sha256"] == hashlib.sha256(artifact["text"].encode()).hexdigest()
        )
        assert artifact["hkgai"] == "not_run" and artifact["provider"] == "fake"
        assert (
            cli(
                url,
                "artifact",
                "--group",
                group,
                "--artifact-id",
                aid,
                user="outsider",
                status=1,
            )
            == "group_scope_denied"
        )
        # D can retain this post-restart receipt without the operator's state,
        # credentials, conversation bodies, or artifact content.
        record_property(
            "midtest_receipt",
            json.dumps(
                {
                    "provider": first["provider"],
                    "hkgai": first["reply"]["hkgai"],
                    "group_id": group,
                    "roles": created["roles"],
                    "question_one": first["input"]["question_id"],
                    "lead_reply": history[1]["message_id"],
                    "followup_reply_to": follow["input"]["reply_to"],
                    "question_two_role": second["reply"]["role"],
                    "reopened_sequences": [m["sequence"] for m in history],
                    "member_readback": True,
                    "artifact_sha256": artifact["sha256"],
                    "outsider_error": "group_scope_denied",
                },
                separators=(",", ":"),
            ),
        )


class RecordingAdapter(FakeGroupAdapter):
    def __init__(self):
        self.calls = []

    def reply(self, turn):
        self.calls.append(turn)
        return super().reply(turn)


def api(host):
    tokens = read_member_tokens(host.token_file)["tokens"]

    def call(user, route, *, body=None, **query):
        path = PREFIX + route + (("?" + urlencode(query)) if query else "")
        return host.request(
            tokens.get(user, "not-authenticated"),
            "GET" if body is None else "POST",
            path,
            b"" if body is None else json.dumps(body).encode(),
        )["data"]

    return call


def test_adapter_only_receives_authorized_scoped_ordered_input(
    tmp_path, week02_no_network
):
    spy = RecordingAdapter()
    with MidTestHost(tmp_path / "midtest", adapter=spy) as host:
        call = api(host)
        one = call(
            "owner",
            "groups",
            body={"name": "First", "members": ["member"], "idempotency_key": "first"},
        )
        two = call(
            "outsider", "groups", body={"name": "Private", "idempotency_key": "private"}
        )
        q = {
            "group_id": one["group_id"],
            "role": "lead",
            "text": "Group-visible question.",
            "idempotency_key": "q1",
        }
        private = call(
            "outsider",
            "questions",
            body={**q, "group_id": two["group_id"], "text": "Other group only"},
        )
        for user, payload, status in (
            ("unknown", q, 401),
            ("outsider", q, 403),
            ("member", dict(q, author="owner"), 400),
            ("owner", dict(q, history=["cross-group input"]), 400),
            ("owner", dict(q, role="release"), 409),
        ):
            with pytest.raises(APIError) as denied:
                call(user, "questions", body=payload)
            assert denied.value.status == status and len(spy.calls) == 1
        first = call("owner", "questions", body=q)
        assert first["provider"] == "injected" and first["hkgai"] == "not_verified"
        with pytest.raises(APIError) as changed:
            call(
                "owner",
                "questions",
                body={**q, "text": "A different question with the same key"},
            )
        assert changed.value.status == 409
        answer = {
            "group_id": one["group_id"],
            "reply_to": private["reply"]["message_id"],
            "text": "Must not bridge groups",
            "idempotency_key": "answer",
        }
        with pytest.raises(APIError) as denied:
            call("member", "answers", body=answer)
        assert denied.value.status == 403 and len(spy.calls) == 2
        with pytest.raises(APIError) as denied:
            call(
                "member",
                "artifact",
                group_id=one["group_id"],
                artifact_id=private["artifacts"][0]["artifact_id"],
            )
        assert denied.value.status == 403
        call(
            "member",
            "answers",
            body={
                **answer,
                "reply_to": first["reply"]["message_id"],
                "text": "Safe criterion",
            },
        )
        assert len(spy.calls) == 3
        turn = spy.calls[-1]
        assert turn.group_id == one["group_id"] and turn.role_id == one["roles"]["lead"]
        assert [m.sequence for m in turn.history] == [1, 2, 3] and turn.history[
            -1
        ] == turn.message
        assert not any(
            t in turn.model_dump_json()
            for t in (
                "Other group only",
                "tokens",
                "member-tokens",
                "Must not bridge groups",
                two["group_id"],
            )
        )


def test_reply_to_old_clarification_pins_original_question_and_target_in_bounded_history(
    tmp_path, week02_no_network
):
    spy = RecordingAdapter()
    with MidTestHost(tmp_path / "midtest", adapter=spy) as host:
        call = api(host)
        group = call(
            "owner", "groups", body={"name": "Stable", "idempotency_key": "g"}
        )["group_id"]
        initial = call(
            "owner",
            "questions",
            body={
                "group_id": group,
                "role": "lead",
                "text": "Original question",
                "idempotency_key": "q1",
            },
        )
        for i in range(2, 14):
            call(
                "owner",
                "questions",
                body={
                    "group_id": group,
                    "role": "dev",
                    "text": f"Question {i}",
                    "idempotency_key": f"q{i}",
                },
            )
        call(
            "owner",
            "answers",
            body={
                "group_id": group,
                "reply_to": initial["reply"]["message_id"],
                "text": "Late answer to the lead",
                "idempotency_key": "late",
            },
        )
        projection = spy.calls[-1]
        assert projection.role == "lead" and projection.message.question_number == 1
        assert [m.sequence for m in projection.history] == [1, 2, *range(14, 28)]
        assert [m.message_id for m in projection.history[:2]] == [
            initial["input"]["message_id"],
            initial["reply"]["message_id"],
        ]


def test_unobserved_adapter_reply_survives_reopen_without_a_second_dispatch(
    tmp_path, week02_no_network
):
    class Uncertain(RecordingAdapter):
        def reply(self, turn):
            self.calls.append(turn)
            raise OSError("Internal adapter failure")

    state, adapter = tmp_path / "midtest", Uncertain()
    with MidTestHost(state, adapter=adapter) as host:
        call = api(host)
        group = call(
            "owner", "groups", body={"name": "Software", "idempotency_key": "g"}
        )["group_id"]
        cmd = {
            "group_id": group,
            "role": "lead",
            "text": "Question",
            "idempotency_key": "once",
        }
        with pytest.raises(APIError) as failed:
            call("owner", "questions", body=cmd)
        assert failed.value.status == 503
    with MidTestHost(state, adapter=adapter) as host:
        call = api(host)
        for new in (cmd, dict(cmd, idempotency_key="different")):
            with pytest.raises(APIError) as blocked:
                call("owner", "questions", body=new)
            assert blocked.value.status == 409
        assert len(adapter.calls) == 1
        assert [
            m["kind"] for m in call("owner", "history", group_id=group)["messages"]
        ] == ["question"]
