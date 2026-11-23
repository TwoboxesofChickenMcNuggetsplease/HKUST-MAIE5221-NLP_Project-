"""RFT-10: authenticated controls during execution, exact cleanup and late-result fencing."""

from __future__ import annotations

import json
import os
import queue
import sqlite3
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from uuid import uuid4

import pytest

from macp.contracts.domain import derive_operation_id
from macp.runtime import local_fixture_docker
from macp.runtime.evidence import CheckOrigin
from macp.runtime.fixture_port import FIXTURE_CHECK_ARGV
from macp.runtime.pilot_fixture_patch import patch_bytes
from macp.workspace import fixture_host
from macp.workspace.service import CSRF_HEADER_VALUE, WorkspaceHTTPServer
from tests.macp.integration.test_fixture_port import InertSandbox


@contextmanager
def serving(database, sandbox, origin, *, token=None, review_mode="off"):
    ready = queue.Queue()

    def run():
        try:
            with fixture_host._FixtureWorkspaceService(
                database, database.parent / "execution", sandbox, origin, review_mode=review_mode,
            ) as service, WorkspaceHTTPServer(("127.0.0.1", 0), service) as server:
                ready.put((server, token or next(iter(service.setup.tokens.values())), service.setup.thread.thread_id))
                server.serve_forever(poll_interval=0.01)
        except BaseException as exc:  # noqa: BLE001 - return owner startup/shutdown failures to the test.
            ready.put(exc)

    owner = threading.Thread(target=run, daemon=True)
    owner.start()
    value = ready.get(timeout=10)
    if isinstance(value, BaseException):
        raise value
    try:
        yield value
    finally:
        value[0].shutdown()
        owner.join(timeout=4)
        assert not owner.is_alive()
        if not ready.empty():
            raise ready.get_nowait()


def http(host, route, payload=None, *, expected=200):
    server, token, _thread = host
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=45)
    try:
        connection.request("GET" if payload is None else "POST", route,
                           body=None if payload is None else json.dumps(payload).encode(), headers={
                               "Authorization": f"Bearer {token}", "Content-Type": "application/json",
                               "X-MACP-CSRF": CSRF_HEADER_VALUE,
                           })
        response = connection.getresponse()
        body = json.loads(response.read())
        assert response.status == expected, (response.status, body)
        return body.get("data", body)
    finally:
        connection.close()


def admit(host):
    message = http(host, "/v1/messages", {"thread_id": host[2], "body": fixture_host.FIXTURE_OBJECTIVE,
                                          "idempotency_key": "fencing-message"})
    form = {"source_message_id": message["message_id"], "objective": fixture_host.FIXTURE_OBJECTIVE,
            "acceptance_criteria": list(fixture_host.FIXTURE_CRITERIA), "idempotency_key": "fencing-item"}
    item = http(host, "/v1/items", form)
    work = item["work_item_id"]
    binding = http(host, "/v1/claims", {"work_item_id": work, "expected_revision": item["revision"],
                                       "budget": {"max_model_calls": 16, "max_tokens": 8192},
                                       "idempotency_key": "fencing-claim"})["binding"]
    return work, binding, dict(form, predecessor_id=work, idempotency_key="fencing-replacement")


def item_view(host, work):
    return http(host, "/v1/item?work_item_id=" + work)


def control(host, work, key):
    return {"work_item_id": work, "expected_revision": item_view(host, work)["revision"], "idempotency_key": key}


def assert_pending(item):
    assert item["cancel_requested"] and item["cleanup_status"] == "pending"
    assert item["delivery_state"] not in {"done", "closed"} and not item["delivery_accepted"]


def stored(database, table, column, identity):
    assert (table, column) in {("operations", "operation_id"), ("attempts", "attempt_id"), ("runs", "run_id")}
    with sqlite3.connect(database) as reader:
        result = reader.execute(f"SELECT data FROM {table} WHERE {column}=?", (identity,)).fetchone()
        return None if result is None else json.loads(result[0])


class LateBoundary(InertSandbox):
    """A test-only late success; its cleanup bit is the only authoritative termination evidence."""

    def __init__(self, *, root, cleanup):
        super().__init__()
        self.target = 2 if root else 1
        self.cleanup = cleanup
        self.entered: Future[None] = Future()
        self.release = threading.Event()
        self.saw_stop = False

    def run(self, request, *, cancellation=None):
        observed = super().run(request, cancellation=cancellation)
        if len(self.calls) != self.target:
            return observed
        self.entered.set_result(None)
        assert self.release.wait(8)
        self.saw_stop = cancellation is not None and cancellation.is_cancelled()
        return replace(observed, cleanup_ok=self.cleanup)


@pytest.mark.parametrize("root", [False, True], ids=["coder", "root"])
@pytest.mark.parametrize("cleanup", [False, True], ids=["unknown", "confirmed"])
def test_http_cancel_fences_late_results_and_rechecks_unknown_cleanup_on_restart(tmp_path, root, cleanup):
    database = tmp_path / "control.sqlite3"
    origin = CheckOrigin(backend="test_double")
    sandbox = LateBoundary(root=root, cleanup=cleanup)
    with serving(database, sandbox, origin) as host, ThreadPoolExecutor(max_workers=1) as clients:
        token = host[1]
        work, binding, successor = admit(host)
        start = control(host, work, "fencing-start")
        started = clients.submit(http, host, "/v1/start", start)
        try:
            # Fixture setup precedes cancellation; leave room within the 45s HTTP timeout for cleanup.
            done, _ = wait((sandbox.entered, started), timeout=30, return_when=FIRST_COMPLETED)
            if started in done:
                pytest.fail(f"/v1/start finished before cancellation: {started.result()!r}")
            assert sandbox.entered in done, (
                f"/v1/start still pending after 30s: reached {len(sandbox.calls)}/{sandbox.target} sandbox checks"
            )
            cancel = control(host, work, "fencing-stop")
            assert_pending(http(host, "/v1/cancel", cancel))
            assert not started.done()
            http(host, "/v1/start", start, expected=409)
            http(host, "/v1/items", successor, expected=409)
        finally:
            sandbox.release.set()
        started.result(timeout=6)
        assert sandbox.saw_stop
        view = item_view(host, work)
        if cleanup:
            assert (view["cleanup_status"], view["delivery_state"], view["execution_outcome"]) == (
                "acknowledged", "closed", "cancelled")
        else:
            assert_pending(view)
        assert not view["delivery_accepted"]
        events = http(host, "/v1/events")["events"]
        stop = next(i for i, event in enumerate(events) if event["kind"] == "cancel_requested")
        # The original start still records how many model calls it observed;
        # this is bookkeeping, not a late result, handoff or successful verdict.
        assert {event["kind"] for event in events[stop + 1:]} <= {"cleanup_acknowledged", "execution_start_observed"}

    run = stored(database, "runs", "run_id", binding["run_id"])
    if root:
        with sqlite3.connect(database) as db:
            attempt_id, = db.execute("SELECT attempt_id FROM attempts WHERE task_id=?", (run["root_task_id"],)).fetchone()
        op_id = derive_operation_id(attempt_id, 0, 0)
    else:
        attempt_id = binding["attempt_id"]
        op_id = derive_operation_id(attempt_id, 2, 0)
    operation = stored(database, "operations", "operation_id", op_id)
    assert operation["state"] == ("cancelled" if cleanup else "uncertain") and operation["result"] is None
    assert run["state"] == ("cancelled" if cleanup else "cancelling")
    if root:
        attempt = stored(database, "attempts", "attempt_id", attempt_id)
        assert attempt["active_job_ids"] == ([] if cleanup else [operation["job_id"]])
    calls = len(sandbox.calls)
    with serving(database, sandbox, origin, token=token) as restarted:
        if not cleanup:
            assert_pending(item_view(restarted, work))
            assert_pending(http(restarted, "/v1/cancel", cancel))
            http(restarted, "/v1/items", successor, expected=409)
        else:
            assert item_view(restarted, work)["delivery_state"] == "closed"
        http(restarted, "/v1/start", start)
        assert len(sandbox.calls) == calls, "Neither a read, restart nor replay may resubmit the job."


def test_cancel_during_rework_reviewer_charges_late_request_but_never_commits_result(tmp_path, monkeypatch):
    from macp.workspace import review_pipeline

    entered, release = threading.Event(), threading.Event()
    provider = review_pipeline.FakeProvider
    calls = []

    class HoldSecondReview(provider):
        def single_generate(self, messages, **kwargs):
            response = super().single_generate(messages, **kwargs)
            calls.append(self.request_count)
            if len(calls) == 2:
                entered.set()
                assert release.wait(8)
            return response

    monkeypatch.setattr(review_pipeline, "FakeProvider", HoldSecondReview)
    database = tmp_path / "review.sqlite3"
    with serving(database, InertSandbox(), CheckOrigin(backend="test_double"), review_mode="request_changes") as host:
        work, binding, _ = admit(host)
        with ThreadPoolExecutor(max_workers=1) as clients:
            started = clients.submit(http, host, "/v1/start", control(host, work, "review-start"))
            try:
                # Thirteen scripted turns and two fixture checks precede this
                # boundary; their setup time is not a cancellation latency limit.
                assert entered.wait(35), started.result() if started.done() else "No live second review."
                assert_pending(http(host, "/v1/cancel", control(host, work, "review-stop")))
                assert not started.done()
            finally:
                release.set()
            started.result(timeout=6)
        assert item_view(host, work)["delivery_state"] == "closed" and calls == [1, 1]
    with sqlite3.connect(database) as db:
        states = dict(db.execute("SELECT task_id, state FROM tasks WHERE run_id=?", (binding["run_id"],)))
        assert list(states.values()).count("succeeded") == 3 and list(states.values()).count("cancelled") == 2
        assert all(json.loads(data)["revocation_state"] == "revoked" for data, in db.execute("SELECT data FROM grants"))
        root = stored(database, "runs", "run_id", binding["run_id"])["root_task_id"]
        reviewer, = (task for task, state in states.items() if state == "cancelled" and task != root)
        attempt, = db.execute("SELECT attempt_id FROM attempts WHERE task_id=?", (reviewer,)).fetchone()
        charged = [json.loads(value) for value, in db.execute("SELECT data FROM usage")]
        assert len(charged) == 14 and sum(row["attempt_id"] == attempt for row in charged) == 1
        assert db.execute("SELECT count(*) FROM operations WHERE attempt_id=?", (attempt,)).fetchone()[0] == 0


@pytest.mark.parametrize("stage", ["coder", "corrected", "reviewer"])
@pytest.mark.parametrize("observed", [False, True], ids=["orphan", "observed"])
def test_restart_requires_a_known_model_outcome_before_expiry_or_linked_replacement(
    tmp_path, monkeypatch, week02_no_network, stage, observed,
):
    from macp.runtime import engine, review_stages
    from macp.workspace import review_pipeline
    from macp.workspace.service import APIError
    from tests.macp.integration.test_fixture_host import BoundaryDouble, submit

    db, sandbox = tmp_path / "model-cleanup.sqlite3", BoundaryDouble()

    def reopen():
        return fixture_host._FixtureWorkspaceService(
            db, tmp_path / "execution", sandbox, CheckOrigin(backend="test_double"), review_mode="accept",
        )

    def interrupt(*_args, **_kwargs):
        raise RuntimeError("Injected host loss at this durable request boundary.")

    with reopen() as host:
        token = next(iter(host.setup.tokens.values()))
        post, start, binding = submit(host, token, model_budget=16)
        work = start["work_item_id"]

        def item():
            return host.workspace.work_item(work)

        next_message = post("messages", thread_id=host.setup.thread.thread_id, body="Start a separate repair.",
                            idempotency_key="model-cleanup-successor-source")
        successor = {"source_message_id": next_message["message_id"], "objective": fixture_host.FIXTURE_OBJECTIVE,
                     "predecessor_id": work, "idempotency_key": "model-cleanup-successor"}
        controller = host.bridge.controller
        route, command = "start", start
        if stage == "corrected":
            # A real correction reaches the owner after the physical response and
            # before its decision commits. The next authorized request reuses slot 0.
            ordinary = controller.run_fake_turn

            def correct(*args, **kwargs):
                check = kwargs["superseded"]

                def at_result():
                    post("clarifications", work_item_id=work, expected_revision=item().revision,
                         body="Include both endpoints.", idempotency_key="model-cleanup-correction")
                    return check()

                return ordinary(*args, **dict(kwargs, superseded=at_result))

            with monkeypatch.context() as inject:
                inject.setattr(controller, "run_fake_turn", correct)
                assert post("start", **start)["command"]["error_code"] == "input_superseded"
            route, command = "resume", {"work_item_id": work, "expected_revision": item().revision,
                                        "idempotency_key": "model-cleanup-resume"}
        with monkeypatch.context() as inject:
            if stage == "reviewer":
                inject.setattr(review_stages if observed else review_pipeline,
                               "commit" if observed else "_model_turn", interrupt)
            elif observed:
                inject.setattr(controller, "commit_worker_turn", interrupt)
            else:
                reserve = controller.reserve_turn

                def stop_after_reservation(*args, **kwargs):
                    reserve(*args, **kwargs)
                    interrupt()

                inject.setattr(controller, "reserve_turn", stop_after_reservation)
            try:
                post(route, **command)
            except APIError as error:
                assert error.status == 503
        intake = host.bridge._receipt(host.workspace.command_for_item(work))
        attempt = (review_stages.reviewer(controller, intake, 0)[3] if stage == "reviewer"
                   else host.runtime.get_attempt(binding["attempt_id"]))
        key = attempt.attempt_id + (":turn:0:corrected:1" if stage == "corrected" else ":turn:0")
        with host.runtime.transaction() as tx:
            hold = tx.get_reservation(engine.stable_id("reservation", key))
            assert hold is not None and hold.state == ("uncertain" if observed else "reserved")
            assert hold.actual_tokens is None and tx.get_operation(derive_operation_id(attempt.attempt_id, 0, 0)) is None
        with sqlite3.connect(db) as reader:
            charges = [json.loads(r[0]) for r in reader.execute("SELECT data FROM usage WHERE request_id=?", (hold.request_id,))]
            assert len(charges) == int(observed)
            assert all(c["finished_at"] and c["total_tokens"] is None and c["actual_cost"] is None for c in charges)
    with reopen() as host:
        controller = host.bridge.controller
        assert not controller._model_active
        deadline = controller.load(intake).run.wall_deadline_at

        class AfterDeadline(datetime):
            @classmethod
            def now(cls, tz=UTC):
                return deadline + timedelta(seconds=1)

        with monkeypatch.context() as clock:
            clock.setattr(engine, "datetime", AfterDeadline)
            assert controller.sweep_deadline(intake) is observed
        view = host.workspace.work_item(work)
        cancel = {"work_item_id": work, "expected_revision": view.revision, "idempotency_key": "model-cleanup-stop"}
        result = host.request(token, "POST", "/v1/cancel", json.dumps(cancel).encode())["data"]
        assert not result["delivery_accepted"]
        if observed:
            assert result["cleanup_status"] == "acknowledged" and result["delivery_state"] == "closed"
            assert host.request(token, "POST", "/v1/items", json.dumps(successor).encode())["data"]["predecessor_id"] == work
        else:
            assert_pending(result)
            with pytest.raises(APIError) as denied:
                host.request(token, "POST", "/v1/items", json.dumps(successor).encode())
            assert denied.value.status == 409
            assert controller.load(intake).run.state == "cancelling"
    if not observed:
        with reopen() as host:
            assert_pending(host.request(token, "POST", "/v1/cancel", json.dumps(cancel).encode())["data"])


@pytest.mark.sandbox
def test_public_http_cancel_stops_running_fixture_docker_and_fences_queued_reviewer(
    tmp_path, monkeypatch, labelled_containers, record_property,
):
    try:
        sandbox = fixture_host.local_docker_executor(os.getenv("MACP_SANDBOX_IMAGE", fixture_host.DEFAULT_IMAGE))
    except fixture_host.FixtureUnavailable as error:
        pytest.skip(str(error))
    nonce = uuid4()
    marker, name = f".fencing-ready-{nonce.hex}", f"macp-{nonce.hex}"
    monkeypatch.setattr(local_fixture_docker, "uuid4", lambda: nonce)
    load_script = fixture_host.scripted_fixture

    def delayed_script(fixture_id):
        script = load_script(fixture_id)
        spec = fixture_host.fixture_spec(fixture_id)
        root = Path(__file__).resolve().parents[2] / "data" / "repair_fixtures" / fixture_id
        base = {
            spec.source_path: (root / "initial" / spec.source_path).read_bytes(),
            spec.public_test: (root / spec.public_test).read_bytes(),
        }
        # The fake Coder must publish the same candidate that signals readiness in Docker.
        write = script.turns[1]["args"]["arguments"]
        write["text"] = (
            f"from pathlib import Path\nimport time\nPath({marker!r}).touch()\ntime.sleep(15)\n\n"
            + write["text"]
        )
        candidate = {**base, spec.source_path: write["text"].encode("utf-8")}
        script.turns[3]["args"]["text"] = patch_bytes(base, candidate, fixture_id=fixture_id).decode("utf-8")
        return script

    monkeypatch.setattr(fixture_host, "scripted_fixture", delayed_script)
    env = local_fixture_docker._child_environment(sandbox.endpoint)

    def docker(*args, check=True):
        return subprocess.run([str(sandbox.docker_bin), *args], env=env, capture_output=True,
                              text=True, check=check, timeout=6)

    def containers():
        return labelled_containers(docker_bin=str(sandbox.docker_bin), env=env)

    before = containers()
    container_id = None
    database = tmp_path / "docker-control.sqlite3"
    origin = CheckOrigin(backend="docker", image_id=sandbox.image)
    with serving(database, sandbox, origin, review_mode="accept") as host, ThreadPoolExecutor(max_workers=1) as clients:
        work, binding, _ = admit(host)
        start = clients.submit(http, host, "/v1/start", control(host, work, "live-start"))
        try:
            deadline = time.monotonic() + 30
            while not start.done() and time.monotonic() < deadline:
                observed = docker("inspect", "--type", "container", "--format",
                                  '{{.Id}} {{.Image}} {{index .Config.Labels "macp.sandbox"}} {{.State.Running}}',
                                  name, check=False)
                if observed.returncode == 0:
                    exact, image, label, running = observed.stdout.split()
                    assert exact not in before and image == sandbox.image and label == "1"
                    container_id = exact
                    if running == "true" and docker("exec", exact, "test", "-f", "/workspace/" + marker,
                                                     check=False).returncode == 0:
                        break
                else:
                    assert f"No such container: {name}" in observed.stderr, observed.stderr
                time.sleep(0.08)
            else:
                pytest.fail(f"The actual fixture pytest never reached its marker: {start.result() if start.done() else 'timeout'}")
            assert " ".join(FIXTURE_CHECK_ARGV) in docker("top", container_id, "-eo", "pid,args").stdout
            assert container_id in containers()
            cancel = control(host, work, "live-stop")
            stop_time = time.monotonic()
            assert_pending(http(host, "/v1/cancel", cancel))
            result = start.result(timeout=12)
            elapsed = time.monotonic() - stop_time
            view = item_view(host, work)
            assert (view["delivery_state"], view["cleanup_status"], view["execution_outcome"]) == (
                "closed", "acknowledged", "cancelled")
            assert not view["delivery_accepted"] and result["item"] == view
            after = containers()
            assert container_id not in after and not (after - before)
            op_id = derive_operation_id(binding["attempt_id"], 2, 0)
            operation = stored(database, "operations", "operation_id", op_id)
            assert operation["state"] == "cancelled" and operation["result"] is None
            with sqlite3.connect(database) as reader:
                tasks = [json.loads(row[0]) for row in reader.execute("SELECT data FROM tasks WHERE run_id=?", (binding["run_id"],))]
                assert len(tasks) == 3 and all(task["state"] == "cancelled" for task in tasks)
                grants = [json.loads(row[0]) for row in reader.execute("SELECT data FROM grants WHERE run_id=?", (binding["run_id"],))]
                assert {g["grant_id"] for g in grants if g["revocation_state"] == "revoked"} == {t["grant_id"] for t in tasks}
            assert http(host, "/v1/cancel", cancel) == view
            for key, value in {"work_item_id": work, "run_id": binding["run_id"], "coder_task_id": binding["task_id"],
                               "coder_attempt_id": binding["attempt_id"], "stopped_job_id": operation["job_id"],
                               "image": sandbox.image, "container_id": container_id, "cleanup_seconds": round(elapsed, 3),
                               "residual_container_ids": sorted(after - before)}.items():
                record_property(key, value)
        finally:
            if container_id is not None and container_id in containers():
                docker("rm", "-f", container_id)  # exact, new, image/label/name verified above
