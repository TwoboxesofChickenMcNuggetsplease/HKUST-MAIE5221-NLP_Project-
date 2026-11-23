"""The RFT-12 control is a real root worker, not a hidden one-child run."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.domain import BudgetRequest, ScopeRequest
from macp.runtime.engine import (
    AdmissionInput,
    RuntimeBlocked,
    RuntimeController,
    stable_id,
)
from macp.runtime.evidence import CheckOrigin
from macp.storage.sqlite_store import ConflictError, SQLiteStore
from macp.workspace.bridge import WorkspaceBridge, _ContextHost
from macp.workspace.fixture_host import (
    PILOT_BUDGET,
    PILOT_WALL_SECONDS,
    _FixtureWorkspaceService,
)
from macp.workspace.single_root import (
    SingleRootBinding,
    SingleRootProjection,
    project_single,
)
from macp.workspace.store import WorkspaceStore
from macp.workspace.teammates import TeammateBinding
from tests.macp.integration.test_fixture_host import BoundaryDouble
from tests.macp.integration.test_parent_child_flow import make_work


def _input() -> AdmissionInput:
    return AdmissionInput(
        project_id=stable_id("project", "single"),
        owner_id=stable_id("user", "single"),
        intake_key="single-control",
        request_hash="a" * 64,
        objective="Repair the public fixture.",
        acceptance_criteria=("Show captured checks.",),
        budget=BudgetRequest(max_model_calls=2, max_tokens=256),
        deadline_at=datetime.now(UTC) + timedelta(minutes=10),
    )


def test_single_has_exactly_one_worker_and_direct_request_hold(tmp_path: Path):
    with SQLiteStore(tmp_path / "control.db") as store:
        controller = RuntimeController(store)
        controller.single_root = True
        inputs = _input()
        graph = controller.admit(inputs)
        assert controller.admit(inputs) == graph
        assert graph.single_root and graph.allocation is None
        assert graph.session == graph.root_session and graph.session.depth == 0
        assert (
            graph.session.profile_id == "coder_v1"
            and graph.session.parent_agent_id is None
        )
        assert graph.task == graph.root_task and graph.task.parent_task_id is None
        assert (
            graph.grant == graph.root_grant
            and graph.grant.delegable_subset == ScopeRequest()
        )
        assert graph.attempt == graph.root_attempt
        assert len(controller.execution_members(graph)) == 1
        assert not controller.review_children(graph.intake)
        key = controller._key(inputs.project_id, inputs.owner_id, inputs.intake_key)
        with store.transaction() as tx:
            for role in ("coder", "reviewer", "rework_coder", "rework_reviewer"):
                scope = f"{key}:{role}"
                assert tx.get_task(stable_id("task", scope)) is None
                assert tx.get_reservation(stable_id("reservation", scope)) is None
        started = controller.start(graph.intake)
        assert (
            started.root_task.state == "running"
            and started.root_session.state == "active"
        )
        request = controller.reserve_turn(graph.intake, 0)
        with store.transaction() as tx:
            hold = tx.get_reservation(request.budget_reservation_id)
        assert hold.root_ledger_id == graph.run.root_ledger_id
        assert hold.task_id == request.task_id == graph.root_task.task_id
        assert hold.parent_reservation_id is None and hold.kind == "model_request"
        assert hold.reserved_maximum == BudgetRequest(max_model_calls=1, max_tokens=128)
        with pytest.raises(RuntimeBlocked, match="uncertain"):
            controller.reserve_turn(graph.intake, 0)
        restarted = RuntimeController(store)
        restarted.single_root = True
        assert not restarted.cancel(
            graph.intake
        )  # A reserved, unobserved root call is not stopped.
        assert restarted.load(graph.intake).run.state == "cancelling"


def test_single_mode_is_pinned_and_fails_without_a_child(tmp_path: Path):
    with SQLiteStore(tmp_path / "control.db") as store:
        controller = RuntimeController(store)
        inputs = _input()
        controller.single_root = True
        graph = controller.admit(inputs)
        with pytest.raises(ConflictError):
            RuntimeController(store).admit(inputs)
        controller.fixed_review = True
        with pytest.raises(RuntimeBlocked, match="single_root_requires_only_coder"):
            controller.admit(inputs)
        controller.fixed_review = False
        controller.start(graph.intake)
        with pytest.raises(RuntimeBlocked, match="budget_exhausted"):
            controller.reserve_turn(
                graph.intake, 0, observed_requests=inputs.budget.max_model_calls
            )
        failed = controller.load(graph.intake)
        assert failed.run.state == failed.root_task.state == "failed"
        assert failed.root_attempt.error_code == "model_budget_exhausted"
        assert not controller.single_final_records(graph.intake)


def test_single_cancels_queued_root_and_revokes_its_grant(tmp_path: Path):
    with SQLiteStore(tmp_path / "control.db") as store:
        controller = RuntimeController(store)
        controller.single_root = True
        graph = controller.admit(_input())
        assert controller.cancel(graph.intake)
        current = controller.load(graph.intake)
        assert current.run.state == current.task.state == "cancelled"
        assert current.attempt.exit_reason == "cancelled"
        assert current.grant.revocation_state == "revoked"
        assert not controller.authorized(graph.intake, runnable=True)


def test_single_root_binding_projects_only_its_frozen_source_and_real_request(
    tmp_path: Path,
):
    path = tmp_path / "worker.db"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        _, item, command = make_work(workspace)
        bridge = WorkspaceBridge(runtime, workspace)
        bridge.controller.single_root = True
        bridge.reconcile(command.command_id)
        binding = bridge.start(item.work_item_id)
        assert isinstance(binding, SingleRootBinding)
        # New topology does not loosen the retained Week 2 child contract.
        with pytest.raises(ValueError):
            TeammateBinding.model_validate(binding.model_dump())
        with pytest.raises(ValueError):
            binding.model_copy(
                update={
                    "task": binding.task.model_copy(
                        update={"parent_task_id": binding.task.task_id}
                    )
                }
            )
        with pytest.raises(ValueError):
            binding.model_copy(
                update={
                    "teammate": binding.teammate.model_copy(update={"role": "reviewer"})
                }
            )
        with pytest.raises(ValueError):
            binding.model_copy(
                update={
                    "grant": binding.grant.model_copy(
                        update={"issuer_id": binding.session.agent_id}
                    )
                }
            )
        scope = _ContextHost(bridge, binding)
        projected = bridge._worker_projection(binding)
        assert (
            isinstance(projected, SingleRootProjection) and projected.binding == binding
        )
        assert (
            json.loads(projected.context.assignment.objective)["thread_messages"][0][
                "body"
            ]
            == scope.message.body
        )
        with pytest.raises(TurnFailure, match="single_root_frozen_inputs_required"):
            project_single(
                binding,
                host=scope,
                source=scope.source.model_copy(update={"input_revision": 100}),
                observation_ids=(),
            )
        with pytest.raises(TurnFailure, match="authorized_observation_unavailable"):
            project_single(
                binding,
                host=scope,
                source=scope.source,
                observation_ids=("operation_" + "e" * 64,),
            )
        result = bridge.run_fake_turn(
            item.work_item_id,
            json.dumps(
                {
                    "kind": "ask_human",
                    "args": {
                        "question": "Confirm the input.",
                        "answer_contract": "Text.",
                        "deadline_seconds": 60,
                    },
                }
            ),
        )
        assert result.error_code is None and result.request_record.request_attempts == 1
        assert result.identity.task_id == binding.run.root_task_id
        assert runtime.get_task(binding.run.root_task_id).state == "waiting_for_human"


@pytest.mark.parametrize(
    ("fixture", "code"), [("inclusive-sum", 0), ("display-name", 1)]
)
def test_single_checks_the_exact_candidate_once_and_never_promotes_a_double(
    tmp_path, fixture, code
):
    sandbox = BoundaryDouble(code)
    with _FixtureWorkspaceService(
        tmp_path / "db",
        tmp_path / "execution",
        sandbox,
        CheckOrigin(backend="test_double"),
        fixture_id=fixture,
        pilot_mode="single",
    ) as host:
        token = next(iter(host.setup.tokens.values()))

        def post(route, **body):
            return host.request(
                token, "POST", "/v1/" + route, json.dumps(body).encode()
            )["data"]

        msg = post(
            "messages",
            thread_id=host.setup.thread.thread_id,
            body=host.spec.objective,
            idempotency_key="single-msg",
        )
        item = post(
            "items",
            source_message_id=msg["message_id"],
            objective=host.spec.objective,
            idempotency_key="single-item",
        )
        work_id = item["work_item_id"]
        binding = post(
            "claims",
            work_item_id=work_id,
            expected_revision=item["revision"],
            budget=PILOT_BUDGET.model_dump(),
            deadline_seconds=PILOT_WALL_SECONDS,
            idempotency_key="single-claim",
        )["binding"]
        item = host.request(token, "GET", "/v1/item?work_item_id=" + work_id)["data"]
        result = post(
            "start",
            work_item_id=work_id,
            expected_revision=item["revision"],
            idempotency_key="single-start",
        )["command"]
        assert (
            result["model_requests"] == 5 and result["decision_kind"] == "report_result"
        ), result
        controller = host.bridge.controller
        receipt = host.bridge._receipt(host.workspace.command_for_item(work_id))
        graph = controller.load(receipt)
        assert graph.attempt.attempt_id == binding["attempt_id"]
        assert (
            graph.run.state == graph.task.state == "failed"
        )  # A test double is not acceptance.
        assert (
            len(sandbox.calls) == 1 and sandbox.calls[0].command == host.spec.check_argv
        )
        (stage,) = controller.committed_stage_records(receipt)
        (final,) = controller.single_final_records(receipt)
        assert stage.verdict == ("rejected" if code else "accepted")
        assert (
            final.root_final_validation == "not_accepted"
            and final.observation.exit_code == code
        )
        assert (final.operation_id,) == stage.required_check_ids
        assert final.candidate_snapshot == stage.candidate_snapshot
        assert (
            final.task_id == graph.root_task.task_id
            and final.attempt_id == graph.root_attempt.attempt_id
        )
        assert (
            len(
                [
                    i
                    for i in host.runtime.list_outbox(graph.run.run_id)
                    if i.kind == "execute"
                ]
            )
            == 3
        )
