import hashlib
import hmac
import logging
import re
from typing import Any

import httpx

from app.runtime_settings import get_effective_settings

logger = logging.getLogger(__name__)

_PR_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)/pull/(?P<number>\d+)/?(?:[?#].*)?$"
)
_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<new_start>\d+)(?:,\d+)? @@")


def parse_github_pr_url(url: str) -> tuple[str, str, int]:
    """Extract (owner, repo, pr_number) from a standard GitHub Pull Request URL."""
    match = _PR_URL_RE.match(url.strip())
    if not match:
        raise ValueError(
            "Invalid GitHub PR URL. Expected format: https://github.com/<owner>/<repo>/pull/<number>"
        )
    return match.group("owner"), match.group("repo"), int(match.group("number"))


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    secret: str | None,
    allow_unsigned: bool = False,
) -> bool:
    """Validate GitHub's X-Hub-Signature-256 HMAC header using constant-time comparison.

    Fails closed when no secret is configured unless `allow_unsigned=True` is explicitly set.
    """
    if not secret:
        return allow_unsigned
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def _github_headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    settings = get_effective_settings()
    headers = {
        "Accept": accept,
        "User-Agent": "aos-pr-triage/0.2",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if settings.is_github_configured:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    return headers


def fetch_repo_config_yaml(owner: str, repo: str, ref: str | None = None) -> str | None:
    """Fetch `.aos.yml`, `.aos.yaml`, or `.coderabbit.yaml` from a GitHub repo root if present."""
    candidates = [".aos.yml", ".aos.yaml", ".coderabbit.yaml", ".coderabbit.yml"]
    with httpx.Client(timeout=10.0, follow_redirects=True) as client:
        for name in candidates:
            url = f"https://api.github.com/repos/{owner}/{repo}/contents/{name}"
            params = {"ref": ref} if ref else None
            try:
                res = client.get(
                    url,
                    headers=_github_headers("application/vnd.github.raw"),
                    params=params,
                )
                if res.status_code == 200 and res.text.strip():
                    return res.text[:20000]
            except Exception:
                continue
    return None


def fetch_github_pr(owner: str, repo: str, pr_number: int) -> dict[str, Any]:
    """Fetch PR metadata (title, HTML URL), unified diff, and optional `.aos.yml` config."""
    api_url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{pr_number}"
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        meta_res = client.get(api_url, headers=_github_headers("application/vnd.github+json"))
        meta_res.raise_for_status()
        meta = meta_res.json()

        diff_res = client.get(api_url, headers=_github_headers("application/vnd.github.v3.diff"))
        diff_res.raise_for_status()
        diff_text = diff_res.text

    head_sha = (meta.get("head") or {}).get("sha")
    repo_config_yaml = fetch_repo_config_yaml(owner, repo, ref=head_sha)

    return {
        "repo_full_name": f"{owner}/{repo}",
        "pr_number": pr_number,
        "pr_title": meta.get("title") or f"PR #{pr_number}",
        "github_url": meta.get("html_url") or f"https://github.com/{owner}/{repo}/pull/{pr_number}",
        "diff_text": diff_text[:30000],  # Cap huge diffs to control LLM context costs
        "repo_config_yaml": repo_config_yaml,
    }


def parse_unified_diff_added_lines(diff_text: str) -> list[dict[str, Any]]:
    """Parse added ('+') lines in a unified git diff into exact GitHub (path, new_line) coordinates.

    GitHub's Pull Request Review API rejects raw diff line indices—it requires the
    destination file's line number (`side: "RIGHT"`).
    """
    entries: list[dict[str, Any]] = []
    current_path: str | None = None
    new_line_no: int | None = None

    for raw_idx, line in enumerate(diff_text.splitlines(), start=1):
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target == "/dev/null":
                current_path = None
            else:
                current_path = target[2:] if target.startswith("b/") else target
            new_line_no = None
            continue

        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            new_line_no = int(hunk_match.group("new_start"))
            continue

        if current_path is None or new_line_no is None:
            continue

        if line.startswith("+") and not line.startswith("+++"):
            entries.append(
                {
                    "path": current_path,
                    "new_line": new_line_no,
                    "raw_line": raw_idx,
                    "content": line[1:],
                }
            )
            new_line_no += 1
        elif line.startswith(" "):
            new_line_no += 1
        # Deleted lines ("-") do not advance the RIGHT-side line number

    return entries


def _format_inline_body(finding: dict[str, Any], kind: str) -> str:
    severity = str(finding.get("severity") or "medium").upper()
    message = str(finding.get("message") or "").strip()
    advice = str(finding.get("recommendation") or finding.get("suggestion") or "").strip()
    suggested_fix = str(finding.get("suggested_fix") or "").strip()

    lines = [f"**[{kind} · {severity}]** {message}"]
    if advice:
        lines.append(f"\n**How to fix:** {advice}")
    if suggested_fix and "```" not in suggested_fix:
        lines.append("\n```suggestion\n" + suggested_fix + "\n```")
    return "\n".join(lines)


def map_findings_to_inline_comments(
    diff_text: str,
    security_findings: list[dict[str, Any]],
    style_findings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Map security and style findings onto valid GitHub inline review comments.

    Matches by:
    1. Exact raw diff line index (used by deterministic static scanner).
    2. Verbatim snippet substring inside added lines (used by LLM findings).
    Multiple findings on the same (path, new_line) are combined into one clean thread.
    """
    added_lines = parse_unified_diff_added_lines(diff_text)
    if not added_lines:
        return []

    by_raw_line = {e["raw_line"]: e for e in added_lines}
    grouped: dict[tuple[str, int], list[str]] = {}

    def _resolve(finding: dict[str, Any]) -> dict[str, Any] | None:
        raw_line = finding.get("line")
        if isinstance(raw_line, int) and raw_line in by_raw_line:
            return by_raw_line[raw_line]

        snippet = str(finding.get("snippet") or "").strip()
        if not snippet:
            return None

        preferred_path = str(finding.get("file_path") or "").strip()
        # First try preferred file path if provided
        if preferred_path:
            for e in added_lines:
                if (e["path"] == preferred_path or e["path"].endswith(preferred_path)) and snippet in e["content"]:
                    return e
        # Fall back to exact trimmed match across all added lines
        for e in added_lines:
            if e["content"].strip() == snippet or (len(snippet) >= 12 and snippet in e["content"]):
                return e
        return None

    for kind, items in (("Security", security_findings), ("Quality", style_findings)):
        for finding in items:
            target = _resolve(finding)
            if not target:
                continue
            key = (target["path"], target["new_line"])
            grouped.setdefault(key, []).append(_format_inline_body(finding, kind))

    return [
        {
            "path": path,
            "line": line_no,
            "side": "RIGHT",
            "body": "\n\n---\n\n".join(bodies),
        }
        for (path, line_no), bodies in grouped.items()
    ]


def post_github_pr_comment(repo_full_name: str, pr_number: int, body: str) -> str:
    """Post a markdown triage summary comment onto a GitHub Pull Request."""
    settings = get_effective_settings()
    if not settings.is_github_configured:
        raise RuntimeError(
            "GITHUB_TOKEN is not configured. Add it in Settings or .env with 'pull_requests:write' scope."
        )

    url = f"https://api.github.com/repos/{repo_full_name}/issues/{pr_number}/comments"
    with httpx.Client(timeout=20.0) as client:
        res = client.post(url, headers=_github_headers(), json={"body": body})
        res.raise_for_status()
        data = res.json()
        return data.get("html_url", f"https://github.com/{repo_full_name}/pull/{pr_number}")


def post_github_pr_review(
    repo_full_name: str,
    pr_number: int,
    body: str,
    inline_comments: list[dict[str, Any]],
    request_changes: bool = False,
) -> dict[str, Any]:
    """Post a full GitHub Pull Request Review with inline diff comments and suggestion blocks.

    Gracefully handles two common GitHub API 422 cases:
    - Token owner authored the PR -> retries with event='COMMENT' (GitHub forbids REQUEST_CHANGES on own PR).
    - Inline line mismatch -> falls back to top-level PR comment so posting never silently fails.
    """
    settings = get_effective_settings()
    if not settings.is_github_configured:
        raise RuntimeError(
            "GITHUB_TOKEN is not configured. Add it in Settings or .env with 'pull_requests:write' scope."
        )

    url = f"https://api.github.com/repos/{repo_full_name}/pulls/{pr_number}/reviews"
    event = "REQUEST_CHANGES" if request_changes else "COMMENT"
    payload: dict[str, Any] = {
        "body": body,
        "event": event,
    }
    if inline_comments:
        payload["comments"] = inline_comments

    with httpx.Client(timeout=25.0) as client:
        res = client.post(url, headers=_github_headers(), json=payload)

        # Retry as COMMENT if GitHub refuses REQUEST_CHANGES on user's own PR
        if res.status_code == 422 and event == "REQUEST_CHANGES":
            payload["event"] = "COMMENT"
            res = client.post(url, headers=_github_headers(), json=payload)

        if res.status_code in (200, 201):
            data = res.json()
            return {
                "comment_url": data.get("html_url", f"https://github.com/{repo_full_name}/pull/{pr_number}"),
                "inline_comments_posted": len(inline_comments),
                "mode": "review",
                "event": payload["event"],
            }

        # Fallback: if inline positions were rejected, post the summary comment instead
        if res.status_code == 422 and inline_comments:
            logger.warning(
                "GitHub rejected inline review comments on %s#%s (%s); falling back to issue comment.",
                repo_full_name,
                pr_number,
                res.text[:200],
            )
            comment_url = post_github_pr_comment(repo_full_name, pr_number, body)
            return {
                "comment_url": comment_url,
                "inline_comments_posted": 0,
                "mode": "comment_fallback",
                "event": "COMMENT",
            }

        res.raise_for_status()
        raise RuntimeError(f"Unexpected GitHub API status: {res.status_code}")


def format_pr_comment_markdown(
    pr_title: str,
    status: str,
    final_summary: str | None,
    security_count: int,
    style_count: int,
    test_status: str | None,
    human_decision: str | None,
    review_overview: dict[str, Any] | None = None,
) -> str:
    """Format a clear, plain-English markdown PR review summary suitable for GitHub."""
    if review_overview:
        effort = review_overview.get("review_effort")
        risk = review_overview.get("merge_risk")
        meta_bits = [
            f"**Security:** {security_count} finding(s)",
            f"**Code Quality:** {style_count} note(s)",
            f"**Tests:** `{test_status or 'skipped'}`",
        ]
        if effort:
            meta_bits.append(f"**Review Effort:** `{effort}/5`")
        if risk:
            meta_bits.append(f"**Merge Risk:** `{str(risk).upper()}`")

        lines = [
            f"## PR Walkthrough — {review_overview.get('headline', pr_title)}",
            "",
            f"**What changed:** {review_overview.get('what_changed', '')}",
            "",
            " · ".join(meta_bits),
        ]
        if human_decision:
            lines.append(f"**Decision:** `{human_decision.upper()}`")
        file_summaries = review_overview.get("file_summaries") or []
        if file_summaries:
            lines.extend(
                [
                    "",
                    "### Changed Files",
                    "| File | Summary |",
                    "| --- | --- |",
                ]
            )
            for entry in file_summaries:
                lines.append(f"| `{entry.get('path', '')}` | {entry.get('summary', '')} |")
        risks = review_overview.get("key_risks") or []
        if risks:
            lines.extend(["", "### Key Things to Notice"])
            for item in risks:
                lines.append(f"- {item}")
        seq = str(review_overview.get("sequence_diagram") or "").strip()
        if seq.startswith("sequenceDiagram"):
            lines.extend(
                [
                    "",
                    "### Flow Diagram",
                    "```mermaid",
                    seq,
                    "```",
                ]
            )
        next_step = review_overview.get("next_step")
        if next_step:
            lines.extend(["", f"**Recommended next step:** {next_step}"])
        return "\n".join(lines)

    lines = [
        f"## PR Review Summary: `{status.upper()}`",
        "",
        f"**PR:** {pr_title}",
        f"**Security:** {security_count} finding(s) · **Code Quality:** {style_count} note(s) · **Tests:** `{test_status or 'skipped'}`",
    ]
    if human_decision:
        lines.append(f"**Decision:** `{human_decision.upper()}`")
    lines.extend(["", "---", "", final_summary or "Review completed with no summary text."])
    return "\n".join(lines)
