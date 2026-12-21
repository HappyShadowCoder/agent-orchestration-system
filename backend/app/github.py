import hashlib
import hmac
import re
from typing import Any

import httpx

from app.runtime_settings import get_effective_settings

_PR_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)/pull/(?P<number>\d+)/?(?:[?#].*)?$"
)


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
) -> bool:
    """Validate GitHub's X-Hub-Signature-256 HMAC header using constant-time comparison."""
    if not secret:
        # No secret configured -> allow local unsigned webhook testing
        return True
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


def fetch_github_pr(owner: str, repo: str, pr_number: int) -> dict[str, Any]:
    """Fetch PR metadata (title, HTML URL) and unified diff from the GitHub REST API."""
    api_url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{pr_number}"
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        meta_res = client.get(api_url, headers=_github_headers("application/vnd.github+json"))
        meta_res.raise_for_status()
        meta = meta_res.json()

        diff_res = client.get(api_url, headers=_github_headers("application/vnd.github.v3.diff"))
        diff_res.raise_for_status()
        diff_text = diff_res.text

    return {
        "repo_full_name": f"{owner}/{repo}",
        "pr_number": pr_number,
        "pr_title": meta.get("title") or f"PR #{pr_number}",
        "github_url": meta.get("html_url") or f"https://github.com/{owner}/{repo}/pull/{pr_number}",
        "diff_text": diff_text[:30000],  # Cap huge diffs to control LLM context costs
    }


def post_github_pr_comment(repo_full_name: str, pr_number: int, body: str) -> str:
    """Post a markdown triage summary comment onto a GitHub Pull Request."""
    settings = get_effective_settings()
    if not settings.is_github_configured:
        raise RuntimeError(
            "GITHUB_TOKEN is not configured in .env. Set a token with 'repo' or 'pull_requests:write' scope."
        )

    url = f"https://api.github.com/repos/{repo_full_name}/issues/{pr_number}/comments"
    with httpx.Client(timeout=20.0) as client:
        res = client.post(url, headers=_github_headers(), json={"body": body})
        res.raise_for_status()
        data = res.json()
        return data.get("html_url", f"https://github.com/{repo_full_name}/pull/{pr_number}")


def format_pr_comment_markdown(
    pr_title: str,
    status: str,
    final_summary: str | None,
    security_count: int,
    style_count: int,
    test_status: str | None,
    human_decision: str | None,
) -> str:
    """Format a structured markdown PR review comment suitable for GitHub."""
    lines = [
        f"## AOS Multi-Agent PR Triage: `{status.upper()}`",
        "",
        f"**PR:** {pr_title}",
        f"**Security Findings:** {security_count} · **Style/Perf Notes:** {style_count} · **Tests:** `{test_status or 'skipped'}`",
    ]
    if human_decision:
        lines.append(f"**Human Escalation Decision:** `{human_decision.upper()}`")
    lines.extend(["", "---", "", final_summary or "Triage completed with no summary text."])
    return "\n".join(lines)
