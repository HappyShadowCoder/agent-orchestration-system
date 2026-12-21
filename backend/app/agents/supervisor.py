import logging
from typing import Literal

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from app.agents.state import AgentState, WorkerRoute
from app.runtime_settings import get_effective_settings as get_settings
from app.db.chroma import store_episodic_memory
from app.db.postgres import EscalationRequest, PRRun, SessionLocal
from app.llm import get_supervisor_llm

logger = logging.getLogger(__name__)


class SupervisorDecision(BaseModel):
    """Structured routing decision returned by the Supervisor LLM."""

    next_worker: WorkerRoute = Field(
        description="Which specialist to run next, 'hitl_escalation', or 'FINISH'."
    )
    confidence_score: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence (0.0 - 1.0) that the current triage state is clear.",
    )
    reasoning: str = Field(description="Brief explanation for choosing next_worker.")
    final_summary: str | None = Field(
        default=None,
        description="Required when next_worker is 'FINISH'. Concise markdown PR triage report.",
    )


def supervisor_node(state: AgentState) -> dict:
    """Supervisor Agent: orchestrates workers, enforces iteration limits, and triggers HITL."""
    settings = get_settings()
    iteration = state.get("iteration_count", 0) + 1

    # 1. Hard guardrail: stop if max iterations reached
    if iteration > settings.max_iterations:
        summary = (
            f"PR Triage reached max iterations ({settings.max_iterations}). "
            f"Security findings: {len(state.get('security_findings', []))}, "
            f"Style notes: {len(state.get('style_findings', []))}."
        )
        return {
            "next_worker": "FINISH",
            "iteration_count": iteration,
            "final_summary": summary,
            "messages": [AIMessage(name="supervisor", content=f"[Supervisor] {summary}")],
        }

    # 2. Deterministic HITL gate: if a worker flagged critical risk and no human has decided yet
    if state.get("requires_hitl") and not state.get("human_decision"):
        return {
            "next_worker": "hitl_escalation",
            "iteration_count": iteration,
            "messages": [
                AIMessage(
                    name="supervisor",
                    content=f"[Supervisor] Escalating to human review: {state.get('hitl_reason')}",
                )
            ],
        }

    # 3. Ask Supervisor LLM which worker should run next (or FINISH)
    llm = get_supervisor_llm().with_structured_output(SupervisorDecision)
    status_snapshot = {
        "pr_title": state["pr_title"],
        "security_done": bool(state.get("security_findings") is not None and any(
            getattr(m, "name", None) == "security_agent" for m in state.get("messages", [])
        )),
        "security_count": len(state.get("security_findings", [])),
        "style_done": any(
            getattr(m, "name", None) == "performance_style_agent" for m in state.get("messages", [])
        ),
        "style_count": len(state.get("style_findings", [])),
        "tests_done": state.get("test_results") is not None,
        "test_status": (state.get("test_results") or {}).get("status"),
        "human_decision": state.get("human_decision"),
        "human_feedback": state.get("human_feedback"),
    }

    decision: SupervisorDecision = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are the Lead Engineering Supervisor triaging a Pull Request.\n"
                    "Available workers:\n"
                    "- 'security': static + LLM security scan\n"
                    "- 'performance_style': ChromaDB coding-guideline & performance review\n"
                    "- 'test_runner': sandboxed pytest execution\n"
                    "Run any worker that has not completed yet (security_done, style_done, tests_done). "
                    "Once all three are done (and any human_decision is recorded), return 'FINISH' "
                    "with a clear markdown `final_summary`."
                )
            ),
            HumanMessage(content=f"Current workflow status:\n{status_snapshot}"),
        ]
    )

    # Low-confidence escalation check
    if (
        decision.next_worker != "FINISH"
        and decision.confidence_score < settings.hitl_confidence_threshold
        and not state.get("human_decision")
    ):
        return {
            "next_worker": "hitl_escalation",
            "iteration_count": iteration,
            "confidence_score": decision.confidence_score,
            "requires_hitl": True,
            "hitl_severity": "medium",
            "hitl_reason": f"Low supervisor confidence ({decision.confidence_score:.2f}): {decision.reasoning}",
            "proposed_action": f"Confirm next step ({decision.next_worker}) for PR '{state['pr_title']}'",
            "messages": [AIMessage(name="supervisor", content=f"[Supervisor] Low confidence; escalating.")],
        }

    updates: dict = {
        "next_worker": decision.next_worker,
        "iteration_count": iteration,
        "confidence_score": decision.confidence_score,
        "messages": [
            AIMessage(
                name="supervisor",
                content=f"[Supervisor -> {decision.next_worker}] {decision.reasoning}",
            )
        ],
    }

    if decision.next_worker == "FINISH":
        final_text = decision.final_summary or decision.reasoning
        updates["final_summary"] = final_text
        # Store completed review summary in ChromaDB episodic memory for future PRs.
        # Guard so a transient vector-store error never drops the finished review.
        try:
            store_episodic_memory(
                thread_id=state["thread_id"],
                summary=f"PR '{state['pr_title']}': {final_text}",
                metadata={
                    "thread_id": state["thread_id"],
                    "human_decision": state.get("human_decision") or "auto",
                },
            )
        except Exception as exc:
            logger.warning("Failed to store episodic memory for %s: %s", state["thread_id"], exc)

    return updates


def hitl_escalation_node(state: AgentState) -> dict:
    """Pause the workflow via LangGraph interrupt() until a human approves or rejects.

    IMPORTANT LangGraph behavior: When a paused graph is resumed with Command(resume=...),
    LangGraph re-executes this node from the top. So we check Postgres first to avoid
    creating duplicate EscalationRequest rows on resume.
    """
    thread_id = state["thread_id"]
    reason = state.get("hitl_reason") or "Manual review requested by Supervisor."
    severity = state.get("hitl_severity") or "critical"
    proposed_action = state.get("proposed_action") or "Approve or reject PR triage action."

    db = SessionLocal()
    try:
        pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
        # Idempotency check across ALL statuses (not just "pending"):
        # FastAPI marks the ticket approved/rejected BEFORE Celery calls Command(resume=...).
        # When LangGraph re-enters this node from the top on resume, matching by (thread_id, reason)
        # prevents inserting a stale duplicate "pending" ticket.
        existing = (
            db.query(EscalationRequest)
            .filter(
                EscalationRequest.thread_id == thread_id,
                EscalationRequest.reason == reason,
            )
            .first()
        )
        if not existing and pr_run:
            pr_run.status = "awaiting_human"
            db.add(
                EscalationRequest(
                    thread_id=thread_id,
                    run_id=pr_run.id,
                    reason=reason,
                    severity=severity,
                    proposed_action=proposed_action,
                    status="pending",
                )
            )
            db.commit()
    finally:
        db.close()

    # Execution suspends here and saves checkpoint to PostgresSaver.
    # On Command(resume={"decision": ..., "feedback": ...}), `payload` receives that dict.
    payload: dict = interrupt(
        {
            "thread_id": thread_id,
            "reason": reason,
            "severity": severity,
            "proposed_action": proposed_action,
        }
    )

    decision: Literal["approved", "rejected"] = payload.get("decision", "rejected")
    feedback: str = payload.get("feedback", "")

    # Mark run back as running once resumed
    db = SessionLocal()
    try:
        pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
        if pr_run and pr_run.status == "awaiting_human":
            pr_run.status = "running"
            db.commit()
    finally:
        db.close()

    return {
        "requires_hitl": False,
        "human_decision": decision,
        "human_feedback": feedback,
        "messages": [
            AIMessage(
                name="human_reviewer",
                content=f"[Human Decision: {decision.upper()}] {feedback}".strip(),
            )
        ],
    }
