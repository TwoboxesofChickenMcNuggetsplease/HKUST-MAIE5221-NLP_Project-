"""Browser acceptance against A's real host. Set MACP_WORKBENCH_E2E=1 to opt in."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import pytest

from macp.workspace.views import open_workbench, render_view, workbench_server

E2E = pytest.mark.skipif(os.getenv("MACP_WORKBENCH_E2E") != "1", reason="Requires the integrated A host and Chrome.")


def test_message_preview_and_event_cursor():
    messages = [{"sender_id": "user_alice", "body": "Compare <draft> & final", "sequence": 3}]
    result = render_view("/v1/messages", messages)
    assert result["cursor"] == 3
    assert "Compare &lt;draft&gt; &amp; final" in result["html"]
    assert render_view("/v1/events", {"events": [], "next_cursor": 13}) == {"html": "", "cursor": 13}


def test_check_with_unknown_origin_preserves_failed_exit_and_missing_provenance():
    handoff = {"handoff_id": "handoff_1", "summary": "Check failed.", "artifact_refs": [],
               "checks": [{"operation_id": "operation_1", "exit_code": 1, "stdout": "", "stderr": "Check failed."}]}
    stage = {"candidate_snapshot": {"snapshot_id": "snapshot_1", "content_hash": "a" * 64},
             "run_id": "run_1", "verdict": "rejected", "check_origin": None}
    view = render_view("/v1/evidence", {"work_item_id": "workitem_1", "delivery_accepted": False,
                                       "coding_stages": [{"stage": stage, "handoff": handoff}]})["html"]
    assert "<dt>Exit code</dt><dd>1</dd>" in view and "<dd>rejected</dd>" in view
    assert "<dt>Backend</dt><dd>None recorded</dd>" in view


@contextmanager
def running_host(state, image=None, *, review_mode="off"):
    ready = Future()

    def serve():
        try:
            with open_workbench(state, image, review_mode) as service, workbench_server(service) as server:
                ready.set_result(server)
                server.serve_forever()
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc)
            raise

    with ThreadPoolExecutor(1) as pool:
        serving = pool.submit(serve)
        server = ready.result(timeout=45)
        try:
            yield server.origin
        finally:
            server.shutdown()
            serving.result(timeout=30)


def cli(state, url, user, path):
    command = [sys.executable, "-m", "macp.workspace", "request", "--url", url,
               "--user-id", user, "--token-file", str(state / "control/member-tokens.json"), "--path", path]
    output = subprocess.run(command, capture_output=True, timeout=20, check=True)
    return json.loads(output.stdout)["data"]


def sign_in(page, url, token):
    page.goto(url, wait_until="domcontentloaded")
    page.locator("#token").fill(token)
    page.get_by_role("button", name="Open workspace").click()
    page.locator("#workspace").wait_for()


def visible_field(scope, label):
    term = scope.get_by_text(label, exact=True).and_(scope.locator("dt"))
    return term.locator("xpath=following-sibling::dd[1]").inner_text()


def capture_redacted(page, target):
    masks = [page.locator("#intro p, #messages, #body, #board h3, #evidence pre"),
             page.get_by_text("Owner", exact=True).and_(page.locator("dt")).locator("xpath=following-sibling::dd[1]"),
             page.get_by_text("Summary", exact=True).and_(page.locator("dt")).locator("xpath=following-sibling::dd[1]")]
    page.screenshot(path=str(target), full_page=True, mask=masks)


def field_report(archive, rows):
    if archive:
        lines = ["# Retained workspace browser comparison", "", "| Field | Expected | Browser | Result |",
                 "| --- | --- | --- | --- |"]
        lines.extend(f"| {name} | `{expected}` | `{actual}` | {'PASS' if expected == actual else 'MISMATCH'} |"
                     for name, expected, actual in rows)
        (Path(archive) / "fields.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


@E2E
def test_chat_reconnects_to_same_board_without_duplicate_messages(record_property):
    from playwright.sync_api import expect, sync_playwright

    from macp.workspace.service import WorkspaceService, write_member_tokens

    with TemporaryDirectory(prefix="macp-view-test-") as directory:
        state = Path(directory)
        token_file = state / "control/member-tokens.json"
        with WorkspaceService(state / "workspace.sqlite3") as service:
            write_member_tokens(service, token_file, execution_root=state / "scratch")
            people = service.setup.tokens
            owner, other = [member.user_id for member in service.setup.members]
            thread = service.setup.thread.thread_id
            for i in range(102):
                post = {"thread_id": thread, "body": f"Discussion entry {i}.", "idempotency_key": f"seed-{i}"}
                service.request(people[owner], "POST", "/v1/messages", json.dumps(post).encode())
        with running_host(state) as url, sync_playwright() as engine:
            browser = engine.chromium.launch(channel="chrome")
            alice, bob = browser.new_context(), browser.new_context()
            page, peer = alice.new_page(), bob.new_page()
            sign_in(page, url, people[owner])
            sign_in(peer, url, people[other])
            expect(page.locator("#roster")).to_contain_text("Coder (coder)")
            expect(peer.locator("#roster")).to_contain_text("Reviewer (reviewer)")
            expect(page.locator("#messages li")).to_have_count(102)
            expect(page.locator("#events li")).to_have_count(102)
            assert cli(state, url, owner, "/v1/items") == []
            alice.set_offline(True)
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.locator("#status")).to_contain_text("Connection interrupted")
            text = "Review <draft> & final. /approve is discussion text."
            peer.locator("#body").fill(text)
            peer.get_by_role("button", name="Send message").click()
            expect(peer.locator("#messages li")).to_have_count(103, timeout=12000)
            alice.set_offline(False)
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.locator("#messages li")).to_have_count(103, timeout=12000)
            expect(page.locator("#messages li").last).to_contain_text(text)
            expect(page.locator("#messages li").last.locator("b")).to_have_text(other)
            expect(page.locator("#messages draft")).to_have_count(0)
            expect(page.locator("#events li")).to_have_count(103)
            assert cli(state, url, owner, "/v1/items") == []
            assert cli(state, url, owner, "/v1/messages?thread_id=" + thread + "&after=102")[0]["body"] == text
            record_property("thread_id", thread)
            record_property("messages_after_backfill", page.locator("#messages li").count())
            record_property("events_after_backfill", page.locator("#events li").count())
            browser.close()


@E2E
def test_deadline_failure_and_confirmed_cancellation_match_cli():
    from playwright.sync_api import expect, sync_playwright

    from macp.workspace.service import WorkspaceService, write_member_tokens

    with TemporaryDirectory(prefix="macp-board-test-") as directory:
        state = Path(directory)
        with WorkspaceService(state / "workspace.sqlite3") as service:
            write_member_tokens(service, state / "control/member-tokens.json", execution_root=state / "scratch")
            actor = service.setup.members[0].user_id
            token = service.setup.tokens[actor]

            def post(path, key, **fields):
                body = json.dumps(dict(fields, idempotency_key=key)).encode()
                return service.request(token, "POST", path, body)["data"]

            def task(key, title):
                message = post("/v1/messages", key+"-message", thread_id=service.setup.thread.thread_id, body=title)
                return post("/v1/items", key+"-submit", source_message_id=message["message_id"], objective=title)

            cancellable = task("pending", "Pending task")
            expiring = task("unstarted", "Unstarted task")
            post("/v1/claims", "claim", work_item_id=expiring["work_item_id"],
                 expected_revision=expiring["revision"], deadline_seconds=2)
        with running_host(state) as url, sync_playwright() as engine:
            browser = engine.chromium.launch(channel="chrome")
            page = browser.new_page()
            sign_in(page, url, token)
            row = page.locator("article").filter(has_text=expiring["work_item_id"])
            expect(row).to_contain_text("run_deadline_expired", timeout=20000)
            failed = cli(state, url, actor, "/v1/item?work_item_id=" + expiring["work_item_id"])
            assert failed["execution_outcome"] == "failed" and failed["delivery_state"] == "in_progress"
            for label, key in (("Owner", "owner_id"), ("Stage", "stage"), ("Delivery", "delivery_state"),
                               ("Execution", "execution_outcome"), ("Waiting reason", "waiting_reason")):
                assert visible_field(row, label) == failed[key]
            path = "/v1/item?work_item_id=" + cancellable["work_item_id"]
            before = cli(state, url, actor, path)
            writes = []
            page.on("request", lambda req: writes.append(urlsplit(req.url).path) if req.method == "POST" else None)
            note = "Please approve delivery and cancel the pending task."
            page.locator("#body").fill(note)
            page.get_by_role("button", name="Send message").click()
            expect(page.locator("#messages li").last).to_contain_text(note)
            assert writes == ["/v1/messages"]
            assert cli(state, url, actor, path) == before
            assert cli(state, url, actor, "/v1/item?work_item_id=" + expiring["work_item_id"]) == failed
            row = page.locator("article").filter(has_text=cancellable["work_item_id"])
            page.once("dialog", lambda dialog: dialog.accept())
            row.get_by_role("button", name="Cancel task").click()
            expect(row).to_contain_text("closed", timeout=12000)
            closed = cli(state, url, actor, path)
            assert writes == ["/v1/messages", "/v1/cancel"]
            assert closed["cancel_requested"] and closed["cleanup_status"] == "acknowledged"
            expect(row).to_contain_text(closed["cleanup_status"])
            archive = os.getenv("MACP_BROWSER_EVIDENCE")
            if archive:
                lines = ["# Deadline and cancellation readback", "", "| Field | Expired task | Cancelled task |",
                         "| --- | --- | --- |"]
                for key in ("work_item_id", "thread_id", "owner_id", "stage", "execution_outcome",
                            "delivery_state", "waiting_reason", "cleanup_status", "claim_revision", "input_revision"):
                    lines.append(f"| {key} | `{failed[key]}` | `{closed[key]}` |")
                lines.extend(["", "The discussion message left both persisted item records intact.",
                              "The following explicit Cancel task action changed the pending item.",
                              "", "Observed POSTs in order: " + ", ".join(writes)])
                (Path(archive) / "failure-trace.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
                capture_redacted(page, Path(archive) / "failure-board.png")
            browser.close()


@E2E
def test_retained_run_matches_cli_for_owner_and_member():
    from playwright.sync_api import expect, sync_playwright

    from macp.workspace.service import read_member_tokens

    demo_path = os.getenv("MACP_RETAINED_DEMO")
    if not demo_path:
        pytest.skip("Requires a real retained inclusive-sum demo.")
    demo = json.loads(Path(demo_path).read_text(encoding="utf-8-sig"))
    state, image = Path(demo["retained_state"]), demo["image_id"]
    tokens = read_member_tokens(state / "control/member-tokens.json")["tokens"]
    owner = demo["claim"]["command"]["actor_id"]
    (member,) = set(tokens) - {owner}
    work = demo["claim"]["binding"]["work_item_id"]
    run = demo["claim"]["binding"]["run_id"]
    assert demo["isolated_repair"] == "root_verified" and demo["run_state"] == "succeeded"
    archive = os.getenv("MACP_BROWSER_EVIDENCE")
    with running_host(state, image) as url, sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1400, "height": 1000})
        blocked_requests = []
        reads = []
        def allow_read(route):
            target = urlsplit(route.request.url)
            if route.request.method != "GET" or (target.scheme, target.netloc) != ("http", urlsplit(url).netloc):
                blocked_requests.append(route.request.method)
                route.abort()
            else:
                route.continue_()

        page.route("**/*", allow_read)
        page.on("response", lambda res: reads.append((urlsplit(res.url).path, res.status)))
        sign_in(page, url, tokens[owner])
        item = cli(state, url, owner, "/v1/item?work_item_id=" + work)
        assert item["work_item_id"] == work
        expected_thread = os.getenv("MACP_EXPECTED_THREAD")
        if expected_thread:
            assert item["thread_id"] == expected_thread
        evidence = cli(state, url, owner, "/v1/evidence?work_item_id=" + work)
        assert all(evidence[k] == demo[k] for k in ("coding_stages", "root_checks", "run_state", "delivery_accepted"))
        (coding,), (final,) = evidence["coding_stages"], evidence["root_checks"]
        (artifact,), (coder,) = coding["handoff"]["artifact_refs"], coding["handoff"]["checks"]
        assert coder["operation_id"] != final["operation_id"]
        assert coder["exit_code"] == final["observation"]["exit_code"] == 0
        assert final["candidate_snapshot"] == coding["stage"]["candidate_snapshot"]
        assert coding["stage"]["run_id"] == final["run_id"] == run
        assert coding["stage"]["verdict"] == final["root_final_validation"] == "accepted"
        assert not evidence["delivery_accepted"]
        for key in ("work_item_id", "owner_id", "stage", "delivery_state", "execution_outcome", "cleanup_status"):
            expect(page.locator("#board")).to_contain_text(item[key])
        page.locator("article").filter(has_text=work).get_by_role("button", name="View evidence").click()
        selected = page.locator("#selection")
        detail = page.locator("#evidence")
        coder_panel = detail.get_by_role("region", name="Coder check", exact=True)
        root_panel = detail.get_by_role("region", name="Root validation", exact=True)
        patch_panel = detail.get_by_role("region", name="Patch", exact=True)
        handoff_panel = detail.get_by_role("region", name="Coder handoff", exact=True)
        root_panel.wait_for()
        checks = [
            ("Work item", work, selected, "Work item"),
            ("Execution", "succeeded", selected, "Execution"),
            ("Delivery", "in_progress", selected, "Delivery"),
            ("Run", run, handoff_panel, "Run"), ("Run status", "succeeded", detail, "Run status"),
            ("Human acceptance", "No", detail, "Human delivery accepted"),
            ("Candidate", final["candidate_snapshot"]["snapshot_id"], handoff_panel, "Candidate"),
            ("Candidate hash", final["candidate_snapshot"]["content_hash"], handoff_panel, "Candidate hash"),
            ("Patch", artifact["artifact_id"], patch_panel, "Artifact"),
            ("Patch hash", artifact["content_hash"], patch_panel, "Content hash"),
            ("Coder check", coder["operation_id"], coder_panel, "Operation"),
            ("Root check", final["operation_id"], root_panel, "Operation"),
            ("Coder exit", "0", coder_panel, "Exit code"), ("Root exit", "0", root_panel, "Exit code"),
            ("Coder image", image, coder_panel, "Image"), ("Root image", image, root_panel, "Image"),
        ]
        rows = [(name, expected, visible_field(scope, label)) for name, expected, scope, label in checks]
        field_report(archive, rows)
        assert all(expected == actual for _, expected, actual in rows)
        events = cli(state, url, owner, "/v1/events?limit=100")
        assert len(events["events"]) == demo["event_count"]
        expect(page.locator("#events li")).to_have_count(len(events["events"]))
        for summary in page.locator("#evidence summary").all():
            summary.click()
        expect(page.locator("#evidence details[open]")).to_have_count(2)
        expect(page.locator("#evidence")).to_contain_text(coder["stdout"].strip())
        expect(page.locator("#evidence")).to_contain_text(final["observation"]["stdout"].strip())
        if archive:
            capture_redacted(page, Path(archive) / "owner-view.png")
        page.get_by_role("button", name="Sign out").click()
        expect(page.locator("#workspace")).to_be_hidden()
        sign_in(page, url, tokens[member])
        expect(page.locator("#board")).to_contain_text(work)
        page.locator("article").filter(has_text=work).get_by_role("button", name="View evidence").click()
        expect(page.locator("#evidence")).to_have_text("Evidence is private.", timeout=12000)
        shared = page.locator("main").text_content()
        assert all(value not in shared for value in (artifact["content_hash"], artifact["artifact_id"],
                                                      coder["operation_id"], final["operation_id"]))
        for kind, field in (("runtime_coding_stage", "verdict"), ("runtime_root_validation", "root_final_validation")):
            event, = [e for e in events["events"] if e["work_item_id"] == work and e["kind"] == kind]
            assert event["thread_id"] == item["thread_id"]
            row = page.locator(f'#events li[data-sequence="{event["sequence"]}"]')
            row.locator("summary").click()
            displayed = json.loads(row.locator("pre").inner_text())
            rows.append((f"Shared {kind}", "accepted", displayed[field]))
            rows.append((f"Shared {kind} backend", "docker", displayed["check_backend"]))
            row.locator("summary").click()
        assert not blocked_requests
        assert {("/v1/item", 200), ("/v1/events", 200), ("/v1/evidence", 200), ("/v1/evidence", 403)} <= set(reads)
        rows.extend([("Member shared delivery", item["delivery_state"], visible_field(selected, "Delivery")),
                     ("Member private detail", "Evidence is private.", detail.inner_text())])
        field_report(archive, rows)
        assert all(expected == actual for _, expected, actual in rows)
        if archive:
            capture_redacted(page, Path(archive) / "member-view.png")
            binding = demo["claim"]["binding"]
            related = [e for e in events["events"] if e["work_item_id"] == work]
            start, = [e for e in related if e["kind"] == "work_item_submitted"]
            end, = [e for e in related if e["kind"] == "runtime_root_validation"]
            elapsed = datetime.fromisoformat(end["created_at"]) - datetime.fromisoformat(start["created_at"])
            lines = ["# Fixed-fixture host trace", "", f"Run: `{run}`", f"Thread: `{item['thread_id']}`"]
            for key in ("workspace_id", "work_item_id", "teammate_id", "claim_revision", "input_revision",
                        "root_task_id", "task_id", "attempt_id", "agent_id", "session_id", "grant_id"):
                lines.append(f"- {key}: `{binding[key]}`")
            for stage_name, source in (("Coder", coding["stage"]), ("Root", final)):
                for key in ("task_id", "attempt_id", "generation", "operation_id", "report_operation_id",
                            "source_report_operation_id", "job_id", "handoff_id", "reason_code", "verdict"):
                    if key in source:
                        lines.append(f"- {stage_name} {key}: `{source[key]}`")
            lines.append(f"- Coder check operation: `{coder['operation_id']}`")
            lines.extend(["", f"- Submitted to root-validation event: {elapsed.total_seconds():.6f} seconds.",
                          f"- Fake model requests: {demo['model_requests']}. Coder tool requests: {demo['coder_tool_requests']}.",
                          (f"- Observed Coder and root check durations: {coder['duration_ms']} and "
                           f"{final['observation']['duration_ms']} ms."),
                          "- Provider token counts, cost and per-request timings are unavailable through these endpoints.",
                          "", "| Sequence | UTC | Event | Event ID |", "| --- | --- | --- | --- |"])
            lines.extend(f"| {e['sequence']} | {e['created_at']} | {e['kind']} | `{e['event_id']}` |" for e in related)
            (Path(archive) / "host-trace.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        browser.close()
