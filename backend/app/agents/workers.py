import json
from typing import Literal

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.agents.state import AgentState
from app.agents.tools import (
    log_tool_call,
    lookup_coding_guidelines,
    run_sandboxed_pytest,
    scan_diff_for_secrets_and_vulns,
)
from app.runtime_settings import get_effective_settings as get_settings
from app.llm import get_worker_llm


class SecurityFindingSchema(BaseModel):
    rule_id: str = Field(description="Short rule identifier, e.g. SEC-LLM-01")
    severity: Literal["critical", "high", "medium", "low"]
    message: str
    recommendation: str


class SecurityAssessment(BaseModel):
    findings: list[SecurityFindingSchema] = Field(default_factory=list)
    summary: str


class StyleFindingSchema(BaseModel):
    category: Literal["performance", "style", "maintainability"]
    severity: Literal["high", "medium", "low"]
    message: str
    suggestion: str


class StyleReview(BaseModel):
    findings: list[StyleFindingSchema] = Field(default_factory=list)
    summary: str


def security_node(state: AgentState) -> dict:
    settings = get_settings()
    thread_id = state["thread_id"]
    diff_text = state["diff_text"]
    static_findings = scan_diff_for_secrets_and_vulns.invoke({"diff_text": diff_text})
    log_tool_call(
        thread_id=thread_id,
        agent_name="security_agent",
        tool_name="scan_diff_for_secrets_and_vulns",
        input_summary=f"PR: {state['pr_title']} ({len(diff_text)} chars)",
        output_summary=f"Found {len(static_findings)} static issue(s)",
    )
    llm = get_worker_llm().with_structured_output(SecurityAssessment)
    assessment: SecurityAssessment = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are a senior application security engineer reviewing a PR diff. "
                    "Static regex checks already found the issues listed below. "
                    "Identify any additional security risks (auth bypass, injection, unsafe deps, "
                    "path traversal). Do not duplicate static findings."
                )
            ),
            HumanMessage(
                content=(
                    f"PR Title: {state['pr_title']}\n"
                    f"Static Findings: {json.dumps(static_findings)}\n\n"
                    f"Diff:\n{diff_text[:6000]}"
                )
            ),
        ]
    )

    all_findings = static_findings + [f.model_dump() for f in assessment.findings]
    critical_findings = [f for f in all_findings if f.get("severity") == "critical"]

    updates: dict = {
        "security_findings": all_findings,
        "messages": [
            AIMessage(
                name="security_agent",
                content=(
                    f"[Security Agent] Found {len(all_findings)} issue(s) "
                    f"({len(critical_findings)} critical). {assessment.summary}"
                ),
            )
        ],
    }
    if critical_findings and settings.hitl_require_approval_for_critical:
        top_reasons = "; ".join(f.get("message", "") for f in critical_findings[:3])
        updates.update(
            {
                "requires_hitl": True,
                "hitl_severity": "critical",
                "hitl_reason": f"Critical security findings detected: {top_reasons}",
                "proposed_action": "Block PR merge and post critical security alert",
            }
        )

    return updates


def performance_style_node(state: AgentState) -> dict:
    """Performance & Style Agent: reviews the diff against repo guidelines in ChromaDB.

    Low-risk style notes are auto-approved without triggering HITL escalation.
    """
    thread_id = state["thread_id"]
    diff_text = state["diff_text"]

    memory_context = lookup_coding_guidelines.invoke(
        {"diff_summary": f"{state['pr_title']}\n{diff_text[:1000]}"}
    )
    log_tool_call(
        thread_id=thread_id,
        agent_name="performance_style_agent",
        tool_name="lookup_coding_guidelines",
        input_summary=state["pr_title"],
        output_summary=(
            f"Retrieved {len(memory_context['guidelines'])} guidelines, "
            f"{len(memory_context['past_lessons'])} past lessons"
        ),
    )
    llm = get_worker_llm().with_structured_output(StyleReview)
    review: StyleReview = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are a staff software engineer reviewing a PR diff for performance "
                    "and code style against the repository guidelines provided. Be concise and practical."
                )
            ),
            HumanMessage(
                content=(
                    f"PR Title: {state['pr_title']}\n"
                    f"Repo Guidelines: {json.dumps(memory_context['guidelines'])}\n"
                    f"Past PR Lessons: {json.dumps(memory_context['past_lessons'])}\n\n"
                    f"Diff:\n{diff_text[:6000]}"
                )
            ),
        ]
    )

    findings = [f.model_dump() for f in review.findings]
    return {
        "style_findings": findings,
        "messages": [
            AIMessage(
                name="performance_style_agent",
                content=f"[Performance & Style Agent] {len(findings)} note(s). {review.summary}",
            )
        ],
    }


def test_runner_node(state: AgentState) -> dict:
    """Test-Runner Agent: executes pytest in a sandboxed subprocess."""
    thread_id = state["thread_id"]
    result = run_sandboxed_pytest.invoke({"target_path": "backend/tests"})

    log_tool_call(
        thread_id=thread_id,
        agent_name="test_runner_agent",
        tool_name="run_sandboxed_pytest",
        input_summary="backend/tests",
        output_summary=f"status={result['status']}, exit_code={result['exit_code']}",
    )

    return {
        "test_results": result,
        "messages": [
            AIMessage(
                name="test_runner_agent",
                content=f"[Test-Runner Agent] pytest status={result['status']}.",
            )
        ],
    }
