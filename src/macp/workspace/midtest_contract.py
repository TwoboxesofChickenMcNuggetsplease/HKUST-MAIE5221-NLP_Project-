"""Mid Test host-to-worker boundary. No Week 3 grants or Coder/Reviewer bindings."""

from __future__ import annotations

from typing import Annotated, Literal, Protocol

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from macp.workspace.midtest_b_receipt import BReceipt
from macp.workspace.midtest_roles import ROLES as SOFTWARE_ROLES
from macp.workspace.midtest_roles import Role

ROLES = SOFTWARE_ROLES
HUMANS = ("owner", "member", "outsider")
Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")]
MAX_QUESTION_BYTES = 8192
MAX_REPLY_BYTES = 16384


def _exact_text(value: str, limit: int) -> str:
    # Validate without transforming: whitespace, CRLF/LF and Unicode spelling are input identity.
    if not value.strip() or len(value.encode("utf-8")) > limit:
        raise ValueError("Expected nonblank UTF-8 text within the size limit.")
    return value


Text = Annotated[str, StringConstraints(min_length=1, max_length=2048),
                 AfterValidator(lambda value: _exact_text(value, MAX_QUESTION_BYTES))]
ReplyText = Annotated[str, StringConstraints(min_length=1, max_length=MAX_REPLY_BYTES),
                      AfterValidator(lambda value: _exact_text(value, MAX_REPLY_BYTES))]
ArtifactID = Annotated[str, StringConstraints(pattern=r"^artifact_[0-9a-f]{32}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=96)]


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, revalidate_instances="always")


class CreateGroup(Contract):
    name: Label
    members: tuple[Key, ...] = Field(default=(), max_length=len(HUMANS))
    idempotency_key: Key


class Question(Contract):
    group_id: Key
    role: Role
    text: Text
    idempotency_key: Key


class Answer(Contract):
    group_id: Key
    reply_to: Key
    text: Text
    idempotency_key: Key


class Message(Contract):
    message_id: str
    sequence: int
    question_id: str
    question_number: int
    kind: Literal["question", "answer", "role_reply"]
    author_id: str
    role: Role
    role_id: str
    reply_to: str | None
    text: ReplyText
    provider: Literal["fake", "injected", "b-mock", "hkgai", "openai-compatible"] | None = None
    hkgai: Literal["not_run", "not_verified", "http_response"] | None = None


class AuthorizedTurn(Contract):
    """Only the already-authorized group and its bounded, ordered message window."""

    group_id: str
    role: Role
    role_id: str
    message: Message
    history: tuple[Message, ...] = Field(max_length=16)
    artifact_refs: tuple[ArtifactID, ...] = Field(default=(), max_length=32)


class TextArtifact(Contract):
    name: Label
    text: Text


class AdapterReply(Contract):
    text: ReplyText | None
    artifacts: tuple[TextArtifact, ...] = Field(default=(), max_length=3)
    receipt: BReceipt | None = None


class GroupAdapter(Protocol):
    """B can implement this seam; credentials, routing, ACLs and storage stay with A."""

    def reply(self, turn: AuthorizedTurn) -> AdapterReply: ...


class FakeGroupAdapter:
    """Scripted clarification and group-visible text output, not HKGAI."""

    def reply(self, turn: AuthorizedTurn) -> AdapterReply:
        msg = turn.message
        if msg.kind == "answer":
            return AdapterReply(
                text=f"{turn.role}: I recorded the acceptance criterion for question {msg.question_number}."
            )
        return AdapterReply(
            text=f"{turn.role}: I recorded question {msg.question_number}. What acceptance criterion should we use?",
            artifacts=(TextArtifact(name=f"question-{msg.question_number}-brief.md", text=msg.text),),
        )
