"""Verify the rendered controls against the authenticated Week 3 host."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from macp.workspace.service import (
    WorkspaceService,
    read_member_tokens,
    write_member_tokens,
)
from macp.workspace.views import render_view
from tests.macp.e2e.test_workspace_views import (
    E2E,
    capture_redacted,
    cli,
    running_host,
    sign_in,
    visible_field,
)
from tests.macp.integration.test_workspace_service import (
    api_action,
    claim_item,
    start_request,
)


def archive(page, name, facts):
    directory = os.getenv("MACP_BROWSER_EVIDENCE")
    if directory:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        capture_redacted(page, path / f"{name}.png")
        (path / f"{name}.json").write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("cleanup", ["blocked", "pending"])
def test_waiting_for_cleanup_has_no_resume_or_clarification(cleanup):
    status = {
        "item": {"work_item_id": "workitem_example", "revision": 3, "delivery_state": "in_progress",
                 "cancel_requested": True, "cleanup_status": cleanup, "waiting_reason": "waiting_for_human"},
        "root_state": "active", "review": None, "input_sha256": "a" * 64, "input_revision": 2,
        "acknowledged_input_revision": 1, "delivery_target": None, "last_delivery_review": None,
    }
    html = render_view("/v1/status", status)["html"]
    assert "Wait for confirmed cleanup" in html and "data-command=" not in html


@E2E
def test_clarify_and_resume_from_browser(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with WorkspaceService(tmp_path / "workspace.sqlite3") as host:
        write_member_tokens(host, tmp_path / "control/member-tokens.json", execution_root=tmp_path / "scratch")
        item, _, claim = claim_item(host)
        started = api_action(host, "/v1/start", start_request(item))
        assert started["item"]["execution_outcome"] == "waiting_for_human"
        owner = claim["command"]["actor_id"]
        token = host.setup.tokens[owner]
    work = item["work_item_id"]
    with running_host(tmp_path) as url, sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome")
        page = browser.new_page()
        sign_in(page, url, token)
        page.get_by_role("button", name="View evidence").click()
        expect(page.get_by_label("Task clarification")).to_be_visible()
        expect(page.get_by_role("button", name="Request resume")).to_have_count(0)
        page.get_by_label("Task clarification").fill("Include the empty input in the check.")
        page.get_by_role("button", name="Submit clarification").click()
        resume = page.get_by_role("button", name="Request resume")
        expect(resume).to_be_visible()
        before = cli(tmp_path, url, owner, "/v1/status?work_item_id=" + work)
        assert before["input_revision"] == 2 and not before["input_acknowledged"]
        resume.click()
        revision = page.get_by_text("Acknowledged input revision", exact=True)
        expect(revision.locator("xpath=following-sibling::dd[1]")).to_have_text("2", timeout=15000)
        after = cli(tmp_path, url, owner, "/v1/status?run_id=" + before["run_id"])
        assert after["input_acknowledged"] and after["run_id"] == claim["binding"]["run_id"]
        assert after["acknowledged_input_revision"] == after["input_revision"] == 2
        expect(resume).to_have_count(0)
        archive(page, "clarify-resume", {"work_item_id": work, "run_id": after["run_id"],
                "input_revision": 2, "acknowledged_before_resume": before["acknowledged_input_revision"],
                "acknowledged_after_resume": 2})
        browser.close()


@E2E
@pytest.mark.sandbox
def test_browser_resumes_one_fresh_pair_after_superseding_a_finished_coder(tmp_path, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    from macp.workspace import fixture_host, review_pipeline
    from tests.macp.integration.test_fixture_host import submit

    image = os.environ["MACP_SANDBOX_IMAGE"]
    scratch = tmp_path / "scratch"

    def stop_before_review(*args, **kwargs):
        raise RuntimeError("Simulated host interruption after durable coding.")

    with fixture_host.open_fixture_service(tmp_path / "workspace.sqlite3", scratch, image=image, review_mode="accept") as host:
        owner = host.setup.members[0].user_id
        token = host.setup.tokens[owner]
        write_member_tokens(host, tmp_path / "control/member-tokens.json", execution_root=scratch)
        post, start, binding = submit(host, token, model_budget=14)
        with monkeypatch.context() as hook:
            hook.setattr(review_pipeline, "_review", stop_before_review)
            first = post("start", **start)["command"]
        assert (first["state"], first["model_requests"]) == ("uncertain", 6)
    work = start["work_item_id"]
    with running_host(tmp_path, image, review_mode="accept") as url, sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome")
        page = browser.new_page()
        sign_in(page, url, token)
        page.get_by_role("button", name="View evidence").click()
        page.get_by_label("Task clarification").fill("Explain why the final element is included.")
        page.get_by_role("button", name="Submit clarification").click()
        resume = page.get_by_role("button", name="Request resume")
        expect(resume).to_be_visible()
        before = cli(tmp_path, url, owner, "/v1/export?work_item_id=" + work)
        assert before["summary"]["waiting_reason"] == "input_superseded_resume_fresh_pair"
        assert before["delivery_target"] is None
        assert before["metrics"]["observed_model_requests"] == 6
        assert before["metrics"]["reported_model_requests"] is None
        expect(page.get_by_role("button", name="Accept delivery")).to_have_count(0)
        resume.click()
        expect(page.get_by_role("button", name="Accept delivery")).to_be_visible(timeout=90000)
        report = cli(tmp_path, url, owner, "/v1/export?work_item_id=" + work)
        assert report["summary"]["run_id"] == binding["run_id"] == before["summary"]["run_id"]
        assert report["summary"]["delivery_state"] == "in_review" and not report["summary"]["delivery_accepted"]
        assert report["delivery_target"]["input_revision"] == report["summary"]["acknowledged_input_revision"] == 2
        assert report["metrics"]["observed_model_requests"] == 13
        assert report["metrics"]["reported_model_requests"] is None
        assert report["metrics"]["wall_deadline_at"] == before["metrics"]["wall_deadline_at"]
        archive(page, "fresh-pair", {"work_item_id": work, "run_id": binding["run_id"],
                "original_coder_attempt": binding["attempt_id"], "before": before["metrics"],
                "after": report["metrics"], "target": report["delivery_target"]})
        browser.close()


@E2E
@pytest.mark.sandbox
@pytest.mark.parametrize(("scenario", "decision", "requests"), [
    ("accept", "reject", 7), ("request_changes", "accept", 14),
])
def test_reviewed_candidate_decision_in_chrome(tmp_path, scenario, decision, requests):
    from playwright.sync_api import expect, sync_playwright

    state = tmp_path / "retained"
    image = os.environ["MACP_SANDBOX_IMAGE"]
    demo = json.loads(subprocess.check_output([
        sys.executable, "-m", "macp.workspace", "demo", "--provider", "fake", "--fixture", "inclusive-sum",
        "--review-mode", scenario, "--image", image, "--retain-state", str(state),
    ], timeout=240))
    assert (demo["run_state"], demo["delivery_accepted"], demo["model_requests"]) == ("succeeded", False, requests)
    work = demo["work_item_id"]
    target = demo["delivery_target"]
    owner = demo["claim"]["command"]["actor_id"]
    tokens = read_member_tokens(state / "control/member-tokens.json")["tokens"]
    peer = next(user for user in tokens if user != owner)
    with running_host(state, image, review_mode=scenario) as url, sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome")
        page, other = browser.new_page(), browser.new_page()
        sign_in(other, url, tokens[peer])
        other.get_by_role("button", name="View evidence").click()
        expect(other.locator("#evidence")).to_have_text("Evidence is private.")
        expect(other.locator("#selection")).not_to_contain_text(target["candidate_sha256"])
        expect(other.get_by_role("button", name="Accept delivery")).to_have_count(0)
        sign_in(page, url, tokens[owner])
        page.get_by_role("button", name="View evidence").click()
        button = page.get_by_role("button", name=decision.title() + " delivery")
        expect(button).to_be_visible()
        selected = page.locator("#selection")
        status = cli(state, url, owner, "/v1/status?run_id=" + target["run_id"])
        assert status["delivery_target"] == target and status["item"]["delivery_state"] == "in_review"
        for label, key in (("Candidate SHA-256", "candidate_sha256"), ("Snapshot SHA-256", "snapshot_sha256"),
                           ("Review request", "review_request_id")):
            assert visible_field(selected, label) == target[key]
        assert visible_field(selected, "Advisory outcome") == status["review"]["claimed_outcome"]
        assert visible_field(selected, "Coder checks") == ", ".join(target["coder_check_operation_ids"])
        assert visible_field(selected, "Independent root checks") == ", ".join(target["root_check_operation_ids"])
        page.on("dialog", lambda dialog: dialog.accept())
        button.click()
        expect(selected.get_by_text("Human decision", exact=True)
               .locator("xpath=following-sibling::dd[1]")).to_have_text(decision, timeout=15000)
        report = cli(state, url, owner, "/v1/export?run_id=" + target["run_id"])
        receipt = report["last_delivery_review"]
        assert receipt["target"] == target and receipt["decision"] == decision
        assert report["summary"]["delivery_accepted"] is (decision == "accept")
        assert report["summary"]["root_state"] == "succeeded"
        archive(page, "review-" + scenario, {
            "work_item_id": work, "fixture": demo["fixture"], "image": image, "model_requests": requests,
            "tool_requests": demo["tool_requests"], "scenario": scenario, "summary": report["summary"],
            "metrics": report["metrics"], "review": report["review"], "receipt": receipt,
        })
        browser.close()
    with running_host(state, image, review_mode=scenario) as url:
        assert cli(state, url, owner, "/v1/status?work_item_id=" + work)["last_delivery_review"] == receipt
