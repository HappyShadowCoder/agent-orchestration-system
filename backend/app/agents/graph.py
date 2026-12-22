from functools import lru_cache
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.state import AgentState
from app.agents.supervisor import hitl_escalation_node, supervisor_node
from app.agents.workers import performance_style_node, security_node, test_runner_node
from app.db.postgres import get_checkpointer


def _route_from_supervisor(state: AgentState) -> str:
    """Conditional edge router driven by SupervisorDecision.next_worker."""
    route = state.get("next_worker", "FINISH")
    if route == "FINISH":
        return END
    if route in {"security", "performance_style", "test_runner", "hitl_escalation"}:
        return route
    return END


def build_graph(checkpointer: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    """Assemble and compile the cyclic PR triage StateGraph.

    Topology:
        START -> supervisor -> {security | performance_style | test_runner | hitl_escalation | END}
        Every worker and hitl_escalation loops back to supervisor so it can decide
        the next step or synthesize the final triage report.

    Passing a PostgresSaver checkpointer persists state after every node and
    enables interrupt() / Command(resume=...) across process restarts.
    """
    builder = StateGraph(AgentState)

    builder.add_node("supervisor", supervisor_node)
    builder.add_node("security", security_node)
    builder.add_node("performance_style", performance_style_node)
    builder.add_node("test_runner", test_runner_node)
    builder.add_node("hitl_escalation", hitl_escalation_node)

    builder.add_edge(START, "supervisor")

    builder.add_conditional_edges(
        "supervisor",
        _route_from_supervisor,
        {
            "security": "security",
            "performance_style": "performance_style",
            "test_runner": "test_runner",
            "hitl_escalation": "hitl_escalation",
            END: END,
        },
    )

    # All specialist nodes and HITL return control to the Supervisor
    builder.add_edge("security", "supervisor")
    builder.add_edge("performance_style", "supervisor")
    builder.add_edge("test_runner", "supervisor")
    builder.add_edge("hitl_escalation", "supervisor")

    return builder.compile(checkpointer=checkpointer)


@lru_cache
def get_graph() -> CompiledStateGraph:
    """Return a cached compiled graph backed by the PostgreSQL checkpointer."""
    return build_graph(checkpointer=get_checkpointer())


def make_initial_state(thread_id: str, pr_title: str, diff_text: str) -> dict[str, Any]:
    """Build the initial AgentState dictionary for a new PR triage run."""
    return {
        "messages": [],
        "thread_id": thread_id,
        "pr_title": pr_title,
        "diff_text": diff_text,
        "next_worker": "security",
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
