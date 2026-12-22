"""Standalone, zero-DB GitHub Action CLI for DiffGate PR Reviews.

Runs automatically inside CI (see `action.yml`) without requiring PostgreSQL, Redis,
Celery, or ChromaDB:
  1. Reads PR metadata from $GITHUB_EVENT_PATH (or --repo / --pr flags).
  2. Fetches PR diff + optional `.aos.yml` / `.coderabbit.yaml` from GitHub.
  3. Collects AST-guided Repository Context directly from --workspace ($GITHUB_WORKSPACE).
  4. Runs an evidence-grounded LLM review across the filtered diff + repo context.
  5. Posts inline review comments + ```suggestion blocks directly onto the PR.

Usage:
    python -m app.cli_review --workspace . --dry-run
    python -m app.cli_review --repo owner/repo --pr 12 --workspace . --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.github import (
    fetch_github_pr,
    format_pr_comment_markdown,
    map_findings_to_inline_comments,
    post_github_pr_review,
)
from app.repo_config import (
    filter_diff_by_paths,
    matching_path_instructions,
    parse_repo_config,
)
from app.repo_context import build_repo_context


class CLIFinding(BaseModel):
    rule_id: str = Field(description="Short rule ID, e.g. DG-01")
    kind: Literal["security", "style"]
    severity: Literal["critical", "high", "medium", "low"]
    message: str
    recommendation: str
    file_path: str | None = None
    snippet: str = Field(description="Exact added line copied verbatim from the diff.")
    suggested_fix: str | None = None


class CLIReviewResult(BaseModel):
    verdict: Literal["looks_good", "suggestions", "action_required"]
    what_changed: str
    headline: str
    findings: list[CLIFinding] = Field(default_factory=list)
    next_step: str


def _build_llm(provider: str, model: str):
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise SystemExit("Error: ANTHROPIC_API_KEY is required when provider=anthropic.")
        return ChatAnthropic(model=model, temperature=0, api_key=api_key)

    from langchain_openai import ChatOpenAI

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise SystemExit("Error: OPENAI_API_KEY is required when provider=openai.")
    return ChatOpenAI(model=model, temperature=0, api_key=api_key)


def _extract_added_lines(diff_text: str) -> list[str]:
    lines = diff_text.splitlines()
    has_markers = any(ln.startswith("+") and not ln.startswith("+++") for ln in lines)
    added: list[str] = []
    for raw in lines:
        if has_markers and (not raw.startswith("+") or raw.startswith("+++")):
            continue
        clean = raw[1:] if raw.startswith("+") else raw
        if clean.strip():
            added.append(clean.strip())
    return added


def _ground_findings(findings: list[CLIFinding], added_lines: list[str]) -> list[dict[str, Any]]:
    grounded: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for f in findings:
        snip = (f.snippet or "").strip().lstrip("+").strip()
        first = next((ln.strip() for ln in snip.splitlines() if ln.strip()), "")
        if len(first) < 4:
            continue
        if not any(first == ln or (len(first) >= 10 and (first in ln or ln in first)) for ln in added_lines):
            continue
        key = (re.sub(r"\s+", " ", f.message.strip().lower())[:60], first)
        if key in seen:
            continue
        seen.add(key)
        item = f.model_dump()
        item["snippet"] = first[:140]
        if f.kind == "style":
            item["category"] = "maintainability"
            item["suggestion"] = f.recommendation
        grounded.append(item)
    return grounded


def _read_pr_target(repo_arg: str | None, pr_arg: int | None) -> tuple[str, int]:
    if repo_arg and pr_arg:
        return repo_arg, pr_arg
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if event_path and Path(event_path).is_file():
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        pr = event.get("pull_request") or {}
        repo = (event.get("repository") or {}).get("full_name") or os.environ.get("GITHUB_REPOSITORY")
        number = pr.get("number") or event.get("number")
        if repo and number:
            return str(repo), int(number)
    raise SystemExit("Error: pass --repo OWNER/REPO --pr NUMBER or run inside a GitHub pull_request event.")


def review_pr(
    repo_full_name: str,
    pr_number: int,
    workspace: Path,
    provider: str = "openai",
    model: str = "gpt-4o",
    github_token: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fetch PR diff, gather repo context, run grounded LLM review, and optionally post to GitHub."""
    # Ensure app.github picks up GITHUB_TOKEN from CI environment
    if github_token:
        os.environ["GITHUB_TOKEN"] = github_token
        from app.config import get_settings

        get_settings.cache_clear()
    if "/" not in repo_full_name:
        raise ValueError(f"Expected 'owner/repo', got '{repo_full_name}'")
    owner, repo = repo_full_name.split("/", 1)
    pr_data = fetch_github_pr(owner, repo, pr_number)
    cfg = parse_repo_config(pr_data.get("repo_config_yaml"))
    filtered_diff, skipped = filter_diff_by_paths(pr_data["diff_text"], cfg.path_filters)
    path_notes = matching_path_instructions(filtered_diff, cfg)

    repo_ctx = build_repo_context(workspace, filtered_diff)
    context_text = repo_ctx.format_for_prompt()

    max_diff_chars = 24000
    truncated = len(filtered_diff) > max_diff_chars
    diff_for_llm = filtered_diff[:max_diff_chars]

    llm = _build_llm(provider, model).with_structured_output(CLIReviewResult)
    result: CLIReviewResult = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are DiffGate, a senior code and security reviewer.\n"
                    "Review the PR diff using the Repository Context (full changed files, callers, "
                    "and helper definitions) so you do NOT raise false alarms when auth/ownership "
                    "checks or validation happen in callers or helper functions.\n"
                    "Every finding MUST quote an exact added line verbatim in `snippet`; ungrounded "
                    "findings are automatically discarded. Return an empty findings list if the PR is clean."
                )
            ),
            HumanMessage(
                content=(
                    f"PR Title: {pr_data['pr_title']}\n"
                    f"Review Profile: {cfg.profile}\n"
                    f"Path Instructions: {json.dumps(path_notes)}\n"
                    f"Skipped by path_filters: {json.dumps(skipped)}\n\n"
                    + (f"Repository Context:\n{context_text}\n\n" if context_text else "")
                    + f"Diff:\n{diff_for_llm}"
                    + (f"\n[Note: diff truncated at {max_diff_chars} of {len(filtered_diff)} chars]" if truncated else "")
                )
            ),
        ]
    )

    grounded = _ground_findings(result.findings, _extract_added_lines(filtered_diff))
    if cfg.profile == "chill":
        grounded = [f for f in grounded if not (f.get("kind") == "style" and f.get("severity") == "low")]

    sec_findings = [f for f in grounded if f.get("kind") == "security"]
    sty_findings = [f for f in grounded if f.get("kind") == "style"]

    verdict = result.verdict
    if truncated and verdict == "looks_good":
        verdict = "suggestions"

    overview = {
        "verdict": verdict,
        "what_changed": result.what_changed,
        "headline": result.headline,
        "key_risks": [f["message"] for f in sec_findings[:4]],
        "next_step": result.next_step,
    }
    markdown = format_pr_comment_markdown(
        pr_title=pr_data["pr_title"],
        status="completed",
        final_summary=result.headline,
        security_count=len(sec_findings),
        style_count=len(sty_findings),
        test_status="not_run",
        human_decision=None,
        review_overview=overview,
    )
    inline_comments = map_findings_to_inline_comments(
        diff_text=filtered_diff,
        security_findings=sec_findings,
        style_findings=sty_findings,
    )

    payload: dict[str, Any] = {
        "repo": repo_full_name,
        "pr_number": pr_number,
        "verdict": verdict,
        "context_stats": repo_ctx.stats(),
        "security_count": len(sec_findings),
        "style_count": len(sty_findings),
        "inline_comments_count": len(inline_comments),
        "markdown": markdown,
    }
    if not dry_run:
        has_critical = any(f.get("severity") == "critical" for f in sec_findings)
        posted = post_github_pr_review(
            repo_full_name=repo_full_name,
            pr_number=pr_number,
            body=markdown,
            inline_comments=inline_comments,
            request_changes=has_critical,
        )
        payload["posted"] = posted
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DiffGate standalone GitHub Action PR reviewer.")
    parser.add_argument("--repo", default=None, help="GitHub repository (owner/name).")
    parser.add_argument("--pr", type=int, default=None, help="Pull request number.")
    parser.add_argument("--workspace", default=os.environ.get("GITHUB_WORKSPACE", "."), help="Checked-out repo path.")
    parser.add_argument("--provider", default=os.environ.get("WORKER_PROVIDER", "openai"), choices=["openai", "anthropic"])
    parser.add_argument("--model", default=os.environ.get("WORKER_MODEL", "gpt-4o"))
    parser.add_argument("--dry-run", action="store_true", help="Print JSON output instead of posting to GitHub.")
    args = parser.parse_args(argv)

    repo, pr_num = _read_pr_target(args.repo, args.pr)
    out = review_pr(
        repo_full_name=repo,
        pr_number=pr_num,
        workspace=Path(args.workspace),
        provider=args.provider,
        model=args.model,
        github_token=os.environ.get("GITHUB_TOKEN"),
        dry_run=args.dry_run,
    )
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
