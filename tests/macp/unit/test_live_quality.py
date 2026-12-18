"""Offline checks for review admission, evidence and artifact boundaries."""

import json
from uuid import uuid4

import pytest

from macp.workspace.live_deepseek import _results
from macp.workspace.live_plan import Plan
from macp.workspace.live_quality import (
    check_claims,
    inspect_artifact,
    parse_review,
    review_prompt,
)
from macp.workspace.live_tools import workbench_tools


@pytest.fixture
def plan():
    return Plan.model_validate(
        {
            "intent": "Make a visual guide.",
            "deliverable": "HTML",
            "roles": [{"id": "guide", "name": "Guide", "responsibility": "Explain."}],
            "acceptance": ["Explain each station.", "Distinguish all colors."],
            "steps": [
                {"id": "draft", "role": "guide", "task": "Write guide."},
                {
                    "id": "extra",
                    "role": "guide",
                    "task": "Suggest music.",
                    "optional": True,
                },
            ],
        }
    )


@pytest.fixture
def review():
    return {
        "criteria": [
            {"index": 1, "status": "gap", "reason": "Missing color labels."},
            {"index": 0, "status": "met", "reason": "Three stations covered."},
        ],
        "conflicts": [],
        "additional_steps": [
            {
                "id": "colors",
                "role": "guide",
                "task": "Label colors.",
                "depends_on": ["draft"],
            },
            {
                "id": "check",
                "role": "guide",
                "task": "Check labels.",
                "depends_on": ["colors"],
            },
        ],
    }


def test_bounded_replan_and_covered_criteria(plan, review):
    prompt = review_prompt(plan, 4)
    assert "at most 2" in prompt
    assert "indices: [0, 1]" in prompt
    assert "prior_file is historical" in prompt
    assert all(c in prompt for c in plan.acceptance)
    admitted = parse_review(json.dumps(review), plan, 4)
    assert admitted["criteria"] == review["criteria"][::-1]
    assert admitted["additional_steps"] == review["additional_steps"]
    assert len(plan.steps) == 2
    with pytest.raises(ValueError, match="limit"):
        parse_review(json.dumps(review), plan, 3)
    review["additional_steps"] = []
    assert not parse_review(json.dumps(review), plan, 2)["additional_steps"]


@pytest.mark.parametrize(
    "change",
    [
        {"role": "outsider"},
        {"optional": True},
        {"task": "Write  GUIDE."},
        {"id": "Draft"},
        {"depends_on": ["check"]},
        {"depends_on": ["missing"]},
        {"depends_on": ["draft", "draft"]},
        {"depends_on": ["extra"]},
        {"grants": ["web.read"]},
    ],
)
def test_replan_cannot_widen_scope_break_dag_or_duplicate_work(plan, review, change):
    review["additional_steps"][0].update(change)
    with pytest.raises(ValueError):
        parse_review(json.dumps(review), plan, 6)


@pytest.mark.parametrize(
    "change",
    [
        {"index": 0},
        {"index": 2},
        {"index": True},
        {"reason": " "},
        {"status": "met"},
        {"status": "passed"},
        {"private_label": "private_value"},
    ],
)
def test_review_status_and_evidence_are_strict(plan, review, change):
    review["criteria"][0].update(change)
    with pytest.raises(ValueError) as exc:
        parse_review(json.dumps(review), plan, 6)
    assert "private" not in str(exc.value)


def test_review_cannot_exceed_three_corrections(plan, review):
    review["additional_steps"].extend(
        {"id": name, "role": "guide", "task": "Correct " + name}
        for name in ("width", "height")
    )
    with pytest.raises(ValueError, match="additional_steps"):
        parse_review(json.dumps(review), plan, 12)


@pytest.mark.parametrize(
    "claim",
    [
        "I visited the official website.",
        "I personally checked the website.",
        "Retrieved from https://example.org/.",
        "I accessed the official summary.",
        "I have searched public archives.",
        "Our team browsed this report.",
        "No tests passed, but we visited a site.",
        "Until yesterday I visited the site.",
        "Until I checked the website, I did not know.",
        "Unless the text is verified from the source, do not quote it. I read the website.",
        "Hold until checked against sources, but we visited the page.",
        "Unless otherwise stated, facts were verified from the website.",
        "Until verified against sources and I visited the site.",
        "I did not test the script; however, I ran the tests.",
        "I did not check these pages, but I checked the website.",
        "These facts are confirmed.",
        "Confirmed facts: the estimates are reliable.",
        "I validated the references.",
        "We tested this application in Firefox.",
        "We tested four combinations of portfolio inputs in the browser.",
        "We tested the retirement scenarios using Python.",
        "We tested four combinations of equity and cash and ran the application.",
        "All claims have been verified against the original sources cited.",
        "Verified via the official website.",
        "We tested this application in Chrome.",
        "All tests passed.",
        "QA tested the system.",
        "The quality assurance team has tested the application.",
        "The application was tested in a browser.",
        "QA smoke-tested the application in Chromium.",
        "The browser smoke test has passed.",
        "The smoke test passed.",
        "QA ran the browser smoke test.",
        "- [x] All requirements were tested.",
        "I confirm that all tests passed.",
        "We verify that all requirements were tested.",
        "The checklist is pending, but all requirements were tested.",
        "No tests passed, but QA tested the system.",
        "I ran the script.",
        "We independently verified the figures.",
        "\u6211\u4eec\u5df2\u8bbf\u95ee\u4e86\u7f51\u7ad9\u3002",
    ],
)
def test_unsupported_claims_require_matching_evidence(claim):
    with pytest.raises(ValueError, match="evidence"):
        check_claims(claim, [])
    with pytest.raises(ValueError, match="evidence"):
        check_claims(
            claim,
            [
                {
                    "operation_id": "one",
                    "tool_name": "text.analyze",
                    "ok": True,
                    "verification": "observed",
                },
                {
                    "operation_id": "two",
                    "tool_name": "web.read",
                    "ok": False,
                    "verification": "not_verified",
                },
            ],
        )


@pytest.mark.parametrize(
    "statement",
    [
        "I did not access or test the site. The claims remain unverified.",
        "These values were not verified against public sources.",
        "Use no direct quotation unless exact wording is verified from the live page.",
        "Keep the details out of the article until checked against primary sources.",
        "Do not publish until the draft is independently verified against public sources.",
        "We have not visited the page.",
        "An outside team tested the software.",
        "If all tests passed, release the build.",
        "Check whether the script runs, then test the result.",
        "We can run tests later. Access to external sources is unavailable.",
        "No tests passed.",
        "No browser tests passed.",
        "There is no evidence that all tests passed.",
        "I cannot confirm that all tests passed.",
        "Not all claims have been verified against the sources.",
        "This cannot yet be independently verified via the cited sources.",
        "The figures could not be independently verified against sources.",
        "The entry hasn't yet been verified via external sources.",
        "It has not yet been tested in a browser.",
        "The code ought to be tested in Chromium.",
        "The report will be verified via the official website.",
        "The results must be verified against public sources.",
        "The figures should be independently verified using a second source.",
        "I searched our notes for the supplied requirements.",
        "We accessed the provided files.",
        "I do not know whether the tests passed.",
        "If the code was tested in Chrome, report the outcome.",
        "A third party tested the software in a browser.",
        "All acceptance criteria will be tested before release.",
        "All requirements should be tested by QA.",
        "QA plans to test the system. All tests are pending.",
        "The requirements were not tested.",
        "Not all five acceptance criteria were tested.",
        "The QA team has not tested the system.",
        "QA has not confirmed that all tests passed.",
        "There is no evidence that QA tested the system.",
        "If all requirements were tested, the checklist would be complete.",
        "Check whether QA tested the system.",
        "Verify that all acceptance criteria were tested.",
        "Confirm that all tests passed before continuing.",
        "Have all tests passed?",
        "- [ ] All requirements were tested.",
        "1. [ ] QA tested the system.",
        "Pending: the application was tested in a browser.",
        "Expected result: all tests passed.",
        "All requirements were tested: pending.",
        "QA tested the system (pending).",
        "Please ensure that all tests passed.",
        "- [ ] QA tested the script.",
        "Only use verified facts in the final draft.",
    ],
)
def test_uncertainty_and_proposals_do_not_require_receipts(statement):
    check_claims(statement, [])


@pytest.mark.parametrize(
    "statement",
    [
        "**Verified against the draft, not against a source.**",
        "Checked against the memo's text, not against any source.",
        "We verified against the supplied notes, not against external sources.",
        "No independent sources were verified.",
        "No supporting references have been checked.",
        "The caption must say \u201cNo project sources verified.\u201d",
    ],
)
def test_explicit_source_denials_are_not_retrieval_claims(statement):
    check_claims(statement, [])


@pytest.mark.parametrize(
    "statement",
    [
        "Verified against the draft.",
        "Checked against an official source, not against any other source.",
        "Verified against the website, not against a source.",
        "Independent sources were verified.",
        "No errors, sources verified.",
        "No errors and sources verified.",
        "No doubt sources were verified.",
        "No question that references were checked.",
        "No project sources verified, but I visited the website.",
        "We checked the website. No project sources verified.",
        "Verified against the draft, not against a source; I visited the site.",
        "Checked against the memo's text, not against any source, and I browsed online.",
        "The caption must say \u201cNo project sources verified.\u201d We visited a website.",
    ],
)
def test_source_denials_do_not_excuse_affirmative_claims(statement):
    with pytest.raises(ValueError, match="evidence"):
        check_claims(statement, [])


@pytest.fixture
def run_files():
    registry = workbench_tools(uuid4().hex, {"agent": ["file.write", "file.read"]})

    def write(name):
        return registry.dispatch(
            "agent",
            "file.write",
            {"filename": name, "content": "Sample"},
            stage_id="draft",
        ).as_evidence()

    return registry, write


@pytest.mark.parametrize(
    "statement",
    [
        "Implemented core logic. Created file: widget.py (169 lines) and test_widget.py (156 lines).",
        "Files created: widget.py, test_widget.py.",
        "I have created the following files: widget.py and test_widget.py.",
        "The following files have been saved: widget.py and test_widget.py.",
        "These files were successfully exported: widget.py and test_widget.py.",
        "I created a local file named widget.py. A file test_widget.py was created.",
        "We wrote widget.py, and test_widget.py.",
        "Saved as 'widget.py' and 'test_widget.py'.",
        "**Created files:**\n- \x60widget.py\x60 (169 lines)\n- \x60test_widget.py\x60",
        "Files created:\n1. widget.py\n2. test_widget.py",
        "I saved the output as widget.py and test_widget.py.",
        "Implemented the changes and created files: widget.py, test_widget.py.",
        "\u5df2\u521b\u5efa\u6587\u4ef6\uff1awidget.py\u3001test_widget.py\u3002",
        "widget.py and test_widget.py were created.",
        "Created widget.py. The file test_widget.py has been saved.",
    ],
)
def test_every_named_write_needs_a_matching_receipt(statement, run_files):
    _, write = run_files
    first = write("widget.py")
    second = write("test_widget.py")
    for receipts in ([], [first], [second]):
        with pytest.raises(ValueError, match="file.write"):
            check_claims(statement, receipts)
    check_claims(statement, [first, second])


@pytest.mark.parametrize(
    ("statement", "name"),
    [
        ("Created HTML file: app.html.", "app.html"),
        ("I saved an XML file as recipe.xml.", "recipe.xml"),
        ("I created a file named 1.5.", "1.5"),
        ("I created \x601.5\x60.", "1.5"),
    ],
)
def test_file_descriptions_and_explicit_numeric_names_require_evidence(
    statement, name, run_files
):
    _, write = run_files
    with pytest.raises(ValueError, match="file.write"):
        check_claims(statement, [])
    check_claims(statement, [write(name)])


def test_decimal_prefix_does_not_hide_an_unapproved_file_path():
    with pytest.raises(ValueError, match="file.write"):
        check_claims("I wrote 1.5.csv.", [])


def test_only_an_intact_successful_write_proves_file_creation(run_files):
    registry, write = run_files
    good = write("planting.csv")
    conflict = write("planting.csv")
    read = registry.dispatch(
        "agent", "file.read", {"filename": "planting.csv"}, stage_id="draft"
    ).as_evidence()
    assert read["ok"] and good["ok"] and not conflict["ok"]
    for receipt in (
        conflict,
        read,
        {**good, "output_sha256": "0" * 64},
        {**good, "verification": "not_verified"},
        {**good, "error_code": "UNAUTHORIZED"},
        {**good, "evidence_scope": "unknown"},
    ):
        with pytest.raises(ValueError, match="file.write"):
            check_claims("I saved the file planting.csv.", [receipt])
    check_claims("I created planting.csv using source.csv.", [good])
    for name in (
        "Planting.csv",
        "planting.tsv",
        "folder/planting.csv",
        "planting.csv.bak",
    ):
        with pytest.raises(ValueError, match="file.write") as exc:
            check_claims(f"Created file: {name}.", [good])
        assert name not in str(exc.value)


@pytest.mark.parametrize("name", ["a.txt", "file.md", "new.css", "2.csv", "code.js"])
def test_short_filenames_are_not_consumed_as_verbs_or_articles(name, run_files):
    _, write = run_files
    with pytest.raises(ValueError, match="file.write"):
        check_claims(f"I created {name}.", [])
    check_claims(f"I created {name}.", [write(name)])


@pytest.mark.parametrize(
    "statement",
    [
        "I will create draft.md. The file draft.md will be saved later.",
        "We have not created draft.md. No files were written.",
        "If I created draft.md, you would see it here.",
        "Save the example as draft.md on your computer.",
        "Create file: draft.md. Then open it in your editor.",
        "Once you have created draft.md, run the command below.",
        "The user saved draft.md locally.",
        "The script creates draft.md when run.",
        "Example output: Created file: draft.md.",
        "print('Created file: draft.md')",
        "print('I created file: draft.md')",
        "Show the user \x60I created draft.md\x60 as example output.",
        "We will draft and save the file as draft.md.",
        "If the script runs, draft.md will be created.",
        "~~~python\nprint('Created file: draft.md')\n~~~",
        "\x60\x60\x60text\nCreated file: draft.md\n\x60\x60\x60",
        "I wrote a sample showing how to save draft.md locally.",
        "Suggested filename: draft.md.",
        "I wrote 1.5 pages of notes.",
        "I generated 3.0 units.",
        "I saved 2.5.",
        "I created no file named draft.md.",
        "The following files will be saved: widget.py and test_widget.py.",
        "If I created a local file named widget.py, I would show it here.",
    ],
)
def test_user_instructions_examples_and_future_writes_are_not_claims(statement):
    check_claims(statement, [])


def test_observed_web_result_matches_only_the_retrieved_page(monkeypatch):
    first = "https://example.org/one"
    second = "https://example.org/two"
    registry = workbench_tools(
        uuid4().hex, {"agent": ["web.read"]}, web_sources=[first, second]
    )
    monkeypatch.setattr(
        "macp.workspace.live_tool_adapters._fetch", lambda _: "Page text."
    )
    record = registry.dispatch(
        "agent", "web.read", {"url": first}, stage_id="read"
    ).as_evidence()
    check_claims(f"I visited {first}.", [record])
    check_claims(
        f"I visited {first}#details. You may also wish to consult {second}.", [record]
    )
    check_claims(f"I read {first}, but I did not access {second}.", [record])
    with pytest.raises(ValueError, match="URL"):
        check_claims(f"I visited {second}.", [record])
    with pytest.raises(ValueError, match="URL"):
        check_claims(f"I visited {first}. We also accessed {second}.", [record])
    with pytest.raises(ValueError, match="evidence"):
        check_claims(
            "All claims have been verified against original sources.", [record]
        )
    with pytest.raises(ValueError, match="search"):
        check_claims("We searched for these terms.", [record])
    raw = f"[One]({first})\n[Two]({second})\n{first}."
    report = inspect_artifact("report.md", raw, [record])
    assert report["citations"] == [
        {
            "url": first,
            "status": "retrieved",
            "operation_ids": [record["operation_id"]],
        },
        {"url": second, "status": "unverified", "operation_ids": []},
    ]
    report = inspect_artifact(
        "links.txt", "https://private@example.org/two?secret#private", [record]
    )
    assert report["citations"][0]["url"] == second


def test_search_and_read_requires_content_for_the_named_page():
    page = "https://example.org/page"
    lead = "https://example.org/lead"

    def search(*, query):
        rows = [{"url": lead, "snippet": "Summary."}]
        if query == "full":
            rows.append({"url": page, "content": "Page text."})
        return _results(bytearray(json.dumps({"results": rows}).encode()))

    registry = workbench_tools(
        uuid4().hex, {"agent": ["deepseek.search"]}, deepseek_search=search
    )

    def receipt(query):
        return registry.dispatch(
            "agent", "deepseek.search", {"query": query}, stage_id="lookup"
        ).as_evidence()

    snippet, full = receipt("snippet"), receipt("full")
    claim = "We searched the web and read the page at "
    denial = f"No page content was retrieved from {lead}"
    check_claims(denial + ".", [])
    check_claims(denial + ".", [snippet])
    check_claims(f"{claim}{page}.", [full])
    check_claims(f"{denial} and we read {page}.", [full])
    with pytest.raises(ValueError, match="page retrieval"):
        check_claims(f"{claim}{lead}.", [snippet])
    with pytest.raises(ValueError, match="URL"):
        check_claims(f"{claim}{lead}.", [full])
    with pytest.raises(ValueError, match="page retrieval"):
        check_claims(f"{denial} and we visited {page}.", [snippet])
    with pytest.raises(ValueError, match="URL"):
        check_claims(f"{denial} and we read {lead}.", [full])


def test_only_intact_successful_host_records_can_support_a_citation(monkeypatch):
    url = "https://example.org/page"
    registry = workbench_tools(uuid4().hex, {"agent": ["web.read"]}, web_sources=[url])
    monkeypatch.setattr("macp.workspace.live_tool_adapters._fetch", lambda _: "A page.")
    record = registry.dispatch(
        "agent", "web.read", {"url": url}, stage_id="read"
    ).as_evidence()
    for change in (
        {"ok": False},
        {"verification": "passed"},
        {"error_code": "UNAUTHORIZED"},
        {"operation_id": "forged"},
        {"input_sha256": None},
        {"output_sha256": "0" * 64},
        {"output": "bad output"},
        {"evidence_scope": "unsupported"},
        {"external_sources": [{"url": url, "status": "retrieved"}]},
    ):
        evidence = [{**record, **change}]
        with pytest.raises(ValueError, match="evidence"):
            check_claims(f"We visited {url}.", evidence)
        row = inspect_artifact("report.md", url, evidence)["citations"][0]
        assert row == {"url": url, "status": "unverified", "operation_ids": []}


def test_unsuccessful_search_is_not_retrieval_or_open_web_access(monkeypatch):
    url = "https://example.org/page"
    registry = workbench_tools(
        uuid4().hex, {"agent": ["web.search"]}, web_sources=[url]
    )
    monkeypatch.setattr("macp.workspace.live_tool_adapters._fetch", lambda _: "Text.")
    record = registry.dispatch(
        "agent", "web.search", {"query": "missing"}, stage_id="lookup"
    ).as_evidence()
    check_claims("I searched the approved pages.", [record])
    for claim in (
        "I searched the entire internet.",
        "I searched the web.",
        "I checked the website.",
        "I verified the sources.",
        "I verified the figures.",
        "I verified the JSON.",
    ):
        with pytest.raises(ValueError, match="evidence"):
            check_claims(claim, [record])


def test_structural_verification_is_not_code_execution():
    registry = workbench_tools(uuid4().hex, {"agent": ["artifact.validate"]})

    def validate(content):
        return registry.dispatch(
            "agent",
            "artifact.validate",
            {"filename": "data.json", "content": content},
            stage_id="check",
        ).as_evidence()

    check_claims("I validated the JSON.", [validate("{}")])
    with pytest.raises(ValueError):
        check_claims("I validated the JSON.", [validate("{")])
    with pytest.raises(ValueError):
        check_claims("I ran the tests.", [validate("{}")])
    with pytest.raises(ValueError):
        check_claims("I validated the HTML.", [validate("{}")])
    with pytest.raises(ValueError):
        check_claims("I verified the statistics.", [validate("{}")])


def test_computing_a_statistic_does_not_verify_its_source():
    registry = workbench_tools(uuid4().hex, {"agent": ["data.analyze"]})
    record = registry.dispatch(
        "agent", "data.analyze", {"values": [1, 3]}, stage_id="calculate"
    ).as_evidence()
    check_claims("I verified the mean.", [record])
    for claim in (
        "Sources were verified.",
        "I verified the references.",
        "I verified the JSON.",
        "I tested the script.",
    ):
        with pytest.raises(ValueError, match="evidence"):
            check_claims(claim, [record])


@pytest.mark.parametrize(
    "change", ["unchanged", "same_length", "new_line", "tampered", "no_input"]
)
def test_text_receipt_only_supports_the_exact_artifact(change):
    text = "A café.\nAnother line."
    tools = workbench_tools(uuid4().hex, {"author": ["text.analyze"]})
    record = tools.dispatch(
        "author", "text.analyze", {"text": text}, stage_id="draft"
    ).as_evidence()
    if change == "same_length":
        text = text.replace("line", "idea")
    elif change == "new_line":
        text = text.replace("\n", "\r\n")
    elif change == "tampered":
        record["output"] = "{}"
    elif change == "no_input":
        record["input_sha256"] = None
    checks = inspect_artifact("draft.txt", text, [record])["checks"]
    assert checks["words"] == 4
    assert checks["text_analysis_ids"] == (
        [record["operation_id"]] if change == "unchanged" else []
    )


def test_execution_receipts_have_different_narrow_capabilities(monkeypatch):
    monkeypatch.setattr(
        "macp.workspace.live_tool_adapters.Sandbox.available", lambda self: True
    )
    monkeypatch.setattr(
        "macp.workspace.live_tool_adapters.Sandbox.python", lambda self, **kw: "42"
    )
    monkeypatch.setattr(
        "macp.workspace.live_tool_adapters.Sandbox.browser",
        lambda self, **kw: '{"visible_text_length":6,"page_errors":0}',
    )
    registry = workbench_tools(uuid4().hex, {"agent": ["python.run", "browser.test"]})
    python = registry.dispatch(
        "agent", "python.run", {"code": "print(42)"}, stage_id="check"
    ).as_evidence()
    browser = registry.dispatch(
        "agent", "browser.test", {"html": "<p>Sample</p>"}, stage_id="check"
    ).as_evidence()
    check_claims("I ran the script.", [python])
    check_claims("I tested the page in Chromium.", [browser])
    check_claims("The browser smoke test passed.", [browser])
    for statement in (
        "The application was tested in a browser.",
        "QA smoke-tested the application in Chromium.",
        "QA ran the browser smoke test.",
        "The browser smoke test has passed.",
        "The smoke test passed.",
    ):
        check_claims(statement, [browser])
        with pytest.raises(ValueError, match="evidence"):
            check_claims(statement, [python])
    with pytest.raises(ValueError, match="evidence"):
        check_claims("I ran the script.", [browser])
    with pytest.raises(ValueError, match="evidence"):
        check_claims("I tested the script.", [browser])
    with pytest.raises(ValueError, match="evidence"):
        check_claims("I tested the page in Chromium.", [python])
    for claim in (
        "We tested in Firefox.",
        "I ran the tests.",
        "All tests passed.",
        "The test passed.",
        "The test suite passed.",
        "All five acceptance criteria have been tested and confirmed by QA with zero defects.",
        "All requirements were tested.",
        "The acceptance criteria were fully tested.",
        "All 12 test cases have been successfully tested.",
        "QA confirmed that all tests passed.",
        "QA tested all five acceptance criteria.",
        "We tested all requirements.",
        "We tested the acceptance criteria.",
        "QA ran the test suite.",
        "The browser smoke test passed, but all tests passed too.",
        "QA tested the system in Firefox.",
        "We verified the statistics.",
    ):
        with pytest.raises(ValueError, match="evidence"):
            check_claims(claim, [python, browser])


@pytest.mark.parametrize(
    "filename, data",
    [
        ("a.html", "<!doctype html><html><title>Title</title><p>Read me.</p></html>"),
        ("a.html", "<HTML><head></head><body>A</body></HTML>"),
        ("a.svg", "<svg><g/></svg>"),
        ("a.json", '[{"a":true}]'),
        ("a.csv", 'one,two\n"three, four",five'),
        ("a.tsv", "one\ttwo\nthree\tfour"),
        ("a.md", "~~~~text\n~~~\n~~~~"),
        ("a.txt", "Verified wording is not an execution claim."),
    ],
)
def test_accept_supported_complete_artifacts_without_executing_them(filename, data):
    result = inspect_artifact(filename, data, [])
    assert result["valid"] and result["execution"] == "none"


@pytest.mark.parametrize(
    "filename, data",
    [
        ("a.html", "<html><body>unfinished"),
        ("a.html", "<html/>"),
        ("a.html", "<html><body></body></html>"),
        ("a.html", '<html><script>"</html>"'),
        ("a.html", "<html><!-- </html> -->"),
        ("a.html", "<html>one</html><html>two</html>"),
        ("a.html", "<html>one</html>more"),
        ("a.svg", "<svg>"),
        ("a.json", '{"a":1,"a":2}'),
        ("a.csv", 'one,two\n"open field'),
        ("a.tsv", "one\ttwo\nthree"),
        ("a.md", "~~~text\nUnfinished code"),
        ("a.txt", "text\n@@MORE"),
        ("a.txt", " "),
        ("a.bin", "binary"),
    ],
)
def test_incomplete_or_unsupported_artifacts_are_rejected(filename, data):
    with pytest.raises(ValueError):
        inspect_artifact(filename, data, [])


@pytest.mark.parametrize(
    "line",
    [
        "What we tested:",
        "We tested four combinations: current and adjusted portfolio under base and stress cases.",
        "We tested two scenarios for retirement withdrawals.",
    ],
)
def test_projection_comparisons_are_not_software_execution_claims(line):
    check_claims(line, [])
