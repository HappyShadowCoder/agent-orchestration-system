from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages

WorkerRoute = Literal[
    "security",
    "performance_style",
    "test_runner",
    "hitl_escalation",
    "FINISH",
]


class AgentState(TypedDict):
    """Shared state passed between every node in the LangGraph PR triage workflow.

    In LangGraph, each node receives this dictionary and returns a partial dict
    with only the keys it wants to update. PostgresSaver snapshots this entire
    state after every node so interrupted runs can resume seamlessly.
    """

    # add_messages is a LangGraph reducer: returned messages are appended, not overwritten
    messages: Annotated[list[BaseMessage], add_messages]

    # --- Input & Identity ---
    thread_id: str
    pr_title: str
    diff_text: str
    repo_full_name: str | None
    pr_number: int | None
    # AST-guided full changed files, callers, and referenced helper definitions
    repo_context: str | None

    # --- Supervisor Routing & Guardrails ---
    next_worker: WorkerRoute
    iteration_count: int
    confidence_score: float

    # --- Specialist Worker Outputs ---
    security_findings: list[dict[str, Any]]
    style_findings: list[dict[str, Any]]
    test_results: dict[str, Any] | None

    # --- Human-in-the-Loop (HITL) Escalation ---
    requires_hitl: bool
    hitl_reason: str | None
    hitl_severity: str | None
    proposed_action: str | None
    human_decision: Literal["approved", "rejected"] | None
    human_feedback: str | None

    # --- Final Output ---
    final_summary: str | None
    review_overview: dict[str, Any] | None
