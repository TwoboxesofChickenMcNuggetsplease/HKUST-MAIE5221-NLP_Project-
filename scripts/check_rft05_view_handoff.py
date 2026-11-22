"""Read a retained RFT-05 Run through A's loopback JSON API; never start work."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

from verify_rft05_backend import verified_demo

from macp.workspace.fixture_host import fixture_paths, open_fixture_service
from macp.workspace.service import WorkspaceHTTPServer, read_member_tokens


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def read_get(port, path, token):
    connection = HTTPConnection("127.0.0.1", port, timeout=7)
    try:
        connection.request("GET", path, headers={"Authorization": "Bearer " + token})
        response = connection.getresponse()
        mime = response.getheader("Content-Type")
        require(mime and mime.split(";")[0] == "application/json", "not_json")
        data = response.read(1024 * 1024 + 1)
        require(len(data) <= 1024 * 1024, "oversize_response")
        return response.status, mime, json.loads(data)
    finally:
        connection.close()


def check(evidence):
    stamp = evidence.name.removeprefix("rft05-")
    root = Path(__file__).resolve().parents[1]
    require(re.fullmatch(r"[0-9]{8}T[0-9]{12}Z", stamp) and
            evidence == root / ".macp/week-02-member-a" / ("rft05-" + stamp), "retained_evidence_required")
    state = root / ".macp" / ("rft05-state-" + stamp)
    db, scratch, tokens = state / "workspace.sqlite3", state / "scratch", state / "control/member-tokens.json"
    vault = fixture_paths(db, scratch, tokens)
    require(all(p.is_file() for p in (db, vault / "fixture-vault.sqlite3", tokens)) and
            scratch.is_dir(), "existing_private_state_required")
    demo_raw = (evidence / "fixture-demo.stdout").read_bytes()
    demo = json.loads(demo_raw)
    backend = json.loads((evidence / "results.json").read_bytes())
    image = backend["trusted_image_id"]
    binding, owner = demo["claim"]["binding"], demo["claim"]["command"]["actor_id"]
    work, run = binding["work_item_id"], binding["run_id"]
    require(backend["backend"] == "PASS" and backend["image_id"] == image and verified_demo(demo, image)
            and (backend["run_id"], backend["work_item_id"]) == (run, work)
            and Path(demo["retained_state"]) == Path(backend["retained_demo_state"]) == state,
            "not_the_original_verified_run")
    secret = read_member_tokens(tokens)["tokens"]
    require(owner in secret and len(secret) == 2, "expected_retained_members")
    (other,) = set(secret) - {owner}
    endpoints = []
    with open_fixture_service(db, scratch, image=image) as service:
        require(service.origin.image_id == image and not service.setup.tokens, "existing_pinned_host_required")
        with WorkspaceHTTPServer(("127.0.0.1", 0), service) as http, ThreadPoolExecutor(max_workers=1) as peer:
            http.timeout = 8

            def get(role, path, status=200):
                # The SQLite owner handles exactly one request on this thread;
                # no serve_forever loop, maintenance tick, scheduler, POST or start.
                remote = peer.submit(read_get, http.server_port, path, secret[owner if role == "owner" else other])
                http.handle_request()
                actual, mime, reply = remote.result(timeout=9)
                require(actual == status and reply["api_version"] == "workspace-api/1", "unexpected_response")
                endpoints.append({"role": role, "method": "GET", "path": path, "status": actual, "content_type": mime})
                return reply.get("data") if status == 200 else reply

            item_arg = "?" + urlencode({"work_item_id": work})
            item = get("owner", "/v1/item" + item_arg)
            thread = item["thread_id"]
            require(item["work_item_id"] == work and item["workspace_id"] == binding["workspace_id"]
                    and item["owner_id"] == owner and item["execution_outcome"] == demo["execution_outcome"]
                    and item["delivery_state"] != "done", "different_item")
            board = get("member", "/v1/items")
            require(item in board and sum(i["work_item_id"] == work for i in board) == 1, "board_item_mismatch")
            messages = get("member", "/v1/messages?" + urlencode({"thread_id": thread}))
            (message,) = [m for m in messages if m["message_id"] == item["source_message_id"] and m["thread_id"] == thread]
            events = get("member", "/v1/events?limit=100")["events"]
            require(len(events) == demo["event_count"], "retained_event_count_changed")
            same_item = [e for e in events if e["thread_id"] == thread and e["work_item_id"] == work]
            (coded,) = [e for e in same_item if e["kind"] == "runtime_coding_stage"]
            (ended,) = [e for e in same_item if e["kind"] == "runtime_root_validation"]
            require(coded["sequence"] < ended["sequence"] and coded["payload"]["verdict"] == "accepted"
                    and ended["payload"]["root_final_validation"] == "accepted"
                    and coded["payload"]["check_backend"] == ended["payload"]["check_backend"] == "docker",
                    "missing_shared_stage_events")
            view = get("owner", "/v1/evidence" + item_arg)
            require(view["work_item_id"] == work and view["available"] and
                    all(view[k] == demo[k] for k in ("coding_stages", "root_checks", "run_state",
                                                      "root_task_state", "delivery_accepted")), "different_private_evidence")
            denied = get("member", "/v1/evidence" + item_arg, 403)
            require(denied == {"api_version": "workspace-api/1", "error": "scope_denied"}, "unredacted_denial")
    (coding,), (final,) = view["coding_stages"], view["root_checks"]
    handoff, stage = coding["handoff"], coding["stage"]
    (patch,), (coder,) = handoff["artifact_refs"], handoff["checks"]
    shared = json.dumps([board, messages, events, denied])
    private = (patch["artifact_id"], patch["content_hash"], coder["operation_id"], final["operation_id"],
               final["job_id"], coder["stdout"], final["observation"]["stdout"], handoff["summary"])
    require(all(json.dumps(value)[1:-1] not in shared for value in private), "private_evidence_on_shared_route")
    return {
        "schema_version": "rft05-view-handoff/1", "observed_utc": datetime.now(UTC).isoformat(),
        "authorized_json": "PASS", "rendered_view": "NOT RUN", "input_demo_sha256": hashlib.sha256(demo_raw).hexdigest(),
        "work_item_id": work, "run_id": run, "thread_id": thread, "source_message_id": message["message_id"],
        "run_state": view["run_state"], "delivery_state": item["delivery_state"], "delivery_accepted": view["delivery_accepted"],
        "events_seen": len(events), "coding_event_id": coded["event_id"], "root_event_id": ended["event_id"],
        "image_id": image, "candidate_snapshot": stage["candidate_snapshot"], "patch": patch,
        "handoff_id": handoff["handoff_id"], "report_operation_id": stage["report_operation_id"],
        "coder_check_operation_id": coder["operation_id"], "root_check_operation_id": final["operation_id"],
        "coder_exit_code": coder["exit_code"], "root_exit_code": final["observation"]["exit_code"],
        "private_payloads_identical_to_demo": True, "shared_routes_redact_private_evidence": True,
        "requests": endpoints,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence_directory", type=Path)
    args = parser.parse_args()
    directory = args.evidence_directory.absolute()
    result = check(directory)
    name = "view-handoff-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + ".json"
    with (directory / name).open("x", encoding="utf-8") as target:
        json.dump(result, target, indent=2)
        target.write("\n")
    print(f"Same-run JSON PASS; rendered view NOT RUN. Evidence: {directory / name}")


if __name__ == "__main__":
    main()
