import json
import logging
from typing import Any, Literal

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from app.agents.state import AgentState, WorkerRoute
from app.runtime_settings import get_effective_settings as get_settings
from app.db.chroma import store_episodic_memory
from app.db.postgres import EscalationRequest, PRRun, SessionLocal
from app.llm import get_supervisor_llm, get_worker_llm

logger = logging.getLogger(__name__)


class FileSummarySchema(BaseModel):
    path: str = Field(description="Relative file path from the PR diff.")
    summary: str = Field(description="One plain-English sentence explaining what changed in this file.")


class ReviewOverviewSchema(BaseModel):
    """Plain-English, CodeRabbit-style AI walkthrough generated from the actual PR diff."""

    verdict: Literal["looks_good", "suggestions", "action_required", "needs_decision"] = Field(
        description="Overall merge readiness verdict."
    )
    review_effort: int = Field(
        ge=1,
        le=5,
        description="Estimated human review effort: 1=trivial, 2=easy, 3=moderate, 4=complex, 5=very complex.",
    )
    merge_risk: Literal["minimal", "low", "medium", "high", "critical"] = Field(
        description="Overall risk of merging this PR as-is."
    )
    what_changed: str = Field(
        description="1-2 plain-English sentences explaining what this specific PR diff actually does."
    )
    headline: str = Field(
        description="1 crisp takeaway tailored to this PR explaining the main risk or outcome."
    )
    key_risks: list[str] = Field(
        default_factory=list,
        description="Up to 4 short plain-English bullets explaining real impacts (empty if none).",
    )
    file_summaries: list[FileSummarySchema] = Field(
        default_factory=list,
        description="One concise plain-English summary entry for each file modified in the diff.",
    )
    sequence_diagram: str | None = Field(
        default=None,
        description=(
            "Optional valid Mermaid `sequenceDiagram` (no markdown fences) showing key "
            "component/API/DB interactions when the PR changes async flows, routes, or multi-file calls."
        ),
    )
    next_step: str = Field(
        description="1 concrete recommended action before merging."
    )


def generate_review_overview(
    pr_title: str,
    diff_text: str,
    security_findings: list[dict[str, Any]],
    style_findings: list[dict[str, Any]],
    test_results: dict[str, Any] | None = None,
    human_decision: str | None = None,
    human_feedback: str | None = None,
    include_sequence_diagram: bool = True,
) -> dict[str, Any]:
    """Generate a tailored plain-English Walkthrough directly from the PR diff and findings."""
    llm = get_worker_llm().with_structured_output(ReviewOverviewSchema)
    payload = {
        "pr_title": pr_title,
        "security_findings": security_findings[:10],
        "style_findings": style_findings[:10],
        "test_status": (test_results or {}).get("status", "not_run"),
        "human_decision": human_decision,
        "human_feedback": human_feedback,
    }
    seq_instruction = (
        "Also generate a clean, concise Mermaid `sequenceDiagram` (starting with `sequenceDiagram`, "
        "no triple backticks, simple alphanumeric participant names, max 8 message lines) in `sequence_diagram` "
        "if the diff changes routes, service calls, database queries, or async flows."
        if include_sequence_diagram
        else "Set `sequence_diagram` to null."
    )
    max_overview_chars = 16000
    diff_excerpt = diff_text[:max_overview_chars]
    trunc_note = (
        f"\n[Note: PR diff truncated to first {max_overview_chars:,} of {len(diff_text):,} chars.]"
        if len(diff_text) > max_overview_chars
        else ""
    )
    overview: ReviewOverviewSchema = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You write crisp, plain-English PR review walkthroughs for engineers and team leads. "
                    "Avoid internal jargon (never mention rule IDs like SEC-003, LangGraph, Celery, "
                    "ChromaDB, or interrupt()). Read the actual diff carefully so `what_changed` and "
                    "`file_summaries` accurately describe every changed file—even if there are no findings. "
                    "If a truncation note is present, mention it briefly instead of pretending you saw the whole diff. "
                    "Rate `review_effort` (1-5) and `merge_risk` (minimal/low/medium/high/critical) honestly. "
                    f"{seq_instruction} "
                    "Keep every field short, specific, and genuinely useful for deciding whether to merge."
                )
            ),
            HumanMessage(
                content=(
                    f"Findings & Context:\n{json.dumps(payload, default=str)}\n\n"
                    f"PR Diff:\n{diff_excerpt}{trunc_note}"
                )
            ),
        ]
    )
    data = overview.model_dump()
    raw_seq = (data.get("sequence_diagram") or "").strip()
    if raw_seq:
        # Strip accidental markdown fences if the LLM included them
        raw_seq = raw_seq.removeprefix("```mermaid").removeprefix("```").removesuffix("```").strip()
        data["sequence_diagram"] = raw_seq if raw_seq.startswith("sequenceDiagram") else None

    # Enforce in code (not just prompt): failing/timed-out tests or partial review cannot look green
    test_status = (test_results or {}).get("status")
    if test_status == "failed":
        if data.get("verdict") in {"looks_good", "suggestions"}:
            data["verdict"] = "action_required"
        if data.get("merge_risk") in {"minimal", "low", "medium"}:
            data["merge_risk"] = "high"
        risks = list(data.get("key_risks") or [])
        if not any("test" in r.lower() and "fail" in r.lower() for r in risks):
            risks.insert(0, "Target repository test suite failed.")
        data["key_risks"] = risks[:5]
    elif test_status == "timeout":
        if data.get("verdict") in {"looks_good", "suggestions"}:
            data["verdict"] = "action_required"
        if data.get("merge_risk") in {"minimal", "low"}:
            data["merge_risk"] = "medium"
        risks = list(data.get("key_risks") or [])
        if not any("timed out" in r.lower() or "timeout" in r.lower() for r in risks):
            risks.insert(0, "Target repository test suite timed out before completing.")
        data["key_risks"] = risks[:5]

    from app.agents.workers import _chunk_diff_by_file

    _, worker_omitted = _chunk_diff_by_file(diff_text)
    overview_omitted = max(0, len(diff_text) - max_overview_chars)
    total_omitted = max(worker_omitted, overview_omitted)
    if total_omitted > 0:
        if data.get("verdict") == "looks_good":
            data["verdict"] = "suggestions"
        if data.get("merge_risk") == "minimal":
            data["merge_risk"] = "low"
        risks = list(data.get("key_risks") or [])
        partial_note = (
            f"Partial review: ~{total_omitted:,} diff chars exceeded automated review limits; "
            "review remaining files manually before merging."
        )
        if not any("partial review" in r.lower() for r in risks):
            risks.append(partial_note)
        data["key_risks"] = risks[:5]
    return data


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
    """Deterministic coordinator executed after the parallel worker fan-in.

    Why no LLM routing call here? Security, Performance & Style, and Test-Runner all
    need to run on every PR anyway. Running them in parallel and coordinating here
    with plain Python eliminates 3–4 unnecessary sequential LLM calls per PR while
    keeping durable HITL interrupt/resume semantics intact.
    """
    iteration = state.get("iteration_count", 0) + 1
    security_findings = state.get("security_findings") or []
    style_findings = state.get("style_findings") or []
    test_results = state.get("test_results") or {}
    human_decision = state.get("human_decision")
    human_feedback = state.get("human_feedback")

    # Deterministic HITL gate: pause before finalizing when critical risk has no human decision yet
    if state.get("requires_hitl") and not human_decision:
        return {
            "next_worker": "hitl_escalation",
            "iteration_count": iteration,
            "messages": [
                AIMessage(
                    name="supervisor",
                    content=f"[Coordinator] Escalating to human review: {state.get('hitl_reason')}",
                )
            ],
        }

    critical_count = sum(1 for f in security_findings if f.get("severity") == "critical")
    test_status = test_results.get("status", "not_run")
    summary_parts = [
        f"Completed parallel triage for '{state['pr_title']}'.",
        f"Security: {len(security_findings)} finding(s) ({critical_count} critical).",
        f"Style/Performance: {len(style_findings)} note(s).",
        f"Tests: {test_status}.",
    ]
    if human_decision:
        summary_parts.append(f"Human decision: {human_decision.upper()}.")
    final_text = " ".join(summary_parts)

    updates: dict[str, Any] = {
        "next_worker": "FINISH",
        "iteration_count": iteration,
        "confidence_score": 1.0,
        "final_summary": final_text,
        "messages": [
            AIMessage(
                name="supervisor",
                content=f"[Coordinator -> FINISH] {final_text}",
            )
        ],
    }

    # Generate a plain-English Review Overview from the actual diff + findings
    try:
        updates["review_overview"] = generate_review_overview(
            pr_title=state["pr_title"],
            diff_text=state["diff_text"],
            security_findings=security_findings,
            style_findings=style_findings,
            test_results=test_results or None,
            human_decision=human_decision,
            human_feedback=human_feedback,
        )
    except Exception as exc:
        logger.warning("Failed to generate AI review overview for %s: %s", state["thread_id"], exc)

    # Store completed review summary in ChromaDB episodic memory for future PRs.
    try:
        store_episodic_memory(
            thread_id=state["thread_id"],
            summary=f"PR '{state['pr_title']}': {final_text}",
            metadata={
                "thread_id": state["thread_id"],
                "human_decision": human_decision or "auto",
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
