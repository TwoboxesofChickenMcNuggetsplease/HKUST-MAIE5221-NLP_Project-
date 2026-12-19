"""Trusted, bounded scripted Coder workflows; no executor or provider transport.

Callbacks are host configuration, never HTTP input or a model-selected plugin.
They receive only the current authorized prompt projection and bounded reference
sets. A callback's version must change whenever its behavior changes. Each step
prepares one fake response only after the previous durable effect is observed.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock
from typing import Annotated, Any, Literal

from pydantic import Field

from macp.adapters.fake import FakeProvider
from macp.contracts.domain import (
    AgentId,
    ArtifactRef,
    ChannelId,
    ContractModel,
    OperationId,
    ResourceId,
    SnapshotId,
    TaskId,
    UserId,
)
from macp.messaging.context import ProjectedContext

MAX_WORKFLOW_STEPS = 32
MAX_RESPONSE_BYTES = 32 * 1024
StepKind = Literal[
    "call_tool", "send_message", "ask_human", "publish_artifact", "submit_handoff", "report_result"
]


class WorkflowStepUnavailable(RuntimeError):
    """A configured callback failed without disclosing its private exception."""


class CoderStepContext(ContractModel):
    """Current worker-visible context, not a binding or a control-store handle."""

    turn_index: Annotated[int, Field(ge=0, lt=MAX_WORKFLOW_STEPS)]
    context: ProjectedContext
    owner_id: UserId
    root_task_id: TaskId
    root_agent_id: AgentId
    channel_ids: Annotated[tuple[ChannelId, ...], Field(max_length=32)]
    readable_resources: Annotated[tuple[ResourceId, ...], Field(max_length=128)]
    writable_resources: Annotated[tuple[ResourceId, ...], Field(max_length=128)]
    confirmed_operation_ids: Annotated[tuple[OperationId, ...], Field(max_length=32)]
    confirmed_check_ids: Annotated[tuple[OperationId, ...], Field(max_length=16)] = ()
    artifact_refs: Annotated[tuple[ArtifactRef, ...], Field(max_length=16)]
    base_snapshot_id: SnapshotId | None = None
    revision_round: Literal[0, 1] = 0


def _version(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", value) is not None


@dataclass(frozen=True)
class CoderWorkflowStep:
    """A versioned host callback, constrained to one declared operation kind."""

    step_id: str
    config_version: str
    kind: StepKind
    render: Callable[[CoderStepContext], str]
    tool_name: str | None = None

    def __post_init__(self) -> None:
        if (
            not _version(self.step_id)
            or not _version(self.config_version)
            or self.kind not in {
                "call_tool", "send_message", "ask_human", "publish_artifact", "submit_handoff", "report_result"
            }
            or not callable(self.render)
            or (self.kind == "call_tool" and self.tool_name not in {"fs.read", "fs.write", "python.exec"})
            or (self.kind != "call_tool" and self.tool_name is not None)
        ):
            raise ValueError("Workflow steps require explicit versions and declared operations.")

    def descriptor(self) -> dict[str, str | None]:
        return {
            "step_id": self.step_id,
            "config_version": self.config_version,
            "kind": self.kind,
            "tool_name": self.tool_name,
        }

    def response(self, context: CoderStepContext) -> str:
        try:
            response = self.render(context)
            if not isinstance(response, str) or not 1 <= len(response.encode("utf-8")) <= MAX_RESPONSE_BYTES:
                raise ValueError("Unbounded workflow response.")
            decision = json.loads(response)
            if not isinstance(decision, dict) or decision.get("kind") != self.kind:
                raise ValueError("The workflow changed its declared operation.")
            if self.kind == "call_tool" and decision.get("args", {}).get("tool_name") != self.tool_name:
                raise ValueError("The workflow changed its declared tool.")
            return response
        except Exception:  # noqa: BLE001 - host callbacks cannot disclose private exception text.
            raise WorkflowStepUnavailable("workflow_step_unavailable") from None


@dataclass(frozen=True)
class CoderWorkflowConfig:
    """An intake-pinned workflow; callback semantics are identified by version.

This is a scripted fake provider over independently injected tools. A real port
may be supplied by C; this object neither implements nor certifies isolation.
The final step must report a result or ask a human, never silently leave a live
Coder after consuming every step. Waiting or uncertain tools stop the start and
are not polled or resubmitted by this driver.
"""

    config_version: str
    steps: tuple[CoderWorkflowStep, ...]
    profile_id: str = "coder_v1"
    profile_version: str = "coder_v1"

    def __post_init__(self) -> None:
        if (
            not _version(self.config_version)
            or not _version(self.profile_id)
            or not _version(self.profile_version)
            or not isinstance(self.steps, tuple)
            or not 1 <= len(self.steps) <= MAX_WORKFLOW_STEPS
            or any(not isinstance(step, CoderWorkflowStep) for step in self.steps)
            or len({step.step_id for step in self.steps}) != len(self.steps)
            or self.steps[-1].kind not in {"report_result", "ask_human"}
        ):
            raise ValueError("Provide a bounded, versioned Coder workflow with a terminal control step.")

    def fingerprint(self) -> str:
        descriptor = {
            "driver": "scripted-coder/1",
            "config_version": self.config_version,
            "profile_id": self.profile_id,
            "profile_version": self.profile_version,
            "steps": [step.descriptor() for step in self.steps],
            "max_response_bytes": MAX_RESPONSE_BYTES,
        }
        return hashlib.sha256(json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class WorkflowStartResult:
    state: Literal["applied", "uncertain"]
    model_requests: int
    decision_kind: str | None
    error_code: str | None


class ScriptedCoderProvider(FakeProvider):
    """One owner-prepared current response, consumed once by B's public API.

The inherited provider's private queue is never read or changed. No callback,
control-store handle, token, future decision or future artifact enters this
provider. Recorded requests are bounded by the versioned workflow length.
"""

    def __init__(self, workflow_fingerprint: str, max_requests: int) -> None:
        if (
            re.fullmatch(r"[a-f0-9]{64}", workflow_fingerprint) is None
            or type(max_requests) is not int
            or not 1 <= max_requests <= MAX_WORKFLOW_STEPS
        ):
            raise ValueError("A scripted provider requires a pinned bounded workflow.")
        self._workflow_fingerprint = workflow_fingerprint
        self._workflow_max_requests = max_requests
        self._workflow_response: str | None = None
        self._workflow_requests: list[list[dict[str, Any]]] = []
        self._workflow_lock = Lock()
        super().__init__(("Unused base response; scripted turns are prepared individually.",))

    @property
    def workflow_fingerprint(self) -> str:
        return self._workflow_fingerprint

    @property
    def request_count(self) -> int:
        with self._workflow_lock:
            return len(self._workflow_requests)

    @property
    def requests(self) -> list[list[dict[str, Any]]]:
        with self._workflow_lock:
            return deepcopy(self._workflow_requests)

    def prepare_response(self, response: str) -> None:
        if not isinstance(response, str) or not 1 <= len(response.encode("utf-8")) <= MAX_RESPONSE_BYTES:
            raise ValueError("Prepare exactly one bounded response.")
        with self._workflow_lock:
            if self._workflow_response is not None or len(self._workflow_requests) >= self._workflow_max_requests:
                raise RuntimeError("The current response is already prepared or the workflow is exhausted.")
            self._workflow_response = response

    def single_generate(self, messages: list[dict], **kwargs: Any) -> str:
        with self._workflow_lock:
            if len(self._workflow_requests) >= self._workflow_max_requests:
                raise RuntimeError("The bounded workflow is exhausted.")
            # Record even a rejected attempted request, like the frozen provider.
            self._workflow_requests.append(deepcopy(messages))
            response, self._workflow_response = self._workflow_response, None
        if response is None:
            raise RuntimeError("A current authorized response was not prepared.")
        return response
