from functools import lru_cache
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.state import AgentState
from app.agents.supervisor import hitl_escalation_node, supervisor_node
from app.agents.workers import (
    performance_style_node,
    repo_context_node,
    security_node,
    test_runner_node,
)
from app.db.postgres import get_checkpointer


def _route_from_supervisor(state: AgentState) -> str:
    """Deterministic edge router: pause for HITL when flagged, otherwise finish."""
    if state.get("next_worker") == "hitl_escalation":
        return "hitl_escalation"
    return END


def build_graph(checkpointer: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    """Assemble and compile the parallel PR triage StateGraph.

    Topology (context fetched once, then deterministic fan-out / fan-in):
        START -> repo_context ─┬─> security ──────────┐
                               ├─> performance_style ─┼─> supervisor ─┬─> hitl_escalation ─> supervisor
                               └─> test_runner ───────┘               └─> END

    `repo_context` shallow-clones the PR head once (skipped for pasted diffs) so
    all reviewers see full changed files, callers, and helper definitions.
    """
    builder = StateGraph(AgentState)

    builder.add_node("repo_context", repo_context_node)
    builder.add_node("security", security_node)
    builder.add_node("performance_style", performance_style_node)
    builder.add_node("test_runner", test_runner_node)
    builder.add_node("supervisor", supervisor_node)
    builder.add_node("hitl_escalation", hitl_escalation_node)

    builder.add_edge(START, "repo_context")

    # Parallel fan-out: all three specialists start together with shared repo_context
    builder.add_edge("repo_context", "security")
    builder.add_edge("repo_context", "performance_style")
    builder.add_edge("repo_context", "test_runner")

    # Fan-in: once all three finish, the coordinator evaluates HITL & summarizes
    builder.add_edge(["security", "performance_style", "test_runner"], "supervisor")

    builder.add_conditional_edges(
        "supervisor",
        _route_from_supervisor,
        {
            "hitl_escalation": "hitl_escalation",
            END: END,
        },
    )

    # After human approval/rejection resumes, return to coordinator to finalize
    builder.add_edge("hitl_escalation", "supervisor")

    return builder.compile(checkpointer=checkpointer)


@lru_cache
def get_graph() -> CompiledStateGraph:
    """Return a cached compiled graph backed by the PostgreSQL checkpointer."""
    return build_graph(checkpointer=get_checkpointer())


def make_initial_state(
    thread_id: str,
    pr_title: str,
    diff_text: str,
    repo_full_name: str | None = None,
    pr_number: int | None = None,
) -> dict[str, Any]:
    """Build the initial AgentState dictionary for a new PR triage run."""
    return {
        "messages": [],
        "thread_id": thread_id,
        "pr_title": pr_title,
        "diff_text": diff_text,
        "repo_full_name": repo_full_name,
        "pr_number": pr_number,
        "repo_context": None,
        "next_worker": "supervisor",
        "iteration_count": 0,
        "confidence_score": 1.0,
        "security_findings": [],
        "style_findings": [],
        "test_results": None,
        "requires_hitl": False,
        "hitl_reason": None,
        "hitl_severity": None,
        "proposed_action": None,
        "human_decision": None,
        "human_feedback": None,
        "final_summary": None,
        "review_overview": None,
    }
