"""Build a bounded, fresh prompt view without accepting a parent's transcript."""

from collections.abc import Mapping
from typing import Annotated

from pydantic import Field

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.decisions import Identifier, StrictContract, Text

CONTEXT_VERSION = "authorized-context/0.1"


class ArtifactPreview(StrictContract):
    """The host has already checked access before supplying this preview."""

    artifact_id: Identifier
    sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    preview: str


class Observation(StrictContract):
    """A host-approved observation, not unfiltered stdout or a private message."""

    operation_id: Identifier
    safe_summary: Text


class TaskContext(StrictContract):
    """Host-supplied assignment fields; model output cannot widen them."""

    session_id: Identifier
    objective: Text
    profile_id: Identifier
    profile_version: Annotated[str, Field(min_length=1, max_length=64)]
    input_artifact_ids: tuple[Identifier, ...]


class ProjectedContext(StrictContract):
    context_version: str = CONTEXT_VERSION
    assignment: TaskContext
    artifacts: tuple[ArtifactPreview, ...]
    recent_observations: tuple[Observation, ...]


def project_context(
    assignment: TaskContext, artifacts: Mapping[str, ArtifactPreview],
    observations: tuple[Observation, ...] = (), *, max_context_bytes: int = 12000,
) -> ProjectedContext:
    """Project only explicitly listed inputs and retain a bounded recent tail.

    Complete tool evidence belongs in host storage. A preview is never that
    evidence and its presence cannot grant filesystem or tool permissions.
    """
    if not 512 <= max_context_bytes <= 65536:
        raise ValueError("Invalid context size limit.")
    selected = []
    for artifact_id in assignment.input_artifact_ids:
        artifact = artifacts.get(artifact_id)
        if artifact is None or artifact.artifact_id != artifact_id:
            raise TurnFailure("authorized_input_unavailable")
        selected.append(artifact.model_copy(update={"preview": artifact.preview[:1024]}))
    context = ProjectedContext(
        assignment=assignment.model_copy(deep=True),
        artifacts=tuple(selected),
        recent_observations=tuple(
            item.model_copy(update={"safe_summary": item.safe_summary[:512]})
            for item in observations[-8:]
        ),
    )
    if len(context.model_dump_json().encode("utf-8")) > max_context_bytes:
        raise TurnFailure("context_limit_exceeded")
    return context
