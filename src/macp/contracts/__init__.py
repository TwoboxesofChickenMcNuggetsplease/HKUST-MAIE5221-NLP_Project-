"""Public MACP contracts, separate from private runtime state and adapters.

TaskSpec and TurnDecision are untrusted model proposals. Authoritative records
are constructed only by the host after current policy and storage checks.
Importing this package does not load credentials or execute integrations.
"""

from macp.contracts.decisions import (
    DecisionContext,
    DecisionError,
    DecisionKind,
    InvalidDecisionError,
    OperationPolicy,
    TurnDecision,
    UnauthorizedDecisionError,
    UnsupportedOperationError,
    load_operation_policy,
    parse_decision,
)
from macp.contracts.domain import (
    AgentSession,
    Artifact,
    ArtifactRef,
    Attempt,
    AttemptExitReason,
    AttemptState,
    BudgetReservation,
    Grant,
    Run,
    Task,
    TaskSpec,
    TaskState,
    Usage,
    derive_operation_id,
)
from macp.contracts.handoff import CheckEvidence, HandoffResult, OperationObservation
from macp.contracts.messages import Message
from macp.contracts.ports import (
    ExecutorPort,
    ProviderPort,
    StoragePort,
    StorageTransaction,
)

__all__ = [
    "AgentSession", "Artifact", "ArtifactRef", "Attempt", "AttemptExitReason",
    "AttemptState", "BudgetReservation", "CheckEvidence", "DecisionContext",
    "DecisionError", "DecisionKind", "ExecutorPort", "Grant", "HandoffResult",
    "InvalidDecisionError", "Message", "OperationObservation", "OperationPolicy",
    "ProviderPort", "Run", "StoragePort", "StorageTransaction", "Task", "TaskSpec",
    "TaskState", "TurnDecision", "UnauthorizedDecisionError", "UnsupportedOperationError",
    "Usage", "derive_operation_id", "load_operation_policy", "parse_decision",
]
