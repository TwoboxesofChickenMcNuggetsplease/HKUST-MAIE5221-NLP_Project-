"""Collaboration DTOs are strict and cannot masquerade as v1 authority."""

import pytest
from pydantic import ValidationError

from macp.contracts.domain import AgentSession, BudgetRequest
from macp.workspace.models import (
    ClaimWorkItem,
    PostMessage,
    SubmitWorkItem,
    WorkItem,
)


def test_post_rejects_forged_sender_and_unknown_fields():
    payload = {"thread_id": "thread_one", "body": "Hello", "idempotency_key": "post-1"}
    for extra in (
        {"sender_id": "user_forged"},
        {"grant_id": "grant_forged"},
        {"run_id": "run_forged"},
    ):
        with pytest.raises(ValidationError):
            PostMessage(**payload, **extra)


@pytest.mark.parametrize("revision", [True, 0, -1, "1", 1.5])
def test_claim_revision_is_a_positive_integer(revision):
    with pytest.raises(ValidationError):
        ClaimWorkItem(
            work_item_id="workitem_one",
            expected_revision=revision,
            idempotency_key="claim-1",
        )


def test_default_budget_is_bounded_and_copy_is_revalidated():
    claim = ClaimWorkItem(
        work_item_id="workitem_one", expected_revision=1, idempotency_key="claim-1"
    )
    assert claim.budget.max_model_calls == 6
    for update in (
        {"deadline_seconds": 3601},
        {"expected_revision": False},
        {"budget": BudgetRequest(max_model_calls=33, max_tokens=8192)},
    ):
        with pytest.raises(ValidationError):
            claim.model_copy(update=update)


def test_extension_ids_never_become_v1_ids():
    with pytest.raises(ValidationError):
        PostMessage(thread_id="task_abc", body="Hello", idempotency_key="post-1")
    with pytest.raises(ValidationError):
        AgentSession(
            session_id="session_00000000000040008000000000000001",
            agent_id="teammate_coder",
            profile_id="coder_v1",
            profile_version="coder_v1",
            run_id="run_00000000000040008000000000000001",
            parent_agent_id=None,
            depth=0,
            grant_id="grant_00000000000040008000000000000001",
        )


def test_version_and_nonempty_acceptance_are_enforced():
    with pytest.raises(ValidationError):
        PostMessage(
            schema_version="collab/2",
            thread_id="thread_one",
            body="Hi",
            idempotency_key="x",
        )
    with pytest.raises(ValidationError):
        SubmitWorkItem(
            source_message_id="wmsg_one",
            objective="Fix",
            acceptance_criteria=(),
            idempotency_key="x",
        )


def test_todo_owner_and_cleanup_invariants():
    item = WorkItem(
        workspace_id="workspace_one",
        work_item_id="workitem_one",
        thread_id="thread_one",
        source_message_id="wmsg_one",
        teammate_id="teammate_coder",
        objective="Fix",
    )
    for update in ({"claim_revision": 1}, {"delivery_state": "closed"}):
        with pytest.raises(ValidationError):
            item.model_copy(update=update)


def test_request_json_has_no_execution_identity():
    request = SubmitWorkItem.model_validate_json(
        '{"source_message_id":"wmsg_one","objective":"Fix","idempotency_key":"x","acceptance_criteria":["Tests"]}'
    )
    assert request.acceptance_criteria == ("Tests",)
    assert request.schema_version == "collab/1"
    assert "owner_id" not in request.model_dump()
