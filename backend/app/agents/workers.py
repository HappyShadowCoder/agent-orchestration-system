import json
import logging
import os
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
from app.repo_context import fetch_and_build_repo_context
from app.runtime_settings import get_effective_settings as get_settings
from app.sandbox import run_target_repo_tests

logger = logging.getLogger(__name__)

_STATIC_RULE_ID_RE = re.compile(r"^(SEC|BUG)-\d{3}$", re.IGNORECASE)
_DEF_WITH_ANNOTATIONS_RE = re.compile(r"""^\s*(async\s+)?def\s+\w+\(([^)]*)\)\s*->\s*[^:]+:""")
_DIFF_FILE_SPLIT_RE = re.compile(r"(?=^diff --git )", re.MULTILINE)
_MAX_CHUNK_CHARS = 5500
_MAX_CHUNKS = 8


def _chunk_diff_by_file(
    diff_text: str, max_chars: int = _MAX_CHUNK_CHARS, max_chunks: int = _MAX_CHUNKS
) -> tuple[list[str], int]:
    """Split large diffs along `diff --git` boundaries.

    Returns `(chunks, omitted_chars)` so callers always report when diff content
    exceeded `max_chunks` instead of silently dropping it.
    """
    if not diff_text.strip():
        return [], 0
    if len(diff_text) <= max_chars:
        return [diff_text], 0

    sections = [s for s in _DIFF_FILE_SPLIT_RE.split(diff_text) if s.strip()]
    if len(sections) <= 1:
        chunks: list[str] = []
        buf: list[str] = []
        buf_len = 0
        omitted = 0
        for line in diff_text.splitlines(keepends=True):
            if buf and buf_len + len(line) > max_chars:
                chunks.append("".join(buf))
                buf = []
                buf_len = 0
            if len(chunks) >= max_chunks:
                omitted += len(line)
                continue
            buf.append(line)
            buf_len += len(line)
        if buf and len(chunks) < max_chunks:
            chunks.append("".join(buf))
        elif buf:
            omitted += buf_len
        return chunks, omitted

    chunks = []
    current: list[str] = []
    current_len = 0
    omitted = 0
    for sec in sections:
        if len(chunks) >= max_chunks:
            omitted += len(sec)
            continue
        if len(sec) > max_chars:
            if current:
                chunks.append("".join(current))
                current = []
                current_len = 0
            if len(chunks) >= max_chunks:
                omitted += len(sec)
                continue
            sub_chunks, sub_omitted = _chunk_diff_by_file(
                sec, max_chars=max_chars, max_chunks=max_chunks - len(chunks)
            )
            chunks.extend(sub_chunks)
            omitted += sub_omitted
            continue
        if current and current_len + len(sec) > max_chars:
            chunks.append("".join(current))
            current = []
            current_len = 0
            if len(chunks) >= max_chunks:
                omitted += len(sec)
                continue
        current.append(sec)
        current_len += len(sec)
    if current:
        if len(chunks) < max_chunks:
            chunks.append("".join(current))
        else:
            omitted += current_len
    return chunks, omitted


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
    parts = [p.strip() for p in params.split(",") if p.strip() and p.strip() != "*"]
    return all(":" in p or p in {"self", "cls"} for p in parts)


def _normalize_msg(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _load_run_context(thread_id: str) -> tuple[RepoConfig, str | None, int | None]:
    """Load optional `.aos.yml` config and GitHub target coordinates attached to this PR run."""
    db = SessionLocal()
    try:
        pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
        if not pr_run:
            return RepoConfig(), None, None
        return (
            parse_repo_config(pr_run.repo_config_yaml),
            pr_run.repo_full_name,
            pr_run.pr_number,
        )
    except Exception:
        return RepoConfig(), None, None
    finally:
        db.close()


def _load_run_repo_config(thread_id: str) -> RepoConfig:
    """Load optional `.aos.yml` / `.coderabbit.yaml` config attached to this PR run."""
    cfg, _repo, _pr = _load_run_context(thread_id)
    return cfg


class SecurityFindingSchema(BaseModel):
    rule_id: str = Field(description="Short rule identifier, e.g. AI-SEC-01")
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


def repo_context_node(state: AgentState) -> dict:
    """Fetch full changed files, callers, and referenced definitions once before parallel fan-out.

    Gracefully returns empty context for paste-a-diff runs (no GitHub repo attached).
    """
    thread_id = state["thread_id"]
    _cfg, db_repo, db_pr = _load_run_context(thread_id)
    repo_full_name = state.get("repo_full_name") or db_repo
    pr_number = state.get("pr_number") if state.get("pr_number") is not None else db_pr

    if not repo_full_name:
        return {"repo_context": ""}

    settings = get_settings()
    ctx = fetch_and_build_repo_context(
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        diff_text=state["diff_text"],
        github_token=settings.github_token if settings.is_github_configured else None,
    )
    rendered = ctx.format_for_prompt()
    stats = ctx.stats()
    try:
        log_tool_call(
            thread_id=thread_id,
            agent_name="repo_context",
            tool_name="fetch_and_build_repo_context",
            input_summary=f"{repo_full_name}#{pr_number or 'head'}",
            output_summary=(
                f"files={stats['files_loaded']}, callers={stats['callers_found']}, "
                f"defs={stats['definitions_found']}, truncated={stats['truncated_files']}"
                + (f" ({ctx.note})" if ctx.note else "")
            ),
        )
    except Exception:
        pass
    return {"repo_context": rendered}


def security_node(state: AgentState) -> dict:
    """Security Agent: runs static AST/regex checks plus chunked, evidence-grounded LLM review."""
    settings = get_settings()
    thread_id = state["thread_id"]
    repo_cfg = _load_run_repo_config(thread_id)
    diff_text, _skipped = filter_diff_by_paths(state["diff_text"], repo_cfg.path_filters)
    path_notes = matching_path_instructions(diff_text, repo_cfg)
    static_findings = scan_diff_for_secrets_and_vulns.invoke({"diff_text": diff_text})
    chunks, omitted_chars = _chunk_diff_by_file(diff_text)

    log_tool_call(
        thread_id=thread_id,
        agent_name="security_agent",
        tool_name="scan_diff_for_secrets_and_vulns",
        input_summary=(
            f"PR: {state['pr_title']} ({len(diff_text)} chars, {len(chunks)} chunk(s)"
            + (f", {omitted_chars} chars omitted)" if omitted_chars else ")")
        ),
        output_summary=f"Found {len(static_findings)} static issue(s)",
    )
    past_lessons: list[dict] = []
    try:
        past_lessons = query_episodic_memory(f"{state['pr_title']}\n{diff_text[:800]}", k=3)
    except Exception:
        pass

    added_lines = _extract_added_lines(diff_text)
    llm = get_worker_llm().with_structured_output(SecurityAssessment)
    raw_llm_findings: list[SecurityFindingSchema] = []
    summaries: list[str] = []

    for idx, chunk in enumerate(chunks, start=1):
        assessment: SecurityAssessment = llm.invoke(
            [
                SystemMessage(
                    content=(
                        "You are a senior application security engineer reviewing a PR diff.\n"
                        "Static checks already reported the items below—do NOT duplicate them.\n"
                        "Use unique rule IDs like `AI-SEC-01`, `AI-SEC-02` (never reuse `SEC-001`..`SEC-009` or `BUG-001`).\n"
                        "Review the added code for real security vulnerabilities, including:\n"
                        "- Authorization / IDOR flaws (accessing records without verifying caller ownership).\n"
                        "- Injection vulnerabilities (SQL, command, template, code injection), ignoring benign display strings.\n"
                        "- Unsafe deserialization, path traversal, SSRF, cryptographic weaknesses, or secrets leaked in logs.\n"
                        "- Missing request authentication or signature verification on external endpoints "
                        "(do NOT flag internal helper functions that are invoked after a verifier).\n"
                        "Use the Repository Context section (when provided) to verify whether auth/ownership checks, "
                        "input validation, or error handling are enforced in callers or helper definitions before raising an issue.\n"
                        "Severity calibration: injection/RCE/hardcoded secrets/path traversal are `critical`; "
                        "auth bypass/IDOR/SSRF/timing attacks/secret logging are `high` or `critical`.\n"
                        "Respect any past false-positive corrections provided.\n"
                        "Evidence rule: EVERY finding MUST copy an exact added line verbatim from this diff chunk into `snippet`—findings "
                        "without a matching line are automatically discarded. Include `file_path` and a concise `suggested_fix` when helpful."
                    )
                ),
                HumanMessage(
                    content=(
                        f"PR Title: {state['pr_title']} (Chunk {idx}/{len(chunks)})\n"
                        f"Static Findings: {json.dumps(static_findings)}\n"
                        f"Path-Specific Repo Instructions: {json.dumps(path_notes)}\n"
                        f"Past Lessons / False Positives: {json.dumps(past_lessons)}\n\n"
                        + (f"Repository Context:\n{state['repo_context']}\n\n" if state.get("repo_context") else "")
                        + f"Diff:\n{chunk}"
                    )
                ),
            ]
        )
        raw_llm_findings.extend(assessment.findings)
        if assessment.summary:
            summaries.append(assessment.summary)

    merged_findings: list[dict] = [dict(f) for f in static_findings]
    used_ids = {str(f.get("rule_id", "")).upper() for f in merged_findings}
    seen_keys = {
        (_normalize_msg(str(f.get("message", ""))), f.get("line")) for f in merged_findings
    }
    ai_seq = 1
    for llm_f in raw_llm_findings:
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

    critical_findings = [f for f in merged_findings if f.get("severity") == "critical"]
    combined_summary = " ".join(summaries[:2]) if summaries else "Security review complete."
    if omitted_chars:
        combined_summary += (
            f" Note: ~{omitted_chars} chars exceeded the {_MAX_CHUNKS}-chunk LLM review cap "
            "and were NOT reviewed by the LLM (static scan still covered the full diff)."
        )

    updates: dict = {
        "security_findings": merged_findings,
        "messages": [
            AIMessage(
                name="security_agent",
                content=(
                    f"[Security Agent] Found {len(merged_findings)} issue(s) "
                    f"({len(critical_findings)} critical). {combined_summary}"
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
    """Performance & Style Agent: chunked, evidence-grounded review against ChromaDB guidelines."""
    thread_id = state["thread_id"]
    repo_cfg = _load_run_repo_config(thread_id)
    diff_text, _skipped = filter_diff_by_paths(state["diff_text"], repo_cfg.path_filters)
    path_notes = matching_path_instructions(diff_text, repo_cfg)
    chunks, omitted_chars = _chunk_diff_by_file(diff_text)

    memory_context = lookup_coding_guidelines.invoke(
        {"diff_summary": f"{state['pr_title']}\n{diff_text[:1000]}"}
    )
    log_tool_call(
        thread_id=thread_id,
        agent_name="performance_style_agent",
        tool_name="lookup_coding_guidelines",
        input_summary=(
            f"{state['pr_title']} ({len(chunks)} chunk(s)"
            + (f", {omitted_chars} chars omitted)" if omitted_chars else ")")
        ),
        output_summary=(
            f"Retrieved {len(memory_context['guidelines'])} guidelines, "
            f"{len(memory_context['past_lessons'])} past lessons"
        ),
    )

    added_lines = _extract_added_lines(diff_text)
    llm = get_worker_llm().with_structured_output(StyleReview)
    raw_findings: list[StyleFindingSchema] = []
    summaries: list[str] = []

    for idx, chunk in enumerate(chunks, start=1):
        review: StyleReview = llm.invoke(
            [
                SystemMessage(
                    content=(
                        "You are a staff software engineer reviewing a PR diff for correctness, performance, "
                        "and maintainability against the repository guidelines provided.\n"
                        "Do NOT echo Repo Guidelines unless a specific added line in this diff chunk actually violates them.\n"
                        "Look for real issues including:\n"
                        "- Logic bugs, off-by-one errors, inverted conditions, or mismatches between comments and behavior.\n"
                        "- Performance regressions such as repeated queries inside loops or blocking I/O inside async functions.\n"
                        "- Broad exception handlers that hide failures or return misleading success responses.\n"
                        "- Missing input validation or missing type annotations when actually absent on that signature.\n"
                        "Use the Repository Context section (when provided) to check callers and referenced helper definitions "
                        "before flagging missing checks or style mismatches.\n"
                        "Evidence rule: EVERY finding MUST copy an exact added line verbatim from this diff chunk into `snippet`—findings "
                        "without a matching line are automatically discarded. Include `file_path` and a concise `suggested_fix` when applicable. "
                        "Do not emit duplicate findings."
                    )
                ),
                HumanMessage(
                    content=(
                        f"PR Title: {state['pr_title']} (Chunk {idx}/{len(chunks)})\n"
                        f"Review Profile: {repo_cfg.profile}\n"
                        f"Path-Specific Repo Instructions: {json.dumps(path_notes)}\n"
                        f"Repo Guidelines: {json.dumps(memory_context['guidelines'])}\n"
                        f"Past PR Lessons: {json.dumps(memory_context['past_lessons'])}\n\n"
                        + (f"Repository Context:\n{state['repo_context']}\n\n" if state.get("repo_context") else "")
                        + f"Diff:\n{chunk}"
                    )
                ),
            ]
        )
        raw_findings.extend(review.findings)
        if review.summary:
            summaries.append(review.summary)

    findings: list[dict] = []
    seen_style_keys: set[tuple[str, int, str]] = set()
    for raw_f in raw_findings:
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

    if repo_cfg.profile == "chill":
        findings = [f for f in findings if f.get("severity") != "low"]

    combined_summary = " ".join(summaries[:2]) if summaries else "Style and performance review complete."
    if omitted_chars:
        combined_summary += (
            f" Note: ~{omitted_chars} chars exceeded the {_MAX_CHUNKS}-chunk LLM review cap "
            "and were NOT reviewed."
        )
    return {
        "style_findings": findings,
        "messages": [
            AIMessage(
                name="performance_style_agent",
                content=f"[Performance & Style Agent] {len(findings)} note(s). {combined_summary}",
            )
        ],
    }


def test_runner_node(state: AgentState) -> dict:
    """Test-Runner Agent: executes target repository tests in an isolated Docker container.

    Never misleadingly runs AOS Triage's own `backend/tests` for external PRs or pasted diffs.
    """
    thread_id = state["thread_id"]
    _cfg, repo_full_name, pr_number = _load_run_context(thread_id)
    repo_full_name = state.get("repo_full_name") or repo_full_name
    pr_number = state.get("pr_number") if state.get("pr_number") is not None else pr_number

    if not repo_full_name:
        result = {
            "status": "skipped",
            "exit_code": None,
            "summary": (
                "Skipped: no target repository attached. Paste-a-diff runs skip pytest "
                "instead of running AOS Triage's own test suite."
            ),
        }
        tool_input = "no_target_repo"
    elif repo_full_name.lower().endswith("/agent-orchestration-system") and os.environ.get("AOS_ALLOW_SELF_TESTS") == "1":
        result = run_sandboxed_pytest.invoke({"target_path": "backend/tests"})
        tool_input = "self:backend/tests"
    else:
        settings = get_settings()
        result = run_target_repo_tests(
            repo_full_name=repo_full_name,
            pr_number=pr_number,
            github_token=settings.github_token if settings.is_github_configured else None,
        )
        tool_input = f"docker:{repo_full_name}#{pr_number or 'head'}"

    log_tool_call(
        thread_id=thread_id,
        agent_name="test_runner_agent",
        tool_name="run_target_repo_tests",
        input_summary=tool_input,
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
