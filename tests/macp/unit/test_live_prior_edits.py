"""Offline checks for exact work deltas against the selected session download."""

import hashlib
import json

import pytest
from live_generic_browser_fixture import previous
from test_live_recovery import PARALLEL, Scenario

from macp.workspace.live_plan import Plan
from macp.workspace.live_team import Team

pytestmark = pytest.mark.usefixtures("week02_no_network")
CHANGE = {"find": "Asters", "replace": "Lupines"}
PATCH = {"prior_edits": [CHANGE]}


def _base(text):
    data = text.encode("utf-8")
    return {
        "version": 1,
        "text": text,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _receive(payload, prior_file, *, kind="work"):
    team = Team(Plan.model_validate(PARALLEL), "Update the guide.")
    source = {"kind": kind, "id": "merge", "role": "author"}
    return team.receive(
        source, "reply", json.dumps(payload), "Other Asters.", prior_file=prior_file
    )


def test_delta_uses_selected_download_not_head_or_first_dependency(tmp_path):
    first = Scenario(
        tmp_path, PARALLEL, synthesis=["@@FILE old.md\nCafé: Asters.\n@@END"]
    )
    first.start()
    initial = first.wait()
    head = Scenario(
        tmp_path, PARALLEL, synthesis=["@@FILE new.md\nNew: Asters.\n@@END"]
    )
    head.start("Update the title.", session_id=first.run_id)
    head.wait()
    followup = Scenario(
        tmp_path, PARALLEL, draft=[{"text": "Other Asters."}], merge=[PATCH]
    )
    followup.start("Change plants.", session_id=first.run_id, artifact_version=1)
    state = followup.wait()
    merge = next(s for s in state["stages"] if s["id"] == "merge")
    assert merge["edit_base"] == {"version": 1, "sha256": initial["artifact"]["sha256"]}
    assert merge["reply"]["text"] == "Café: Lupines."
    assert previous(followup.calls["synthesis"][0])[-1]["text"] == "Café: Lupines."
    raw = tmp_path / followup.run_id / (merge["reply"]["id"] + ".txt")
    assert json.loads(raw.read_bytes()) == PATCH
    assert first.runs.download(first.run_id) == ("old.md", "Café: Asters.".encode())


def test_exact_edits_preserve_bytes_and_quarantine_bad_messages():
    base = _base("Café\r\nAsters.\r\n")
    message = {"kind": "feedback", "target_step": "plants", "text": "Review."}
    payload = {
        "prior_edits": [CHANGE, {"find": "Café", "replace": "Asters"}],
        "messages": [{"bad": 1}, message],
    }
    result = _receive(payload, base)
    assert result.kind == "product" and result.prior_edits
    assert result.text == "Asters\r\nLupines.\r\n"
    assert base == _base("Café\r\nAsters.\r\n")
    assert len(result.warnings) == 1
    assert [m["target_step"] for m in result.data] == ["plants"]
    bad = _receive({**PATCH, "messages": "not a list"}, base)
    assert bad.prior_edits and bad.warnings and not bad.data


@pytest.mark.parametrize(
    "base",
    [
        None,
        {},
        {**_base("Asters"), "text": "Asters."},
        {**_base("Café Asters"), "bytes": len("Café Asters")},
        {**_base("Asters"), "sha256": "0" * 64},
        {**_base("Asters"), "bytes": 6.0},
    ],
)
def test_delta_needs_an_intact_host_selected_file(base):
    with pytest.raises(ValueError):
        _receive(PATCH, base)


@pytest.mark.parametrize(
    "payload",
    [
        {"prior_edits": []},
        {"prior_edits": [{"find": "", "replace": "x"}]},
        {"prior_edits": [{"find": "Asters", "replace": 1}]},
        {"prior_edits": [{**CHANGE, "index": 0}]},
        {"prior_edits": [{**CHANGE, "replace": "Asters"}]},
        {"prior_edits": [{**CHANGE, "replace": "\x00"}]},
        {"prior_edits": [{**CHANGE, "replace": ""}]},
        {"prior_edits": [CHANGE, {"find": "Lupines", "replace": "new"}]},
        {"prior_edits": [CHANGE, {"find": "ster", "replace": "new"}]},
        {**PATCH, "text": "other"},
        {**PATCH, "edits": []},
        {**PATCH, "version": 2},
        {**PATCH, "tool_calls": [{"name": "file.write", "arguments": {}}]},
    ],
)
def test_delta_rejects_malformed_mixed_overlapping_or_cascading_changes(payload):
    with pytest.raises(ValueError):
        _receive(payload, _base("Asters"))


def test_ambiguous_matches_and_net_no_change_fail_closed():
    with pytest.raises(ValueError):
        _receive(PATCH, _base("Asters and Asters"))
    edits = [{"find": "ab", "replace": "a"}, {"find": "c", "replace": "bc"}]
    with pytest.raises(ValueError):
        _receive({"prior_edits": edits}, _base("abc"))


def test_sixteen_edits_are_allowed_but_seventeen_are_not():
    base = _base("abcdefghijklmnopq")
    edits = [{"find": char, "replace": char.upper()} for char in base["text"]]
    assert _receive({"prior_edits": edits[:16]}, base).text == "ABCDEFGHIJKLMNOPq"
    with pytest.raises(ValueError):
        _receive({"prior_edits": edits}, base)


def test_revision_edits_still_use_the_first_input_and_not_the_session_download():
    base = _base("Selected Asters.")
    with pytest.raises(ValueError):
        _receive(PATCH, base, kind="revision")
    revision = _receive({"edits": [CHANGE]}, base, kind="revision")
    assert revision.text == "Other Lupines." and not revision.prior_edits
    assert not _receive({"text": "A full replacement."}, base).prior_edits
