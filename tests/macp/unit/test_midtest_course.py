"""Offline boundaries for reading the course package and exporting work products."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from macp.workspace.midtest_contract import Question
from macp.workspace.midtest_course import (
    Batch,
    file_instruction,
    map_file,
    parse_outputs,
    read_course,
)
from macp.workspace.midtest_course_specs import ROLE_PROTOCOL, SCENARIOS, TASKS
from macp.workspace.midtest_host import PREFIX
from macp.workspace.midtest_roles import COURSE_ROSTERS

_HTML = (
    '<!doctype html>\n<html lang="en"><head><title>Course fixture</title></head>'
    "<body><h1>Test course output</h1><p>Rendered content.</p></body></html>\n"
)
_DOC = "# Usage\n\nOpen the local project in your browser. The usage guide stays with the release.\n"


def _role_document(roles: tuple[str, ...]) -> str:
    return "# Roles\r\n\r\n" + "\r\n".join(
        f"## Role ({role})\r\n\r\n```text\r\nPrompt for {role}.\r\nSecond line.\r\n```\r\n"
        for role in roles
    )


@pytest.fixture
def course_tree(tmp_path):
    root = tmp_path / "Course Test"
    root.mkdir()
    files = {"README.md": "# Three course scenarios\r\n"}
    tasks, role_paths = {}, {}
    for number, scenario in SCENARIOS.items():
        directory = f"scenario_{number}_{scenario.topic} 2"
        (root / directory).mkdir()
        role_path = role_paths[number] = f"{directory}/01_role_initialization.md"
        files[role_path] = _role_document(scenario.roles)
        for index, name in enumerate(("02_task_1.md", "03_task_2.md"), 1):
            task_id = f"S{number}T{index}"
            task = tasks[task_id] = f"  Literal course task {task_id}: caf\u00e9.\r\n\r\nKeep spaces here.  "
            files[f"{directory}/{name}"] = f"# Task title\r\n\r\n```text\r\n{task}\r\n```\r\n\r\n"
    for name, body in files.items():
        (root / name).write_bytes(body.encode("utf-8"))
    (root / "__MACOSX").mkdir()
    return root, files, tasks, role_paths


def test_original_fenced_task_keeps_crlf_spaces_and_exact_document_hash(course_tree):
    root, docs, expected_tasks, _ = course_tree
    prompts, task_texts, hashes = read_course(root)
    assert task_texts == expected_tasks
    assert "\r\n\r\n" in task_texts["S1T2"]
    assert task_texts["S1T2"].startswith("  ") and task_texts["S1T2"].endswith("  ")
    assert hashes == {
        str(Path(name)): hashlib.sha256(body.encode("utf-8")).hexdigest()
        for name, body in docs.items()
    }
    for number, roster in enumerate(COURSE_ROSTERS, 1):
        assert tuple(prompts[number]) == roster
        assert prompts[number] == {
            role: f"Prompt for {role}.\nSecond line." + ROLE_PROTOCOL for role in roster
        }


@pytest.mark.parametrize("mutation", ["reordered", "additional", "duplicate", "missing"])
def test_read_course_rejects_nonexact_official_role_order_and_count(course_tree, mutation):
    root, _, _, role_paths = course_tree
    roster = SCENARIOS[2].roles
    changed = {
        "reordered": roster[::-1],
        "additional": (*roster, "unassigned"),
        "duplicate": (*roster, roster[0]),
        "missing": roster[:-1],
    }[mutation]
    (root / role_paths[2]).write_bytes(_role_document(changed).encode("utf-8"))
    with pytest.raises(ValueError, match="Scenario 2 does not define the exact course roster"):
        read_course(root)


def _file(name: str, body: str) -> str:
    return f"@@FILE {name}\n{body}@@END\n"


def test_delivery_files_normalize_crlf_and_reuse_exact_reviewed_candidate():
    required = ("booking.html", "booking-README.md")
    raw_reply = _file("booking.html", _HTML).replace("\n", "\r\n")
    candidate = parse_outputs(raw_reply, ("booking.html",))
    poster = _file("booking-README.md", _DOC) + "@@REUSE booking.html\n"
    assert parse_outputs(poster, required, candidate) == {"booking.html": _HTML, "booking-README.md": _DOC}
    assert parse_outputs(
        _file("booking.html", _HTML) + _file("booking-README.md", _DOC), required,
    ) == {"booking.html": _HTML, "booking-README.md": _DOC}


@pytest.mark.parametrize("name", ["bonus.html", "../booking.html", "..\\booking.html", "C:\\booking.html"])
def test_delivery_never_accepts_nonallowlisted_filenames(name):
    with pytest.raises(ValueError, match="exactly the required files"):
        parse_outputs(_file(name, _HTML), ("booking.html",))


def test_delivery_rejects_duplicate_complete_files_duplicate_reuse_and_unknown_candidate():
    block = _file("booking.html", _HTML)
    expected = ("booking.html",)
    with pytest.raises(ValueError, match="exactly the required files"):
        parse_outputs(block + block, expected)
    with pytest.raises(ValueError, match="exactly the required files"):
        parse_outputs(block + "@@REUSE booking.html\n", expected, {"booking.html": _HTML})
    with pytest.raises(ValueError, match="unavailable candidate"):
        parse_outputs("@@REUSE booking.html\n", expected, {"dashboard.html": _HTML})


def test_delivery_rejects_incomplete_oversize_and_control_bytes():
    with pytest.raises(ValueError, match="incomplete or nested"):
        parse_outputs(f"@@FILE booking.html\n{_HTML}", ("booking.html",))
    with pytest.raises(ValueError, match="complete standalone HTML"):
        parse_outputs(_file("booking.html", _HTML.replace("</html>", "")), ("booking.html",))
    with pytest.raises(ValueError, match="bounded UTF-8"):
        parse_outputs(_file("booking.html", _HTML.replace("</body>", "a" * 14501 + "</body>")), ("booking.html",))
    with pytest.raises(ValueError, match="bounded UTF-8"):
        parse_outputs(_file("booking.html", _HTML.replace("</body>", "\x00</body>")), ("booking.html",))


def test_delivery_rejects_extra_unclosed_or_nested_control_directives():
    block = _file("booking.html", _HTML)
    with pytest.raises(ValueError, match="incomplete or nested"):
        parse_outputs(block + "@@FILE ../ignored.html\nUnclosed block", ("booking.html",))
    with pytest.raises(ValueError, match="incomplete or nested"):
        parse_outputs(_file("booking.html", _HTML + "@@REUSE booking.html\n"), ("booking.html",))


def test_notes_map_limits_keys_and_nonempty_text_values(tmp_path):
    path = tmp_path / "sources.json"
    allowed, note = {"S2T1"}, "A" * 1500
    path.write_text(json.dumps({"S2T1": note}), encoding="utf-8")
    assert map_file(path, allowed, 1500) == {"S2T1": note}
    for invalid in ({"S2T1": ""}, {"S2T1": note + "B"}, {"S2T2": note}, {"S2T1": ["wrong type"]}):
        path.write_text(json.dumps(invalid), encoding="utf-8")
        with pytest.raises(ValueError, match="Invalid course notes map"):
            map_file(path, allowed, 1500)


def test_task_keeps_request_exact_and_injects_source_note_only_into_stage_prompt(tmp_path, deny_network):
    original = "  Original classroom question.\r\n\r\nKeep the exact task.  "
    source = "Verified observation: campus teaching event. Source: https://example.org/event."
    note = "Check that newsletter adaptation includes a source."
    files = TASKS["S2T1"].files
    roles = SCENARIOS[2].roles

    class RecordingHost:
        def __init__(self):
            self.commands = []

        def request(self, token, method, path, body):
            assert (token, method, path) == ("fake-auth", "POST", PREFIX + "questions")
            cmd = Question.model_validate_json(body)
            self.commands.append(cmd)
            index = len(self.commands)
            reply = "".join(_file(name, _DOC) for name in files) if index == 4 else f"Peer handoff {index}"
            return {"data": {
                "receipt": {"http_status": 200, "usage": {"completion_tokens": 20}},
                "input": {"message_id": f"input_{index}"},
                "reply": {"message_id": f"reply_{index}", "text": reply},
            }}

    host = RecordingHost()
    batch = Batch(tmp_path, "r1", {"S2T1": source}, {"S2T1.synthesis": note})
    group = {"group_id": "group_fixture", "roles": dict(zip(roles, ("role_1", "role_2", "role_3", "role_4")))}
    result = batch.task(host, "fake-auth", group, "S2T1", original)
    assert [command.role for command in host.commands] == list(roles)
    assert all(command.group_id == group["group_id"] for command in host.commands)
    assert host.commands[0].text == original
    assert "Verified public source observations" in host.commands[1].text and source in host.commands[1].text
    assert all(source not in host.commands[index].text for index in (0, 2, 3))
    assert file_instruction(files) in host.commands[3].text and note in host.commands[3].text
    assert result["status"] == "artifact_candidate"  # Format extraction, not a quality or provider verdict.
    assert {item["file"] for item in result["files"]} == set(files)
    output = tmp_path / "S2T1" / "r1" / "artifacts"
    assert all((output / name).read_bytes() == _DOC.encode("utf-8") for name in files)
