"""Mid Test host-to-worker boundary. No Week 3 grants or Coder/Reviewer bindings."""

from __future__ import annotations

from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Role = Literal["lead", "dev", "qa", "release"]
ROLES: tuple[Role, ...] = ("lead", "dev", "qa", "release")
HUMANS = ("owner", "member", "outsider")
Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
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
    text: str
    provider: Literal["fake", "injected"] | None = None
    hkgai: Literal["not_run", "not_verified"] | None = None


class AuthorizedTurn(Contract):
    """Only the already-authorized group and its bounded, ordered message window."""

    group_id: str
    role: Role
    role_id: str
    message: Message
    history: tuple[Message, ...] = Field(max_length=16)


class TextArtifact(Contract):
    name: Label
    text: Text


class AdapterReply(Contract):
    text: Text
    artifacts: tuple[TextArtifact, ...] = Field(default=(), max_length=3)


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
