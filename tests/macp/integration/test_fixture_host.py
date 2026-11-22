"""Authenticated pinned workspace over C's real handlers; only sandbox.run is doubled.

The last, separately marked test uses an actual local Docker engine and an
already available image. A skipped test is never evidence of isolation.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import replace

import pytest

from macp.contracts.domain import derive_operation_id
from macp.runtime.coder_proposals import is_proposal_message, read_handoff, read_patch
from macp.runtime.evidence import CheckOrigin
from macp.runtime.fixture_port import FIXTURE_CHECK_ARGV
from macp.runtime.fixture_vault import INITIAL_SHA256, PUBLIC_TEST_SHA256, VaultScope
from macp.sandbox.docker import DockerAvailability, SandboxRunResult
from macp.workspace import fixture_host as fixture
from macp.workspace.driver import ScriptedCoderProvider
from macp.workspace.service import APIError, WorkspaceService


class BoundaryDouble:
    def __init__(self, code=0, *, cleanup=True, error=None):
        self.calls = []
        self.outcome = SandboxRunResult(
            ok=code == 0 and error is None,
            exit_code=code,
            stdout="TEST DOUBLE ONLY",
            stderr="",
            timed_out=False,
            duration_ms=17,
            cleanup_ok=cleanup,
            error_code=error,
        )

    def availability(self):
        return DockerAvailability("test", "test", None, True)

    def run(self, request, *, cancellation=None):
        self.calls.append(request)
        return self.outcome


def _host(tmp_path, sandbox):
    return fixture._FixtureWorkspaceService(
        tmp_path / "database",
        tmp_path / "execution",
        sandbox,
        CheckOrigin(backend="test_double"),
    )


def submit(service, token, *, model_budget=None):
    def post(route, **body):
        return service.request(
            token, "POST", "/v1/" + route, json.dumps(body).encode()
        )["data"]

    message = post(
        "messages",
        thread_id=service.setup.thread.thread_id,
        body=fixture.FIXTURE_OBJECTIVE,
        idempotency_key="fixture-message",
    )
    item = post(
        "items",
        source_message_id=message["message_id"],
        objective=fixture.FIXTURE_OBJECTIVE,
        idempotency_key="fixture-item",
    )
    claim = post(
        "claims",
        work_item_id=item["work_item_id"],
        expected_revision=item["revision"],
        idempotency_key="fixture-claim",
        **({} if model_budget is None else {"budget": {"max_model_calls": model_budget, "max_tokens": 8192}}),
    )
    current = service.request(
        token, "GET", "/v1/item?work_item_id=" + item["work_item_id"]
    )["data"]
    start = {
        "work_item_id": item["work_item_id"],
        "expected_revision": current["revision"],
        "idempotency_key": "fixture-start",
    }
    return post, start, claim["binding"]


@pytest.mark.parametrize(("code", "verdict"), [(0, "accepted"), (1, "rejected")])
def test_composed_fixture_reaches_actual_broker_and_persisted_evidence(
    tmp_path, week02_no_network, monkeypatch, code, verdict
):
    sandbox = BoundaryDouble(code)
    with _host(tmp_path, sandbox) as service:
        token, other = service.setup.tokens.values()
        post, start, binding = submit(service, token)
        controller = service.bridge.controller
        receipt = service.bridge._receipt(service.workspace.command_for_item(start["work_item_id"]))
        commit = controller.commit_worker_turn
        decisions = []

        def observe_turn(receipt, outcome, **kwargs):
            commit(receipt, outcome, **kwargs)
            decisions.append(outcome.decision)
            if outcome.decision.kind in {"publish_artifact", "submit_handoff"}:
                graph = controller.load(receipt)
                assert graph.task.state == "running" and graph.attempt.state == "running"
                assert graph.root_task.state == "waiting_for_children"
                assert not controller.committed_stage_records(receipt)
                assert not controller.committed_handoffs(receipt)
                assert read_patch(service.runtime, graph) is not None
                assert read_handoff(service.runtime, graph) == (
                    outcome.decision if outcome.decision.kind == "submit_handoff" else None
                )

        monkeypatch.setattr(controller, "commit_worker_turn", observe_turn)
        route = "/v1/evidence?work_item_id=" + start["work_item_id"]
        assert (
            not sandbox.calls
            and not service.request(token, "GET", route)["data"]["available"]
        )
        response = post("start", **start)
        call = sandbox.calls[0]
        count = 1 if code else 2  # The root independently checks an accepted candidate.
        assert len(sandbox.calls) == count
        if count == 2:
            assert (
                sandbox.calls[1].command == call.command
                and sandbox.calls[1].files == call.files
            )
        assert call.command == FIXTURE_CHECK_ARGV and call.artifact_paths == ()
        files = call.files
        assert set(files) == {"calculator.py", "public_tests/test_calculator.py"}
        assert (
            hashlib.sha256(files["public_tests/test_calculator.py"]).hexdigest()
            == PUBLIC_TEST_SHA256
        )
        assert hashlib.sha256(files["calculator.py"]).hexdigest() != INITIAL_SHA256
        assert (
            response["command"]["decision_kind"] == "report_result"
            and response["command"]["model_requests"] == 6
        )
        turns = json.loads(fixture._TRANSCRIPT.read_bytes())["turns"]
        assert [d.kind for d in decisions] == [t["kind"] for t in turns]
        view = service.request(token, "GET", route)["data"]
        (result,) = view["coding_stages"]
        stage, handoff = result["stage"], result["handoff"]
        assert stage["verdict"] == verdict
        assert stage["check_origin"] == {"backend": "test_double", "image_id": None}
        assert (
            view["delivery_accepted"] is False
            and view["isolation_acceptance"] == "not_established"
        )
        outbox = [
            i
            for i in service.runtime.list_outbox(binding["run_id"])
            if i.kind == "execute" and i.originating_attempt_id == binding["attempt_id"]
        ]
        assert [i.payload.tool_name for i in outbox] == list(
            fixture.FIXTURE_ARGUMENT_MODELS
        )
        assert all(i.state == "delivered" for i in outbox)
        assert (
            outbox[0].payload.snapshot
            == outbox[1].payload.snapshot
            != outbox[2].payload.snapshot
        )
        assert stage["candidate_snapshot"] == outbox[2].payload.snapshot.model_dump(
            mode="json"
        )
        (check,) = handoff["checks"]
        assert (check["operation_id"], check["exit_code"], check["stdout"]) == (
            outbox[2].operation_id,
            code,
            "TEST DOUBLE ONLY",
        )
        (export,) = controller.committed_exports(receipt)
        (entry,) = export.artifacts
        graph = controller.load(receipt)
        patch, publish = read_patch(service.runtime, graph)
        intent = read_handoff(service.runtime, graph)
        (reference,) = handoff["artifact_refs"]
        assert publish == decisions[3] and intent == decisions[4]
        assert publish.args.text == turns[3]["args"]["text"]
        assert publish.args.base_revision == export.input_snapshot.snapshot_id
        assert entry.artifact.content_hash == hashlib.sha256(files["calculator.py"]).hexdigest()
        assert patch.artifact_id != entry.artifact.artifact_id and patch.content_hash != entry.artifact.content_hash
        assert reference == {
            "artifact_id": patch.artifact_id,
            "content_hash": hashlib.sha256(publish.args.text.encode()).hexdigest(),
        }
        assert intent.args.artifact_ids == decisions[5].args.artifact_ids == (patch.artifact_id,)
        assert intent.args.check_operation_ids == decisions[5].args.check_operation_ids == (check["operation_id"],)
        assert (intent.args.target_task_id, intent.args.target_agent_id) == (graph.root_task.task_id, graph.root_session.agent_id)
        assert handoff["summary"] == turns[4]["args"]["summary"] != turns[5]["args"]["summary"]
        assert handoff["proposed_next_action"] == turns[4]["args"]["proposed_next_action"]
        assert handoff["unresolved_issues"] == turns[4]["args"]["unresolved_issues"]
        assert stage["report_operation_id"] == derive_operation_id(binding["attempt_id"], 5, 0)
        assert len(controller.committed_handoffs(receipt)) == 1
        private = [i for i in service.runtime.list_outbox(binding["run_id"]) if is_proposal_message(i, graph)]
        assert len(private) == 2 and all(i.destination_id == graph.root_session.agent_id for i in private)
        if not code:
            (final,) = view["root_checks"]
            assert (
                final["operation_id"] != check["operation_id"]
                and final["verdict"] == "passed"
            )
            assert final["candidate_snapshot"] == stage["candidate_snapshot"]
            assert (
                final["check_origin"]["backend"] == "test_double"
                and final["root_final_validation"] == "not_accepted"
            )
            assert not final["delivery_accepted"] and view["run_state"] != "succeeded"
        with pytest.raises(APIError, match="scope_denied"):
            service.request(other, "GET", route)
        events = service.request(other, "GET", "/v1/events")["data"]["events"]
        assert any(
            e["kind"] == "runtime_coding_stage"
            and e["payload"]["check_backend"] == "test_double"
            for e in events
        )
        assert all(
            secret not in json.dumps(events)
            for secret in (
                check["operation_id"],
                check["stdout"],
                handoff["artifact_refs"][0]["artifact_id"],
                entry.artifact.artifact_id,
                turns[4]["args"]["summary"],
                "+++ b/calculator.py",
            )
        )
        assert post("start", **start) == response and len(sandbox.calls) == count
    with _host(tmp_path, sandbox) as restored:
        assert restored.request(token, "GET", route)["data"] == view
        assert (
            not list((tmp_path / "execution").iterdir()) and len(sandbox.calls) == count
        )
    with pytest.raises(RuntimeError):
        WorkspaceService(tmp_path / "database")


@pytest.mark.parametrize(("case", "calls", "has_intent"), [
    ("skip_submit", 5, False), ("wrong_target", 5, False),
    ("wrong_check", 6, True), ("budget_five", 5, True),
])
def test_six_turn_fixture_rejects_incomplete_or_misattributed_handoff(
    tmp_path, week02_no_network, monkeypatch, case, calls, has_intent
):
    configured = fixture._workflow
    if case != "budget_five":
        def incorrect_proposal(version):
            workflow = configured(version)
            steps = list(workflow.steps)
            if case == "skip_submit":
                del steps[4]  # Propose a fully referenced report immediately after publication.
            else:
                index = 4 if case == "wrong_target" else 5
                original = steps[index]

                def render(frame):
                    body = json.loads(original.response(frame))
                    if case == "wrong_target":
                        # A known task (the Coder itself), but not the accepted root.
                        body["args"]["target_task_id"] = binding["task_id"]
                    else:
                        # A real visible operation, but the read is not the captured check.
                        body["args"]["check_operation_ids"] = [
                            next(op for op in frame.confirmed_operation_ids if op not in frame.confirmed_check_ids)
                        ]
                    return json.dumps(body)

                steps[index] = replace(original, config_version="negative.v1", render=render)
            return replace(workflow, config_version="negative." + case, steps=tuple(steps))

        monkeypatch.setattr(fixture, "_workflow", incorrect_proposal)
    generate = ScriptedCoderProvider.single_generate
    model_calls = []

    def observed_generate(self, *args, **kwargs):
        model_calls.append(None)
        return generate(self, *args, **kwargs)

    monkeypatch.setattr(ScriptedCoderProvider, "single_generate", observed_generate)
    sandbox = BoundaryDouble()
    with _host(tmp_path, sandbox) as service:
        token = next(iter(service.setup.tokens.values()))
        post, start, binding = submit(service, token, model_budget=5 if case == "budget_five" else None)
        response = post("start", **start)
        controller = service.bridge.controller
        receipt = service.bridge._receipt(service.workspace.command_for_item(start["work_item_id"]))
        graph = controller.load(receipt)
        assert read_patch(service.runtime, graph) is not None  # The first four turns really ran.
        assert (read_handoff(service.runtime, graph) is not None) is has_intent
        assert not controller.committed_stage_records(receipt) and not controller.committed_handoffs(receipt)
        assert graph.task.state == "failed" and graph.run.state != "succeeded"
        assert response["command"]["model_requests"] == len(model_calls) == calls
        assert response["command"]["error_code"]
        if case == "skip_submit":
            assert response["command"]["error_code"] == "publication_requires_patch_and_handoff_intent"
        elif case == "budget_five":
            assert response["command"]["error_code"] == "model_budget_exhausted"
            assert service.runtime.get_operation(derive_operation_id(graph.attempt.attempt_id, 5, 0)) is None
        view = service.request(token, "GET", "/v1/evidence?work_item_id=" + start["work_item_id"])["data"]
        assert not view["available"] and not view["coding_stages"] and not view.get("root_checks")
        assert view["delivery_accepted"] is False and len(sandbox.calls) == 1  # No root run.
        assert post("start", **start) == response
        assert len(model_calls) == calls and len(sandbox.calls) == 1


@pytest.mark.parametrize(
    "case", ["unavailable", "unconfirmed_cleanup", "not_a_test_exit"]
)
def test_unavailable_or_ambiguous_check_cannot_be_scored(
    tmp_path, week02_no_network, case
):
    sandbox = BoundaryDouble(
        0 if case == "unconfirmed_cleanup" else 127,
        cleanup=case != "unconfirmed_cleanup",
    )
    if case == "unavailable":
        sandbox.outcome = replace(
            sandbox.outcome, exit_code=None, error_code="SANDBOX_UNAVAILABLE"
        )
    with _host(tmp_path, sandbox) as service:
        token = next(iter(service.setup.tokens.values()))
        post, start, _ = submit(service, token)
        response = post("start", **start)
        view = service.request(
            token, "GET", "/v1/evidence?work_item_id=" + start["work_item_id"]
        )["data"]
        assert (
            not view["coding_stages"]
            and not view["available"]
            and not view["delivery_accepted"]
        )
        assert (
            view["run_state"] != "succeeded"
            and response["command"]["decision_kind"] != "report_result"
        )
        assert post("start", **start) == response and len(sandbox.calls) == 1


def test_fixture_mode_rejects_unrelated_assignment_and_can_cancel_before_first_tool(
    tmp_path, week02_no_network
):
    sandbox = BoundaryDouble()
    with _host(tmp_path, sandbox) as service:
        token = next(iter(service.setup.tokens.values()))
        post, start, binding = submit(service, token)
        scope = VaultScope(
            run_id=binding["run_id"],
            task_id=binding["task_id"],
            attempt_id=binding["attempt_id"],
            generation=0,
        )
        message = post(
            "messages",
            thread_id=service.setup.thread.thread_id,
            body="Different task",
            idempotency_key="msg-other",
        )
        with pytest.raises(APIError, match="fixture_assignment_mismatch"):
            post(
                "items",
                source_message_id=message["message_id"],
                objective="Different task",
                idempotency_key="other",
            )
        with pytest.raises(APIError, match="fixture_assignment_mismatch"):
            post(
                "items",
                source_message_id=message["message_id"],
                objective=fixture.FIXTURE_OBJECTIVE,
                acceptance_criteria=["Run additional commands."],
                idempotency_key="other-criteria",
            )
        post(
            "cancel",
            work_item_id=start["work_item_id"],
            expected_revision=start["expected_revision"],
            idempotency_key="stop",
        )
        assert service.vault.scope_revoked(scope) and not sandbox.calls


def test_fixture_paths_keep_execution_and_credentials_disjoint(tmp_path):
    database = tmp_path / "store"
    private = tmp_path / "store.fixture-data"
    for execution, tokens in [
        (private / "work", None),
        (private, None),
        (tmp_path / "work", private / "tokens"),
    ]:
        with pytest.raises(ValueError):
            fixture.fixture_paths(database, execution, tokens)


def test_revoked_after_owner_preparation_never_submits(
    tmp_path, week02_no_network, monkeypatch
):
    sandbox = BoundaryDouble()
    with _host(tmp_path, sandbox) as service:
        token = next(iter(service.setup.tokens.values()))
        post, start, binding = submit(service, token)
        prepare = service.vault.prepare_request
        authorize = service.workspace.authorize_command
        prepared = []

        def lose_authority(request, plan):
            prepare(request, plan)
            prepared.append(request)

        monkeypatch.setattr(service.vault, "prepare_request", lose_authority)
        monkeypatch.setattr(
            service.workspace,
            "authorize_command",
            lambda command, *, for_dispatch=True: (
                not (for_dispatch and prepared)
                and authorize(command, for_dispatch=for_dispatch)
            ),
        )
        post("start", **start)
        (request,) = prepared
        assert request.run_id == binding["run_id"]
        assert service.vault.scope_revoked(VaultScope.from_request(request))
        assert service.vault.lookup_request(request) is None
        assert (
            service.runtime.get_operation(request.identity.operation_id).state
            == "pending"
            and not sandbox.calls
        )


def test_root_boundary_failure_does_not_reuse_the_successful_coder_check(
    tmp_path, week02_no_network
):
    class IndependentFailure(BoundaryDouble):
        def run(self, request, *, cancellation=None):
            observed = super().run(request, cancellation=cancellation)
            return (
                observed
                if len(self.calls) == 1
                else replace(observed, ok=False, exit_code=1, stdout="ROOT TEST DOUBLE")
            )

    sandbox = IndependentFailure()
    with _host(tmp_path, sandbox) as service:
        token = next(iter(service.setup.tokens.values()))
        post, start, _ = submit(service, token)
        response = post("start", **start)
        view = service.request(
            token, "GET", "/v1/evidence?work_item_id=" + start["work_item_id"]
        )["data"]
        assert view["coding_stages"][0]["stage"]["verdict"] == "accepted"
        (final,) = view["root_checks"]
        assert (
            final["verdict"] == "failed"
            and final["observation"]["stdout"] == "ROOT TEST DOUBLE"
        )
        assert not view["delivery_accepted"] and view["run_state"] != "succeeded"
        assert post("start", **start) == response and len(sandbox.calls) == 2


def test_image_preflight_rejects_unavailable_remote_and_unpinned(tmp_path, monkeypatch):
    monkeypatch.setattr(fixture.shutil, "which", lambda _: sys.executable)
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.invalid:1234")
    monkeypatch.setattr(
        fixture,
        "_availability",
        lambda *_: pytest.fail("Never connect to a remote daemon."),
    )
    with pytest.raises(fixture.FixtureUnavailable, match="nonlocal"):
        fixture.local_docker_executor()
    endpoint = (
        "npipe:////./pipe/dockerDesktopLinuxEngine"
        if os.name == "nt"
        else "unix:///var/run/docker.sock"
    )
    monkeypatch.setenv("DOCKER_HOST", endpoint)
    monkeypatch.setattr(
        fixture, "_availability", lambda *_: DockerAvailability(None, None, None, False)
    )
    with pytest.raises(fixture.FixtureUnavailable, match="engine_unavailable"):
        fixture.open_fixture_service(tmp_path / "db", tmp_path / "scratch")
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(
        fixture, "_availability", lambda *_: DockerAvailability("1", "1", None, True)
    )
    monkeypatch.setattr(fixture, "_docker_metadata", lambda *_, **_kw: "image:mutable")
    with pytest.raises(fixture.FixtureUnavailable, match="image_unavailable"):
        fixture.local_docker_executor()
    digest = "sha256:" + "a" * 64
    monkeypatch.setattr(fixture, "_docker_metadata", lambda *_, **_kw: digest)
    assert fixture.local_docker_executor().image == digest


@pytest.mark.sandbox
def test_original_inclusive_sum_through_real_workspace_docker(tmp_path):
    try:
        service = fixture.open_fixture_service(
            tmp_path / "db", tmp_path / "scratch",
            image=os.environ.get("MACP_SANDBOX_IMAGE", fixture.DEFAULT_IMAGE),
        )
    except fixture.FixtureUnavailable as exc:
        pytest.skip(f"real workspace fixture not run: {exc}")
    with service:
        token = next(iter(service.setup.tokens.values()))
        post, start, _ = submit(service, token)
        response = post("start", **start)
        assert response["command"]["error_code"] is None, response["command"]
        view = service.request(
            token, "GET", "/v1/evidence?work_item_id=" + start["work_item_id"]
        )["data"]
        (result,) = view["coding_stages"]
        (check,) = result["handoff"]["checks"]
        assert (
            result["stage"]["verdict"] == "accepted"
            and result["stage"]["check_origin"]["backend"] == "docker"
        )
        assert result["stage"]["check_origin"]["image_id"] == service.origin.image_id
        (final,) = view["root_checks"]
        assert (
            final["root_final_validation"] == "accepted"
            and view["run_state"] == "succeeded"
        )
        assert (
            final["operation_id"] != check["operation_id"]
            and final["observation"]["exit_code"] == 0
        )
        assert (
            "passed" in final["observation"]["stdout"]
            and not final["delivery_accepted"]
        )
        assert (
            check["exit_code"] == 0
            and "passed" in check["stdout"]
            and not check["timed_out"]
        )
        assert (
            check["checked_snapshot"] == result["stage"]["candidate_snapshot"]
            and not view["delivery_accepted"]
        )
