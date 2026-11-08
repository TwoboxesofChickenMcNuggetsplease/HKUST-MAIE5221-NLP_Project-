"""Host-sealed message envelopes; message content never establishes authority."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from macp.contracts.domain import (
    ArtifactId,
    BoundedText,
    ChannelId,
    CorrelationId,
    HostRecord,
    MessageId,
    NonNegativeInt,
    PositiveInt,
    PrincipalId,
    RunId,
    TaskId,
    UtcDateTime,
)

SenderKind = Literal["human", "agent", "system"]
MessageType = Literal[
    "human_request",
    "task_proposal",
    "task_accept",
    "task_reject",
    "help_request",
    "help_reply",
    "artifact_handoff",
    "review_feedback",
    "status",
    "system_event",
]


class Message(HostRecord):
    """An immutable envelope issued by the authenticated host message broker.

    The model may propose recipients, body text, and visible references through
    a decision. The broker supplies the actual sender, run, channel sequence,
    timestamps, and accepted recipient scope after checking current grants and
    membership. Structural validity alone does not prove those checks occurred.
    """

    message_id: MessageId
    run_id: RunId
    channel_id: ChannelId
    sender_id: PrincipalId
    recipient_ids: tuple[PrincipalId, ...] = Field(min_length=1)
    sender_kind: SenderKind
    type: MessageType
    correlation_id: CorrelationId | None
    reply_to: MessageId | None
    task_id: TaskId | None
    created_at: UtcDateTime
    channel_sequence: PositiveInt
    body: BoundedText
    artifact_ids: tuple[ArtifactId, ...] = ()
    expires_at: UtcDateTime | None = None
    hop_count: NonNegativeInt = 0

    @model_validator(mode="after")
    def check_envelope_consistency(self) -> Message:
        expected_prefix = {
            "human": "user_",
            "agent": "agent_",
            "system": "host_",
        }[self.sender_kind]
        if not self.sender_id.startswith(expected_prefix):
            raise ValueError("Sender identity must match its authenticated sender kind.")
        if self.type == "human_request" and self.sender_kind != "human":
            raise ValueError("Only a human sender can originate a human request.")
        if self.type == "system_event" and self.sender_kind != "system":
            raise ValueError("Only the host can originate a system event.")
        if len(self.recipient_ids) != len(set(self.recipient_ids)):
            raise ValueError("Message recipients cannot contain duplicates.")
        if len(self.artifact_ids) != len(set(self.artifact_ids)):
            raise ValueError("Message artifact references cannot contain duplicates.")
        if self.expires_at is not None and self.expires_at <= self.created_at:
            raise ValueError("Message expiry must follow its creation time.")
        if self.reply_to == self.message_id:
            raise ValueError("A message cannot reply to itself.")
        return self


__all__ = ["Message", "MessageType", "SenderKind"]
