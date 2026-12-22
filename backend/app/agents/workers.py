import json
import re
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
from app.llm import get_worker_llm
from app.repo_config import (
    RepoConfig,
    filter_diff_by_paths,
    matching_path_instructions,
    parse_repo_config,
)
from app.runtime_settings import get_effective_settings as get_settings

_STATIC_RULE_ID_RE = re.compile(r"^(SEC|BUG)-\d{3}$", re.IGNORECASE)
_DEF_WITH_ANNOTATIONS_RE = re.compile(r"""^\s*(async\s+)?def\s+\w+\(([^)]*)\)\s*->\s*[^:]+:""")


def _extract_added_lines(diff_text: str) -> list[tuple[int, str]]:
    """Return (1-based diff line number, stripped code line) for added lines in a diff."""
    lines = diff_text.splitlines()
    has_diff_markers = any(line.startswith("+") and not line.startswith("+++") for line in lines)
    added: list[tuple[int, str]] = []
    for idx, raw in enumerate(lines, start=1):
        if has_diff_markers and (not raw.startswith("+") or raw.startswith("+++")):
            continue
        clean = raw[1:] if raw.startswith("+") else raw
        if clean.strip():
            added.append((idx, clean.strip()))
    return added


def _match_snippet_to_diff(
    snippet: str | None, added_lines: list[tuple[int, str]]
) -> tuple[int, str] | None:
    """Ground an LLM-cited snippet against actual added diff lines."""
    if not snippet:
        return None
    norm = snippet.strip()
    if norm.startswith("+") and not norm.startswith("+++"):
        norm = norm[1:].strip()
    # Compare single-line core (if LLM returned multiple lines, check the first non-empty line)
    first_line = next((ln.strip() for ln in norm.splitlines() if ln.strip()), "")
    if len(first_line) < 4:
        return None
    for line_no, text in added_lines:
        if text == first_line:
            return line_no, text
    if len(first_line) >= 10:
        for line_no, text in added_lines:
            if first_line in text or (len(text) >= 10 and text in first_line):
                return line_no, text
    return None


def _is_false_type_annotation_claim(message: str, matched_line: str) -> bool:
    """Drop hallucinated 'missing type annotations' notes when a def line already has them."""
    low = message.lower()
    if "type annotation" not in low and "return annotation" not in low and "type hint" not in low:
        return False
    m = _DEF_WITH_ANNOTATIONS_RE.match(matched_line)
    if not m:
        return False
    params = m.group(2).strip()
    if not params:
        return True
    # Check each non-self/cls parameter carries a ':' type annotation
    parts = [p.strip() for p in params.split(",") if p.strip() and p.strip() != "*"]
    return all(":" in p or p in {"self", "cls"} for p in parts)


def _normalize_msg(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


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

    added_lines = _extract_added_lines(diff_text)
    llm = get_worker_llm().with_structured_output(SecurityAssessment)
    assessment: SecurityAssessment = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are a senior application security engineer reviewing a PR diff.\n"
                    "Static checks already found the items below—do NOT duplicate them.\n"
                    "Use unique rule IDs like `AI-SEC-01`, `AI-SEC-02` (never reuse `SEC-001`..`SEC-009` or `BUG-001`).\n"
                    "Explicitly check for:\n"
                    "- IDOR / broken object-level authorization (fetching a record by ID without verifying ownership against `current_user`).\n"
                    "- Missing webhook HMAC signature verification ONLY on an HTTP/webhook endpoint handler that processes unauthenticated requests without calling a signature verifier function present in the diff (do NOT flag internal parser helpers invoked after `verify_signature()`).\n"
                    "- Unsafe deserialization (`yaml.load`, `pickle`), path traversal, SSRF (unvalidated remote URL fetches), multi-line SQL injection (`.format()`, `%`, concat), or logging secrets/tokens.\n"
                    "- Timing attacks on token/signature comparisons (`==` instead of `hmac.compare_digest`).\n"
                    "Severity calibration: SQLi, RCE (`yaml.load`/`eval`/`shell=True`), hardcoded secrets, and path traversal are ALWAYS `critical`. "
                    "IDOR, SSRF, missing webhook signature verification, timing attacks, and secret logging are `high` or `critical`.\n"
                    "Anti-false-positive rule: NEVER flag pure display string formatting (like `f\"{code.upper()}: -${amount:.2f}\"`) as code injection.\n"
                    "Evidence rule: EVERY finding MUST copy an exact added line verbatim from the diff into `snippet`—findings without a matching line from the diff are automatically discarded. "
                    "Include `file_path` and a concise `suggested_fix` when a direct replacement line makes sense."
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

    # Deduplicate LLM findings against static findings, drop ungrounded hallucinations,
    # and assign non-colliding AI-SEC-XX rule IDs when the LLM reuses static scanner IDs.
    merged_findings: list[dict] = [dict(f) for f in static_findings]
    used_ids = {str(f.get("rule_id", "")).upper() for f in merged_findings}
    seen_keys = {
        (_normalize_msg(str(f.get("message", ""))), f.get("line")) for f in merged_findings
    }
    ai_seq = 1
    for llm_f in assessment.findings:
        candidate = llm_f.model_dump()
        matched = _match_snippet_to_diff(candidate.get("snippet"), added_lines)
        if not matched:
            continue
        matched_line, matched_text = matched
        candidate["line"] = matched_line
        candidate["snippet"] = matched_text[:120]

        duplicate = None
        for existing in merged_findings:
            ex_snip = (existing.get("snippet") or "").strip()
            ex_line = existing.get("line")
            if ex_line == matched_line or (
                ex_snip and (ex_snip == matched_text or ex_snip in matched_text or matched_text in ex_snip)
            ):
                # Merge only if describing the same line/issue; allow distinct bugs on the same line only if rule differs
                duplicate = existing
                break
        if duplicate:
            if not duplicate.get("suggested_fix") and candidate.get("suggested_fix"):
                duplicate["suggested_fix"] = candidate["suggested_fix"]
            if not duplicate.get("recommendation") and candidate.get("recommendation"):
                duplicate["recommendation"] = candidate["recommendation"]
            if not duplicate.get("file_path") and candidate.get("file_path"):
                duplicate["file_path"] = candidate["file_path"]
            continue

        dedupe_key = (_normalize_msg(candidate.get("message", "")), matched_line)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        raw_id = str(candidate.get("rule_id") or "").strip().upper()
        if not raw_id or raw_id in used_ids or _STATIC_RULE_ID_RE.match(raw_id):
            while f"AI-SEC-{ai_seq:02d}" in used_ids:
                ai_seq += 1
            candidate["rule_id"] = f"AI-SEC-{ai_seq:02d}"
            ai_seq += 1
        used_ids.add(candidate["rule_id"])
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
    added_lines = _extract_added_lines(diff_text)
    llm = get_worker_llm().with_structured_output(StyleReview)
    review: StyleReview = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are a staff software engineer reviewing a PR diff for performance, correctness, and style "
                    "against the repository guidelines provided.\n"
                    "Do NOT blindly echo Repo Guidelines—report an issue ONLY when a specific added line in the diff actually violates it.\n"
                    "Explicitly check for:\n"
                    "- Inverted comparisons or comment-vs-code logic bugs (e.g., comment says 'keep entries not expired yet' while code checks `expires_at < current`).\n"
                    "- N+1 database queries ONLY when a query call actually sits inside a `for`/`while` loop in this diff.\n"
                    "- Blocking synchronous I/O (`requests.get`, `time.sleep`, `open()`) ONLY inside `async def` functions (do NOT flag normal sync `def` functions).\n"
                    "- Missing bounds validation on numeric inputs (e.g., discounts/percentages allowing negative or >100 values).\n"
                    "- Broad `except Exception:` blocks that silently swallow errors or return fake success responses.\n"
                    "- Missing type annotations ONLY when parameter types or `-> ReturnType` are genuinely absent on that `def` line.\n"
                    "Evidence rule: EVERY finding MUST copy an exact added line verbatim from the diff into `snippet`—findings without a matching line from the diff are automatically discarded. "
                    "Include `file_path` and a concise `suggested_fix` when applicable. Do not emit duplicate findings."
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

    findings: list[dict] = []
    seen_style_keys: set[tuple[str, int, str]] = set()
    for raw_f in review.findings:
        item = raw_f.model_dump()
        matched = _match_snippet_to_diff(item.get("snippet"), added_lines)
        if not matched:
            continue
        matched_line, matched_text = matched
        if _is_false_type_annotation_claim(item.get("message", ""), matched_text):
            continue
        dedupe_key = (
            str(item.get("category", "")),
            matched_line,
            _normalize_msg(item.get("message", ""))[:60],
        )
        if dedupe_key in seen_style_keys:
            continue
        seen_style_keys.add(dedupe_key)
        item["line"] = matched_line
        item["snippet"] = matched_text[:120]
        findings.append(item)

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
