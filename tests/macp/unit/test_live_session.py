"""Run-backed session continuity and isolation without a provider or server."""

import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest

from macp.workspace.live_plan import Skill
from macp.workspace.live_session import SessionStore, selected_input

_IDS = {"author": "agent_" + "a" * 32, "review": "agent_" + "b" * 32}


def _write(root: Path, state: dict) -> None:
    (root / state["run_id"] / "run.json").write_text(
        json.dumps(state), encoding="utf-8"
    )


def _run(root: Path, sid=None, version=1, status="succeeded", marker="route") -> dict:
    run_id = uuid4().hex
    folder = root / run_id
    folder.mkdir()
    question = f"Prepare {marker} {version}"
    result = f"Complete {marker} {version}\r\nDetails " + "x" * 5000
    data = result.encode()
    state = {
        "run_id": run_id,
        "session_id": sid or run_id,
        "version": version,
        "status": status,
        "created_at": f"2026-01-{version:02d}T11:22:33+00:00",
        "provider": {"base_url": "https://test-new-api.hkchat.app/v1"},
        "identities": _IDS.copy(),
        "confirmed": True,
        "plan": {
            "intent": "Design a route.",
            "deliverable": "Leaflet",
            "guidance": "Do not invent addresses.",
            "acceptance": ["Include a map."],
            "roles": [
                {"id": role, "name": role.title(), "responsibility": "Review trails."}
                for role in _IDS
            ],
            "steps": [
                {"id": "s_" + role, "role": role, "task": "Check paths."}
                for role in _IDS
            ],
        },
        "stages": [
            {
                "kind": "work",
                "status": "succeeded",
                "role": role,
                "agent_id": identity,
                "private_note": f"only-{role}-{version} {marker}",
            }
            for role, identity in _IDS.items()
        ],
        "files": {"source.csv": f"{marker} data {version}"},
        "question": question,
        "question_sha256": hashlib.sha256(question.encode()).hexdigest(),
        "questions": [
            {
                "question": "From where?",
                "status": "answered",
                "answer": "East entrance",
            },
            {"question": "Departure?", "status": "skipped", "answer": "Not a fact"},
            {"question": "Speed?", "status": "default", "answer": "Not a fact"},
        ],
        "answer": result,
        "artifact": {
            "filename": f"file{version}.md",
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "download_url": "untrusted",
        },
    }
    (folder / "artifact").mkdir()
    (folder / "artifact" / state["artifact"]["filename"]).write_bytes(data)
    _write(root, state)
    return state


def test_versioned_history_reloads_exact_artifact_but_only_the_current_team(tmp_path):
    first = _run(tmp_path)
    sid = first["run_id"]
    head = _run(tmp_path, sid, 2, "partial_success")
    _run(tmp_path, marker="other-session")
    rows = SessionStore(tmp_path).history()
    assert len(rows) == 2
    assert rows[0]["session_id"] == sid and rows[0]["head_version"] == 2
    assert rows[0]["head_id"] == head["run_id"]
    assert rows[0]["can_continue"]
    assert [r["version"] for r in rows[0]["runs"]] == [1, 2]
    first_file = rows[0]["runs"][0]["artifact"]
    assert first_file["download_url"] == f"/api/runs/{sid}/download"
    assert "only-" not in json.dumps(rows)
    assert "data 2" not in json.dumps(rows)

    store = SessionStore(tmp_path)
    context = store.continue_from(sid, 1)
    assert context["version"] == 3
    assert context["session_id"] == sid and context["head_id"] == head["run_id"]
    assert context["identities"] == _IDS
    assert context["base_url"] == first["provider"]["base_url"]
    assert Skill.model_validate(context["team"]).guidance == first["plan"]["guidance"]
    assert context["artifact"] == {**first_file, "text": first["answer"]}
    assert store.continue_from(sid)["artifact"]["text"] == head["answer"]
    assert context["files"] == head["files"]
    assert "other-session" not in json.dumps(context)
    shared = context["shared"]
    for value in (
        "partial_success",
        "Prepare route 1",
        "East entrance",
        "[skipped]",
        "[default]",
        "file2.md",
        "source.csv",
    ):
        assert value in shared
    assert "Not a fact" not in shared and "only-" not in shared
    assert "data 2" not in shared
    assert "only-author-1" in context["private"]["author"]
    assert "only-author-2" in context["private"]["author"]
    assert "only-author" not in context["private"]["review"]


@pytest.mark.parametrize("status", ["cancelled", "failed", "blocked"])
def test_failed_followups_are_visible_not_inherited(tmp_path, status):
    first = _run(tmp_path)
    sid = first["session_id"]
    _run(tmp_path, sid, 2, status, "discarded")
    store = SessionStore(tmp_path)
    context = store.continue_from(sid)
    assert context["version"] == 3 and context["artifact"]["version"] == 1
    assert "discarded" not in json.dumps(context)
    assert store.history()[0]["runs"][-1]["status"] == status
    with pytest.raises(ValueError):
        store.continue_from(sid, 2)


def test_bounded_memory_older_versions_available_in_full(tmp_path):
    first = _run(tmp_path)
    sid = first["session_id"]
    for version in range(2, 10):
        _run(tmp_path, sid, version)
    context = SessionStore(tmp_path).continue_from(sid, 1)
    assert "4 of 9 delivered tasks" in context["shared"]
    assert "Selected artifact: v1 file1.md" in context["shared"]
    assert "Prepare route 1" not in context["shared"]
    assert "excerpt" in context["shared"]
    assert "only-author-1" not in context["private"]["author"]
    assert context["artifact"]["text"] == first["answer"]


def test_selected_input_preserves_full_task_and_decisions_beyond_recent_memory(
    tmp_path,
):
    first = _run(tmp_path)
    sid = first["session_id"]
    request = "Original café request\r\n" + "é" * 7000 + " End of request.\r\n"
    prompt = "É" * 700 + " Where?"
    response = "  " + "é" * 1970 + "\r\nExcept Thursdays.  "
    first.update(
        question=request,
        question_sha256=hashlib.sha256(request.encode()).hexdigest(),
    )
    first["questions"][0].update(
        question=prompt, answer=response, private_note="Not a public field"
    )
    first["questions"].append(
        {"question": "Any change?", "status": "answered", "answer": "Use Fridays."}
    )
    _write(tmp_path, first)
    for version in range(2, 10):
        head = _run(tmp_path, sid, version, marker="next")
    _run(tmp_path, marker="other-team")
    store = SessionStore(tmp_path)
    context = store.continue_from(sid, 1)
    assert "Except Thursdays" not in context["shared"]
    assert context["selected_input"] == {
        "version": 1,
        "question": request,
        "decisions": [
            {"question": prompt, "status": "answered", "answer": response},
            {"question": "Departure?", "status": "skipped", "answer": None},
            {"question": "Speed?", "status": "default", "answer": None},
            {"question": "Any change?", "status": "answered", "answer": "Use Fridays."},
        ],
    }
    assert "other-team" not in json.dumps(context)
    latest = store.continue_from(sid)
    assert latest["selected_input"] == selected_input(head)
    assert latest["selected_input"]["version"] == latest["artifact"]["version"] == 9
    assert "Except Thursdays" not in json.dumps(latest)


@pytest.mark.parametrize(
    "change",
    [
        {"status": "pending"},
        {"status": "invented"},
        {"question": " "},
        {"question": {"private_note": "invalid"}},
        {"answer": ""},
        {"answer": None},
        {"answer": 1},
        {"answer": "x" * 2001},
    ],
)
def test_invalid_human_decision_never_enters_continuation(tmp_path, change):
    state = _run(tmp_path)
    state["questions"][0].update(change)
    _write(tmp_path, state)
    with pytest.raises(ValueError):
        SessionStore(tmp_path).continue_from(state["session_id"])


def test_selected_input_checks_the_unabridged_decisions_for_credentials(tmp_path):
    state = _run(tmp_path)
    state["questions"][0]["answer"] = "a" * 1600 + "sensitive"
    _write(tmp_path, state)
    store = SessionStore(
        tmp_path, contains_credential=lambda value: "sensitive" in value
    )
    with pytest.raises(ValueError) as exc:
        store.continue_from(state["session_id"])
    assert "sensitive" not in str(exc.value)


@pytest.mark.parametrize(
    "change",
    [
        {"confirmed": False},
        {"status": "cancelled"},
        {"questions": [None]},
        {"question": "Different request."},
    ],
)
def test_input_projection_requires_approved_intact_delivery(tmp_path, change):
    state = _run(tmp_path, status="partial_success")
    assert selected_input(state)["version"] == 1
    with pytest.raises(ValueError):
        selected_input({**state, **change})


def test_legacy_run_owns_its_own_session_without_migration(tmp_path):
    first = _run(tmp_path)
    for key in (
        "session_id",
        "version",
        "identities",
        "questions",
        "confirmed",
        "files",
    ):
        del first[key]
    for stage in first["stages"]:
        del stage["private_note"]
        stage["reply"] = {"text": stage["role"] + " reminder"}
    _write(tmp_path, first)
    folder = tmp_path / first["run_id"]
    before = (folder / "run.json").read_bytes()
    context = SessionStore(tmp_path).continue_from(first["run_id"])
    assert context["identities"] == _IDS
    assert "author reminder" in context["private"]["author"]
    assert context["version"] == 2 and context["files"] == {}
    assert context["selected_input"] == {
        "version": 1,
        "question": first["question"],
        "decisions": [],
    }
    assert (folder / "run.json").read_bytes() == before


def test_malformed_unrelated_snapshot_and_unapproved_task_do_not_supply_context(
    tmp_path,
):
    valid = _run(tmp_path)
    unapproved = _run(tmp_path, marker="other-session")
    del unapproved["confirmed"]
    _write(tmp_path, unapproved)
    dangling = tmp_path / uuid4().hex
    dangling.mkdir()
    (dangling / "run.json").write_bytes(b"{")
    store = SessionStore(tmp_path)
    assert len(store.history()) == 1
    assert "other-session" not in json.dumps(store.continue_from(valid["session_id"]))
    with pytest.raises(ValueError):
        store.continue_from(unapproved["session_id"])


def test_no_artifact_cannot_select_arbitrary_files(tmp_path):
    data = _run(tmp_path)
    data.update(answer=None, artifact=None)
    _write(tmp_path, data)
    store = SessionStore(tmp_path)
    assert store.continue_from(data["session_id"])["artifact"] is None
    assert store.continue_from(data["session_id"])["selected_input"] is None
    with pytest.raises(ValueError):
        store.continue_from(data["session_id"], 1)


@pytest.mark.parametrize(
    "status",
    [
        "running",
        "waiting_for_user",
        "awaiting_confirmation",
        "planning",
        "retrying",
        "queued",
    ],
)
def test_unfinished_session_prevents_a_new_task(tmp_path, status):
    sid = _run(tmp_path)["session_id"]
    _run(tmp_path, sid, 2, status)
    store = SessionStore(tmp_path)
    assert not store.history()[0]["can_continue"]
    with pytest.raises(ValueError):
        store.continue_from(sid, 1)


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "device",
        "traversal",
        "replaced",
        "payload",
        "question",
        "unconfirmed",
        "drift",
        "alias",
        "origin",
        "gap",
        "duplicate",
        "volume",
        "credential",
    ],
)
def test_invalid_or_cross_boundary_context_is_rejected(tmp_path, case):
    first = _run(tmp_path)
    sid = first["session_id"]
    state = _run(tmp_path, sid, 2)
    artifact = state["artifact"]
    path = tmp_path / state["run_id"] / "artifact" / artifact["filename"]
    if case == "missing":
        artifact["filename"] = "missing.md"
    elif case == "device":
        artifact["filename"] = "NUL.md"
    elif case == "traversal":
        artifact["filename"] = f"../../{sid}/artifact/file1.md"
    elif case == "replaced":
        path.write_bytes(b"changed")
    elif case == "payload":
        state["answer"] = "altered"
    elif case == "question":
        state["question"] = "altered"
    elif case == "unconfirmed":
        state["confirmed"] = False
    elif case == "drift":
        state["plan"]["roles"][0]["name"] = "New role"
    elif case == "alias":
        state["stages"][0]["agent_id"] = _IDS["review"]
    elif case == "origin":
        state["provider"]["base_url"] = "https://api.deepseek.com"
    elif case == "gap":
        state["version"] = 3
    elif case == "duplicate":
        state["version"] = 1
    elif case == "volume":
        state["files"] = {"../foreign": "outside"}
    elif case == "credential":
        state["stages"][0]["private_note"] = "sensitive"
    _write(tmp_path, state)
    store = SessionStore(
        tmp_path, contains_credential=lambda value: "sensitive" in value
    )
    with pytest.raises(ValueError) as exc:
        store.continue_from(sid)
    assert "sensitive" not in str(exc.value)


def test_invalid_session_or_artifact_selector_never_reaches_disk(tmp_path):
    store = SessionStore(tmp_path)
    assert store.history() == []
    for sid in (None, "../", "a" * 33, 1, "A" * 32):
        with pytest.raises(ValueError, match="Invalid session ID"):
            store.continue_from(sid)
    for version in (False, "1", -1, 0, 1.0):
        with pytest.raises(ValueError, match="version"):
            store.continue_from("a" * 32, version)
