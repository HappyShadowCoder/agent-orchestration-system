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
from app.db.chroma import query_episodic_memory
from app.db.postgres import PRRun, SessionLocal
from app.repo_config import (
    RepoConfig,
    filter_diff_by_paths,
    matching_path_instructions,
    parse_repo_config,
)
from app.runtime_settings import get_effective_settings as get_settings


def _load_run_repo_config(thread_id: str) -> RepoConfig:
    """Load optional `.aos.yml` / `.coderabbit.yaml` config attached to this PR run."""
    db = SessionLocal()
    try:
        pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
        return parse_repo_config(pr_run.repo_config_yaml if pr_run else None)
    except Exception:
        return RepoConfig()
    finally:
        db.close()
from app.llm import get_worker_llm


class SecurityFindingSchema(BaseModel):
    rule_id: str = Field(description="Short rule identifier, e.g. SEC-LLM-01")
    severity: Literal["critical", "high", "medium", "low"]
    message: str
    recommendation: str
    file_path: str | None = Field(
        default=None,
        description="Relative file path from the diff header where this issue appears, if visible.",
    )
    snippet: str | None = Field(
        default=None,
        description="Exact single line copied verbatim from an added ('+') line in the diff.",
    )
    suggested_fix: str | None = Field(
        default=None,
        description="Optional replacement code line(s) with no markdown fences, suitable for a GitHub suggestion block.",
    )


class SecurityAssessment(BaseModel):
    findings: list[SecurityFindingSchema] = Field(default_factory=list)
    summary: str


class StyleFindingSchema(BaseModel):
    category: Literal["performance", "style", "maintainability"]
    severity: Literal["high", "medium", "low"]
    message: str
    suggestion: str
    file_path: str | None = Field(
        default=None,
        description="Relative file path from the diff header where this note applies, if visible.",
    )
    snippet: str | None = Field(
        default=None,
        description="Exact single line copied verbatim from an added ('+') line in the diff.",
    )
    suggested_fix: str | None = Field(
        default=None,
        description="Optional replacement code line(s) with no markdown fences, suitable for a GitHub suggestion block.",
    )


class StyleReview(BaseModel):
    findings: list[StyleFindingSchema] = Field(default_factory=list)
    summary: str


def security_node(state: AgentState) -> dict:
    settings = get_settings()
    thread_id = state["thread_id"]
    repo_cfg = _load_run_repo_config(thread_id)
    diff_text, _skipped = filter_diff_by_paths(state["diff_text"], repo_cfg.path_filters)
    path_notes = matching_path_instructions(diff_text, repo_cfg)
    static_findings = scan_diff_for_secrets_and_vulns.invoke({"diff_text": diff_text})
    log_tool_call(
        thread_id=thread_id,
        agent_name="security_agent",
        tool_name="scan_diff_for_secrets_and_vulns",
        input_summary=f"PR: {state['pr_title']} ({len(diff_text)} chars)",
        output_summary=f"Found {len(static_findings)} static issue(s)",
    )
    # Retrieve past review lessons / false-positive dismissals from ChromaDB
    past_lessons: list[dict] = []
    try:
        past_lessons = query_episodic_memory(f"{state['pr_title']}\n{diff_text[:800]}", k=3)
    except Exception:
        pass

    llm = get_worker_llm().with_structured_output(SecurityAssessment)
    assessment: SecurityAssessment = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are a senior application security engineer reviewing a PR diff.\n"
                    "Static checks already found the items below—do NOT duplicate them.\n"
                    "Explicitly check for:\n"
                    "- IDOR / broken object-level authorization (fetching a record by ID without verifying ownership against `current_user`).\n"
                    "- Missing webhook HMAC signature verification on `/webhooks/*` endpoints.\n"
                    "- Unsafe deserialization (`yaml.load`, `pickle`), path traversal, SSRF, or logging secrets.\n"
                    "- Timing attacks on token/signature comparisons (`==` instead of `hmac.compare_digest`).\n"
                    "Severity calibration: SQLi, RCE (`yaml.load`/`eval`/`shell=True`), hardcoded secrets, and path traversal are ALWAYS `critical`. "
                    "IDOR, missing webhook signature verification, and secret logging are `high` or `critical`.\n"
                    "Anti-false-positive rule: NEVER flag pure display string formatting (like `f\"{code.upper()}: -${amount:.2f}\"`) as code injection.\n"
                    "Respect any past FALSE POSITIVE corrections listed below. Copy the exact added line verbatim into `snippet` "
                    "and include `file_path` and a concise `suggested_fix` when a direct replacement line makes sense."
                )
            ),
            HumanMessage(
                content=(
                    f"PR Title: {state['pr_title']}\n"
                    f"Static Findings: {json.dumps(static_findings)}\n"
                    f"Path-Specific Repo Instructions: {json.dumps(path_notes)}\n"
                    f"Past Lessons / False Positives: {json.dumps(past_lessons)}\n\n"
                    f"Diff:\n{diff_text[:6000]}"
                )
            ),
        ]
    )

    # Deduplicate LLM findings that overlap an existing static finding on the same line/snippet,
    # enriching the static finding with the LLM's recommendation & suggested_fix.
    merged_findings: list[dict] = [dict(f) for f in static_findings]
    for llm_f in assessment.findings:
        candidate = llm_f.model_dump()
        cand_snip = (candidate.get("snippet") or "").strip()
        duplicate = None
        if cand_snip:
            for existing in merged_findings:
                ex_snip = (existing.get("snippet") or "").strip()
                if ex_snip and (ex_snip == cand_snip or ex_snip in cand_snip or cand_snip in ex_snip):
                    duplicate = existing
                    break
        if duplicate:
            if not duplicate.get("suggested_fix") and candidate.get("suggested_fix"):
                duplicate["suggested_fix"] = candidate["suggested_fix"]
            if not duplicate.get("recommendation") and candidate.get("recommendation"):
                duplicate["recommendation"] = candidate["recommendation"]
            if not duplicate.get("file_path") and candidate.get("file_path"):
                duplicate["file_path"] = candidate["file_path"]
        else:
            merged_findings.append(candidate)

    all_findings = merged_findings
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
    repo_cfg = _load_run_repo_config(thread_id)
    diff_text, _skipped = filter_diff_by_paths(state["diff_text"], repo_cfg.path_filters)
    path_notes = matching_path_instructions(diff_text, repo_cfg)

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
                    "You are a staff software engineer reviewing a PR diff for performance, correctness, and style "
                    "against the repository guidelines provided.\n"
                    "Explicitly check for:\n"
                    "- N+1 database queries inside `for` loops (e.g., `db.query(...)` inside a loop over orders/users).\n"
                    "- Blocking synchronous I/O (`requests.get`, `time.sleep`, `open()`) ONLY inside `async def` functions (do NOT flag normal sync `def` functions).\n"
                    "- Missing bounds validation on numeric inputs (e.g., discounts/percentages allowing negative or >100 values).\n"
                    "- Broad `except Exception:` blocks that silently swallow errors.\n"
                    "- Missing type annotations ONLY after carefully checking whether parameter types and `-> ReturnType` are actually absent (do NOT claim a function lacks a return annotation if `->` is already present).\n"
                    "Copy the exact added line verbatim into `snippet` and include `file_path` and a concise `suggested_fix` when applicable."
                )
            ),
            HumanMessage(
                content=(
                    f"PR Title: {state['pr_title']}\n"
                    f"Review Profile: {repo_cfg.profile}\n"
                    f"Path-Specific Repo Instructions: {json.dumps(path_notes)}\n"
                    f"Repo Guidelines: {json.dumps(memory_context['guidelines'])}\n"
                    f"Past PR Lessons: {json.dumps(memory_context['past_lessons'])}\n\n"
                    f"Diff:\n{diff_text[:6000]}"
                )
            ),
        ]
    )

    findings = [f.model_dump() for f in review.findings]
    # In "chill" profile (like CodeRabbit's chill mode), suppress low-severity style nitpicks
    if repo_cfg.profile == "chill":
        findings = [f for f in findings if f.get("severity") != "low"]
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
