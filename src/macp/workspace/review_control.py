"""Human clarification and delivery decisions on the host's SQLite write queue.

These records live alongside, never inside, frozen runtime records. An observed
turn is not a proposal acceptance; a human decision is not a runtime verdict.
No external callback or v1 transaction runs inside an extension transaction.
"""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256

from macp.workspace.models import (
    ClarifyWorkItem,
    DeliveryReview,
    DeliveryTarget,
    InputAcknowledgement,
    Member,
    ReviewDelivery,
    WorkItem,
    WorkspaceMessage,
    utc_now,
)

CONTROL_SCHEMA = (
    (
        "CREATE TABLE collab_input_revisions ("
        "work_item_id TEXT NOT NULL REFERENCES collab_work_items(id), "
        "revision INTEGER NOT NULL CHECK(revision>1), "
        "message_id TEXT NOT NULL UNIQUE REFERENCES collab_messages(id), "
        "PRIMARY KEY(work_item_id,revision))"
    ),
    (
        "CREATE TABLE collab_input_receipts ("
        "id TEXT PRIMARY KEY, work_item_id TEXT NOT NULL REFERENCES collab_work_items(id), "
        "data TEXT NOT NULL)"
    ),
    (
        "CREATE TABLE collab_delivery_reviews ("
        "id TEXT PRIMARY KEY, work_item_id TEXT NOT NULL REFERENCES collab_work_items(id), "
        "data TEXT NOT NULL)"
    ),
)

TERMINAL_ROOT = frozenset(("succeeded", "failed", "cancelled"))
MAX_PENDING_CLARIFICATIONS = 8
RootState = Callable[[Member, str], str | None]
TargetResolver = Callable[[Member, str], DeliveryTarget | None]


def body_digest(body: str) -> str:
    return sha256(body.encode("utf-8")).hexdigest()


class ReviewControlMixin:
    """Part of WorkspaceStore; all methods execute on the storage owner."""

    def visible_item_by_run(self, member: Member, run_id: str) -> WorkItem:
        """Scoped alias for a collaborative Run; never expose or search other v1 runs."""
        from macp.workspace.store import WorkspaceAuthorizationError

        self._member(member)
        row = self._connection.execute(
            "SELECT work_item_id FROM collab_bindings WHERE run_id=?", (run_id,)
        ).fetchone()
        if row is None:
            raise WorkspaceAuthorizationError("Work item is unavailable.")
        item = self.get_item(member, row[0])
        bindings = self.bindings(item.work_item_id)
        if len(bindings) != 1 or bindings[0].run_id != run_id:
            raise WorkspaceAuthorizationError("Work item is unavailable.")
        return item

    def _root_for_control(
        self, member: Member, item: WorkItem, resolver: RootState | None
    ) -> str | None:
        from macp.workspace.store import WorkspaceConflictError

        if resolver is None:
            return item.root_state
        state = resolver(member, item.work_item_id)
        if state is None and self.bindings(item.work_item_id):
            raise WorkspaceConflictError("Current root state is unavailable.")
        return state

    def clarify(
        self,
        member: Member,
        request: ClarifyWorkItem,
        *,
        root_state: RootState | None = None,
    ) -> WorkItem:
        from macp.workspace.store import WorkspaceConflictError, new_id

        request = ClarifyWorkItem.model_validate(request)
        if not request.body.strip():
            raise ValueError("A clarification cannot be blank.")
        item = self.get_item(member, request.work_item_id)
        state = self._root_for_control(member, item, root_state)
        self.enable_week3()
        with self._write():
            current = self._member(member)
            item = self.get_item(current, request.work_item_id)
            digest, previous = self._replay(current, request, "clarify", WorkItem)
            if previous is not None:
                return previous
            if (
                item.revision != request.expected_revision
                or not self.bindings(item.work_item_id)
                or item.cancel_requested
                or item.delivery_state not in {"in_progress", "in_review"}
                or state in TERMINAL_ROOT
                or item.root_state in TERMINAL_ROOT
                or (state is None and item.execution_outcome in TERMINAL_ROOT)
            ):
                raise WorkspaceConflictError(
                    "Clarification requires unchanged, admitted, nonterminal work; "
                    "use a linked new item after the root has stopped."
                )
            # A required message may not be dropped from B's bounded prompt.
            if (
                item.input_revision - max(1, item.acknowledged_input_revision)
                >= MAX_PENDING_CLARIFICATIONS
            ):
                raise WorkspaceConflictError(
                    "Await a worker receipt before adding further input."
                )
            revision = item.input_revision + 1
            message_id = new_id("wmsg")
            event = self._event(
                self.thread(item.thread_id),
                "input_clarified",
                {
                    "input_revision": revision,
                    "message_id": message_id,
                },
                item.work_item_id,
            )
            message = WorkspaceMessage(
                workspace_id=item.workspace_id,
                thread_id=item.thread_id,
                message_id=message_id,
                sender_id=current.user_id,
                body=request.body,
                sequence=event.sequence,
                created_at=event.created_at,
            )
            self._insert(
                "messages",
                message_id,
                message,
                thread_id=item.thread_id,
                sequence=event.sequence,
            )
            self._connection.execute(
                "INSERT INTO collab_input_revisions VALUES (?,?,?)",
                (item.work_item_id, revision, message_id),
            )
            updated = item.model_copy(
                update={"input_revision": revision, "revision": item.revision + 1}
            )
            self._update("work_items", item.work_item_id, updated)
            self._remember(current, request, digest, updated)
            return updated

    def bounded_input_cursor(
        self, work_item_id: str, *, after_revision: int, input_revision: int
    ) -> int:
        """Move the cursor past old history only if the host already observed it."""
        from macp.workspace.store import WorkspaceConflictError

        window_start = input_revision - MAX_PENDING_CLARIFICATIONS
        if after_revision >= window_start:
            return after_revision
        item = self.work_item(work_item_id)
        if item is None or window_start > item.acknowledged_input_revision:
            raise WorkspaceConflictError("The prompt cannot omit unseen corrections.")
        return window_start

    def revision_inputs(
        self, member: Member, work_item_id: str, after_revision: int
    ) -> tuple[tuple[int, WorkspaceMessage], ...]:
        """Read every required original message, failing closed on a history gap."""
        from macp.workspace.store import WorkspaceConflictError

        item = self.get_item(member, work_item_id)
        if (
            type(after_revision) is not int
            or not 1 <= after_revision <= item.input_revision
        ):
            raise WorkspaceConflictError("Invalid input revision cursor.")
        if after_revision == item.input_revision:
            return ()
        rows = self._connection.execute(
            "SELECT revision,message_id FROM collab_input_revisions "
            "WHERE work_item_id=? AND revision>? AND revision<=? ORDER BY revision",
            (work_item_id, after_revision, item.input_revision),
        )
        refs = tuple((r[0], self._visible_message(member, r[1])) for r in rows)
        if tuple(r for r, _ in refs) != tuple(
            range(after_revision + 1, item.input_revision + 1)
        ):
            raise WorkspaceConflictError("The durable input history is incomplete.")
        return refs

    def acknowledge_input(
        self,
        work_item_id: str,
        *,
        run_id: str,
        task_id: str,
        attempt_id: str,
        request_id: str,
        input_revision: int,
        message_hashes: tuple[str, ...],
        after_revision: int = 1,
        projected_message_hashes: tuple[str, ...] = (),
        verify_attempt: Callable[[str, str, str, str], bool] | None = None,
    ) -> InputAcknowledgement:
        """Host-only: store the exact input observed by an admitted model request.

        A clarification arriving during a model call does not rewrite its receipt.
        The runtime must still fence the *result* against the newer revision.
        Initial bindings are checked here; additional children require a trusted
        v1 attempt/request lookup before entering the extension transaction.
        """
        from macp.workspace.store import (
            WorkspaceAuthorizationError,
            WorkspaceConflictError,
        )

        receipt = InputAcknowledgement(
            work_item_id=work_item_id,
            run_id=run_id,
            task_id=task_id,
            attempt_id=attempt_id,
            request_id=request_id,
            input_revision=input_revision,
            after_revision=after_revision,
            message_hashes=message_hashes,
            projected_message_hashes=projected_message_hashes,
        )
        bindings = self.bindings(work_item_id)
        verified_child = (
            len(bindings) == 1
            and bindings[0].run_id == run_id
            and (
                (bindings[0].task_id, bindings[0].attempt_id) == (task_id, attempt_id)
                or (
                    verify_attempt is not None
                    and verify_attempt(run_id, task_id, attempt_id, request_id) is True
                )
            )
        )
        if not verified_child:
            raise WorkspaceAuthorizationError(
                "Input observation is not bound to this execution."
            )
        self.enable_week3()
        with self._write():
            item = self.work_item(work_item_id)
            if not self.authorize_input(
                bindings[0].command_id,
                for_dispatch=False,
                input_revision=item.input_revision,
            ):
                raise WorkspaceAuthorizationError(
                    "Input observation is outside current authority."
                )
            previous = self._get("input_receipts", request_id, InputAcknowledgement)
            if previous is not None:
                if previous != receipt:
                    raise WorkspaceConflictError(
                        "A request's observed input is immutable."
                    )
                return previous
            if not (
                after_revision <= input_revision <= item.input_revision
                and after_revision <= max(1, item.acknowledged_input_revision)
                and len(message_hashes) == input_revision - after_revision
                and (
                    not projected_message_hashes
                    or len(projected_message_hashes) == len(message_hashes)
                )
            ):
                raise WorkspaceConflictError(
                    "Input acknowledgement cannot skip an unseen correction."
                )
            owner = self.member(item.workspace_id, item.owner_id)
            expected = tuple(
                body_digest(msg.body)
                for rev, msg in self.revision_inputs(
                    owner, work_item_id, after_revision
                )
                if rev <= input_revision
            )
            if expected != message_hashes:
                raise WorkspaceConflictError(
                    "Acknowledged bytes do not match the authorized thread input."
                )
            self._insert(
                "input_receipts", request_id, receipt, work_item_id=work_item_id
            )
            if item.acknowledged_input_revision < input_revision:
                self._update(
                    "work_items",
                    work_item_id,
                    item.model_copy(
                        update={
                            "acknowledged_input_revision": input_revision,
                            "revision": item.revision + 1,
                        }
                    ),
                )
                self._event(
                    self.thread(item.thread_id),
                    "input_acknowledged",
                    {
                        "input_revision": input_revision,
                        "request_id": request_id,
                    },
                    work_item_id,
                )
            return receipt

    def input_digest(self, member: Member, work_item_id: str) -> str:
        """Hash precisely the versioned task and human inputs, never the private prompt."""
        from macp.workspace.store import canonical_hash

        item = self.get_item(member, work_item_id)
        source = self._visible_message(member, item.source_message_id)
        return canonical_hash(
            {
                "work_item_id": work_item_id,
                "input_revision": item.input_revision,
                "objective": item.objective,
                "acceptance_criteria": item.acceptance_criteria,
                "source": (
                    source.message_id,
                    source.sender_id,
                    body_digest(source.body),
                ),
                "corrections": [
                    (rev, msg.message_id, msg.sender_id, body_digest(msg.body))
                    for rev, msg in self.revision_inputs(member, work_item_id, 1)
                ],
            }
        )

    def review_delivery(
        self, member: Member, request: ReviewDelivery, *, resolve_target: TargetResolver
    ) -> DeliveryReview:
        """Bind the human action to immutable, authorized, independently verified evidence.

        The authenticated thread is checked before resolving any raw evidence.
        The v1/ACL read finishes before locking extension storage; the host has
        a single write queue, and the immutable evidence and revision are pinned.
        """
        from macp.workspace.store import (
            WorkspaceAuthorizationError,
            WorkspaceConflictError,
            new_id,
        )

        request = ReviewDelivery.model_validate(request)
        self.get_item(member, request.work_item_id)
        target = resolve_target(member, request.work_item_id)
        if target is None:
            raise WorkspaceConflictError(
                "A reviewed, independently checked delivery is not available."
            )
        target = DeliveryTarget.model_validate(target)
        self.enable_week3()
        with self._write():
            current = self._member(member)
            item = self.get_item(current, request.work_item_id)
            binding = self.bindings(item.work_item_id)
            if (
                not binding
                or target.run_id != binding[0].run_id
                or target.work_item_id != item.work_item_id
                or target.claim_revision != item.claim_revision
            ):
                raise WorkspaceAuthorizationError(
                    "Delivery evidence does not belong to this claim."
                )
            digest, previous = self._replay(
                current, request, "delivery-review", DeliveryReview
            )
            if previous is not None and previous.target == target:
                return previous
            input_hash = self.input_digest(current, item.work_item_id)
            if (
                previous is not None
                or item.revision != request.expected_revision
                or item.input_revision != target.input_revision
                or item.input_revision != request.input_revision
                or (
                    request.input_sha256 is not None
                    and request.input_sha256 != input_hash
                )
                or item.acknowledged_input_revision
                < (item.input_revision if item.input_revision > 1 else 0)
                or item.cancel_requested
                or item.cleanup_status in {"pending", "blocked"}
                or item.delivery_state in {"done", "closed", "todo"}
                or item.root_state not in {None, "succeeded"}
                or request.candidate_sha256 != target.candidate_sha256
                or request.snapshot_sha256 != target.snapshot_sha256
                or set(request.check_operation_ids)
                != set(
                    target.coder_check_operation_ids + target.root_check_operation_ids
                )
            ):
                raise WorkspaceConflictError(
                    "Delivery, input, review, or check references are not current."
                )
            review = DeliveryReview(
                review_id=new_id("deliveryreview"),
                actor_id=current.user_id,
                item_revision=item.revision,
                input_sha256=input_hash,
                decision=request.decision,
                target=target,
                created_at=utc_now(),
            )
            accepted = review.decision == "accept"
            self._insert(
                "delivery_reviews",
                review.review_id,
                review,
                work_item_id=item.work_item_id,
            )
            self._update(
                "work_items",
                item.work_item_id,
                item.model_copy(
                    update={
                        "revision": item.revision + 1,
                        "stage": "complete",
                        "root_state": "succeeded",
                        "execution_outcome": "succeeded",
                        "delivery_accepted": accepted,
                        "delivery_state": "done" if accepted else "in_review",
                        "waiting_reason": None if accepted else "delivery_rejected",
                    }
                ),
            )
            # Thread membership alone is *not* an artifact ACL. Shared events
            # carry the decision but no protected artifact identifiers or hashes.
            self._event(
                self.thread(item.thread_id),
                "delivery_reviewed",
                {
                    "review_id": review.review_id,
                    "decision": review.decision,
                    "input_revision": item.input_revision,
                    "actor_id": current.user_id,
                },
                item.work_item_id,
            )
            self._remember(current, request, digest, review)
            return review

    def control_status(self, member: Member, work_item_id: str) -> dict:
        item = self.get_item(member, work_item_id)
        return {
            "item": item,
            "input_revision": item.input_revision,
            "acknowledged_input_revision": item.acknowledged_input_revision,
            "input_acknowledged": item.acknowledged_input_revision
            == item.input_revision,
            "input_sha256": self.input_digest(member, work_item_id),
            "delivery_accepted": item.delivery_accepted,
            "predecessor_id": item.predecessor_id,
        }

    def latest_delivery_review(
        self, member: Member, target: DeliveryTarget
    ) -> DeliveryReview | None:
        """Only used with a freshly authorized target; never enumerate hidden evidence."""
        item = self.get_item(member, target.work_item_id)
        if item.input_revision != target.input_revision or not self.has_resume_schema():
            return None
        row = self._connection.execute(
            "SELECT data FROM collab_delivery_reviews WHERE work_item_id=? ORDER BY rowid DESC LIMIT 1",
            (item.work_item_id,),
        ).fetchone()
        review = DeliveryReview.model_validate_json(row[0]) if row else None
        return review if review is not None and review.target == target else None

    def observed_request_metrics(self, member: Member, work_item_id: str) -> dict:
        """Count durable attempts independently of start/resume command completion."""
        from macp.workspace.resume_control import ResumeCommand
        from macp.workspace.store import WorkspaceAuthorizationError

        item = self.get_item(member, work_item_id)
        if item.owner_id != member.user_id:
            raise WorkspaceAuthorizationError(
                "Run accounting is available only to its claimant."
            )
        has_resume = self.has_resume_schema()
        receipt_tables = []
        if has_resume:
            receipt_tables.append("collab_coder_turn_inputs")
        if self._has_stage_schema():
            receipt_tables.append("collab_review_turn_receipts")

        # Older writers could leave a usage row even when the adapter never
        # sent a request. Only a matching zero-attempt receipt disqualifies it;
        # usage can commit before the turn receipt, and sent requests can fail.
        query = """SELECT COUNT(*) FROM usage
                   JOIN collab_bindings USING (run_id)
                   WHERE collab_bindings.work_item_id = ?"""
        for table in receipt_tables:
            query += f""" AND NOT EXISTS (
                SELECT 1 FROM {table} AS receipt
                WHERE receipt.request_id = usage.request_id
                  AND receipt.attempt_id = usage.attempt_id
                  AND json_extract(receipt.data, '$.identity.run_id') = usage.run_id
                  AND json_extract(receipt.data, '$.model_request.request_attempts') = 0
            )"""
        observed = self._connection.execute(query, (work_item_id,)).fetchone()[0]

        # Command totals are separate; adding them would count the same requests twice.
        start = self.start_for_item(work_item_id)
        commands = [] if start is None else [start]
        if has_resume:
            commands.extend(
                ResumeCommand.model_validate_json(row[0])
                for row in self._connection.execute(
                    "SELECT data FROM collab_resume_commands WHERE work_item_id=? ORDER BY rowid",
                    (work_item_id,),
                )
            )
        counts = [command.model_requests for command in commands]
        return {
            "observed_model_requests": observed,
            "reported_model_requests": sum(counts)
            if all(
                command.state == "applied" and command.model_requests is not None
                for command in commands
            )
            else None,
            # The fake provider records unknown token/cost usage and retains its holds.
            "total_tokens": None,
            "actual_cost": None,
        }
