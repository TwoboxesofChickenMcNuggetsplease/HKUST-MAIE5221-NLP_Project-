"""Offline admission tests for arbitrary role documents and planner proposals."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from macp.workspace.live_plan import (
    MAX_SKILL_BYTES,
    Skill,
    parse_model_object,
    parse_plan,
    parse_skill,
    planning_prompt,
)

_EXAMPLES = Path(__file__).resolve().parents[3] / "configs" / "macp" / "multitask"


def role(name: str) -> dict:
    return {"id": name, "name": name.title(), "responsibility": "Map and mark routes."}


def step(name: str, member: str, *dependencies: str) -> dict:
    return {
        "id": name,
        "role": member,
        "task": "Draw a map.",
        "depends_on": list(dependencies),
    }


def proposal() -> dict:
    return {
        "intent": "Find a safe route",
        "deliverable": "A trail map",
        "acceptance": ["Mark obstacles."],
        "roles": [role("scout"), role("map_Maker-2")],
        # The order is intentionally non-topological; only edges imply dependencies.
        "steps": [
            step("map", "map_Maker-2", "inspect"),
            step("inspect", "scout"),
            step("recheck", "scout", "map"),
        ],
    }


def document(fmt: str, text: str) -> dict:
    return {"format": fmt, "content": text}


@pytest.mark.parametrize("name,count", [("software", 3), ("newsroom", 2), ("fund", 5)])
def test_examples_are_plain_editable_documents(name, count):
    sample = json.loads((_EXAMPLES / f"{name}.json").read_bytes())
    assert (
        sample["id"] == name
        and sample["title"]
        and sample["description"]
        and sample["question"]
    )
    skill = parse_skill(sample["skill"])
    assert isinstance(skill, Skill) and len(skill.roles) == count
    payload = proposal()
    del payload["roles"]
    payload["steps"] = [
        step(f"step_{i}", member.id) for i, member in enumerate(skill.roles)
    ]
    plan = parse_plan(json.dumps(payload), skill)
    assert plan.roles == skill.roles
    assert all(member.id in planning_prompt(skill) for member in skill.roles)
    assert plan.model_dump(mode="json")["steps"] == payload["steps"]


def test_free_form_markdown_and_missing_skill_use_different_team_instructions():
    prose = "# Trail guide\nAsk a scout to identify hazards and a cartographer to mark them."
    assert parse_skill(None) is None
    assert parse_skill(document("markdown", prose)) == prose
    assert "scout" in planning_prompt(prose)
    assert "scout" not in planning_prompt(None)
    raw = proposal()
    raw["intent"] = "\u89c4\u5212\u8def\u7ebf"
    for skill in (None, prose):
        plan = parse_plan(f"```json\r\n{json.dumps(raw)}\r\n```", skill)
        assert plan.intent == raw["intent"]
        assert [s.role for s in plan.steps] == ["map_Maker-2", "scout", "scout"]
        assert plan.steps[0].depends_on == ["inspect"]


def test_markdown_legacy_and_structured_skill_have_the_same_team():
    text = "\ufeff# Roles\r\n## Soil expert (soil)\r\n\r\n```text\r\nInspect.\r\nReport.\r\n```\r\n"
    skill = parse_skill(document("markdown", text))
    assert isinstance(skill, Skill)
    assert skill.roles[0].model_dump() == {
        "name": "Soil expert",
        "id": "soil",
        "responsibility": "Inspect.\nReport.",
        "capabilities": [],
    }
    for fmt in ("json", "yaml"):
        embedded = f"# Team\n\n```{fmt}\n{skill.model_dump_json()}\n```\n"
        assert parse_skill(document("markdown", embedded)) == skill


def test_parenthesized_prose_headings_keep_the_complete_text_for_user_review():
    prose = "## Expert (statistics)\nEstimate uncertainty.\n\n## Editor\nExplain the result."
    assert parse_skill(document("markdown", prose)) == prose


@pytest.mark.parametrize("fmt", ["json", "yaml", "text"])
def test_markdown_never_discards_freeform_roles_around_structured_blocks(fmt):
    if fmt == "text":
        block = "## Scout (scout)\n```text\nSurvey routes.\n```"
    else:
        data = json.dumps({"version": 1, "roles": [role("scout")]})
        block = f"```{fmt}\n{data}\n```"
    extra = "## Editor\nCheck the secret notes."
    for mixed in (
        f"{extra}\n{block}",
        f"{block}\n{extra}",
        f"{block}\n<!-- note --> {extra}",
    ):
        with pytest.raises(ValueError, match="only prose") as exc:
            parse_skill(document("markdown", mixed))
        assert "secret" not in str(exc.value)
    plain = parse_skill(document("markdown", block))
    decorated = f"<!-- v1 -->\n# Team\n\n{block}\n<!-- End -->\n"
    assert (
        isinstance(plain, Skill)
        and parse_skill(document("markdown", decorated)) == plain
    )


def test_markdown_does_not_skip_prose_between_legacy_roles():
    scout = "## Scout (scout)\n```text\nSurvey routes.\n```"
    lead = "## Lead (lead)\n```text\nChoose a route.\n```"
    for extra in (
        "Also ask a ranger.",
        "# Another team",
        "## Editor (editor)\nEdit drafts.",
    ):
        with pytest.raises(ValueError, match="only prose"):
            parse_skill(document("markdown", f"{scout}\n{extra}\n{lead}"))


def test_cannot_silently_change_a_document_role_or_authorize_a_new_one():
    raw = proposal()
    skill = parse_skill(
        document("json", json.dumps({"version": 1, "roles": raw["roles"]}))
    )
    assert parse_plan(json.dumps(raw), skill).roles == skill.roles
    raw["roles"][0]["responsibility"] = "Change the route."
    with pytest.raises(ValueError, match="fixed team"):
        parse_plan(json.dumps(raw), skill)
    raw.pop("roles")
    raw["steps"][0]["role"] = "assistant"
    with pytest.raises(ValueError, match="declared role"):
        parse_plan(json.dumps(raw), skill)


def test_document_and_plan_accept_their_inclusive_limits():
    raw = proposal()
    raw["roles"] = [role(f"actor{i}") for i in range(8)]
    raw["steps"] = [step(f"job{i}", f"actor{i % 8}") for i in range(11)]
    raw["steps"].append(step("merge", "actor0", *(s["id"] for s in raw["steps"])))
    content = json.dumps({"version": 1, "roles": raw.pop("roles")}).ljust(
        MAX_SKILL_BYTES
    )
    skill = parse_skill(document("json", content))
    plan = parse_plan(json.dumps(raw), skill)
    assert len(plan.roles) == 8 and len(plan.steps) == 12
    assert "Omit the roles field" in planning_prompt(skill)
    with pytest.raises(ValueError, match="24 KiB"):
        parse_skill(document("json", content + " "))


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        {"format": "json", "content": "{}", "url": "file:///forbidden"},
        document("pdf", "data"),
        document("json", {}),
        document("markdown", "  "),
        document("markdown", "\ud800"),
        document("markdown", "x\x00y"),
        document("markdown", "\u00e9" * (MAX_SKILL_BYTES // 2 + 1)),
        document("markdown", "## Name (person)\n```text\nMissing closing fence"),
        document("markdown", "## Name (person)\n```text\n\n```"),
        document("markdown", "## Name (person)\n```text\nTest\n```\n" * 2),
        document(
            "markdown",
            "## Name (person)\n```text\nTest\n```\n## Other\n```text\nTest\n```",
        ),
        document("markdown", "```yaml\nversion: 1\nroles: []"),
        document("markdown", "```json\n{}\n```\n" * 2),
        document("yaml", "version: 1\nroles: [*missing]"),
        document("yaml", "version: 1\nroles: &nested [*nested]"),
        document("yaml", "version: 1\nroles: !!python/tuple []"),
        document("yaml", "version: 1\nroles: [2000-01-01]"),
        document(
            "yaml",
            "version: 1\nroles: [{id: secret, id: x, name: x, responsibility: x}]",
        ),
        document("yaml", "version: 1\nroles: []\n---\nversion: 1"),
        document("yaml", "version: 1\nroles: " + "[" * 1200),
        document("json", '{"version":1,"version":1,"roles":[]}'),
    ],
)
def test_bad_documents_never_turn_into_freeform_or_leak_content(invalid):
    with pytest.raises(ValueError) as exc:
        parse_skill(invalid)
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize(
    "change",
    [
        {"version": True},
        {"version": "1"},
        {"version": 2},
        {"secret": "secret"},
        {"roles": []},
        {"roles": [role("A"), role("a")]},
        {"roles": [role("orchestrator")]},
        {"roles": [role("bad.id")]},
        {"roles": [role("x" * 65)]},
        {"roles": [role("2startsWithDigit")]},
        {"roles": [{**role("secret"), "responsibility": "  "}]},
        {"roles": [{**role("secret"), "capabilities": "not a list"}]},
        {"roles": [{**role("secret"), "grant": "extra"}]},
        {"roles": [role(f"user{n}") for n in range(9)]},
    ],
)
def test_skill_has_a_strict_version_and_bounded_roster(change):
    data = {"roles": [role("reader")], "version": 1, **change}
    with pytest.raises(ValueError) as exc:
        parse_skill(document("json", json.dumps(data)))
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "[1, 2]",
        "{}",
        '{"n":NaN}',
        '{"n":1e999}',
        '{"text":"\\ud800"}',
        'I propose {"x":"y"}',
        '{"x":1,"x":2}',
        '{"x":{"x":1,"x":2}}',
        '["secret"',
    ],
)
def test_json_protocol_never_extracts_a_substring_or_accepts_ambiguous_keys(raw):
    with pytest.raises(ValueError) as exc:
        parse_model_object(raw)
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize(
    "extra",
    [
        {"intent": "   "},
        {"acceptance": []},
        {"steps": []},
        {"roles": []},
        {"roles": [*proposal()["roles"], role("idle")]},
        {"steps": [*proposal()["steps"], step("map", "scout")]},
        {"steps": [*proposal()["steps"], step("bad", "unknown")]},
        {"steps": [*proposal()["steps"], step("bad", "scout", "missing")]},
        {"steps": [*proposal()["steps"], step("bad", "scout", "map", "map")]},
        {"steps": [*proposal()["steps"], step("bad", "scout", "bad")]},
        {"steps": [step("a", "scout", "b"), step("b", "map_Maker-2", "a")]},
        {"steps": [*proposal()["steps"], *(step(f"x{n}", "scout") for n in range(10))]},
        {"permissions": "secret"},
    ],
)
def test_plan_rejects_bad_references_cycles_extra_fields_and_resource_overruns(extra):
    with pytest.raises(ValueError) as exc:
        parse_plan(json.dumps({**proposal(), **extra}), None)
    assert "secret" not in str(exc.value)
