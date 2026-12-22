import hashlib
import hmac
import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.db.postgres import PRRun, SessionLocal
from app.github import (
    format_pr_comment_markdown,
    map_findings_to_inline_comments,
    parse_github_pr_url,
    parse_unified_diff_added_lines,
    post_github_pr_review,
    verify_webhook_signature,
)
from app.main import app


SAMPLE_DIFF = """diff --git a/app/db.py b/app/db.py
--- a/app/db.py
+++ b/app/db.py
@@ -10,3 +10,5 @@
 def get_user(db, uid):
-    return None
+    row = db.execute(f"SELECT * FROM users WHERE id = {uid}").fetchone()
+    return row
"""


def test_parse_github_pr_url():
    owner, repo, num = parse_github_pr_url("https://github.com/fastapi/fastapi/pull/12345/")
    assert (owner, repo, num) == ("fastapi", "fastapi", 12345)

    with pytest.raises(ValueError):
        parse_github_pr_url("https://example.com/not-a-pr")


def test_verify_webhook_signature():
    body = b'{"action":"opened"}'
    secret = "top-secret"
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_webhook_signature(body, sig, secret) is True
    assert verify_webhook_signature(body, "sha256=deadbeef", secret) is False
    # Fail-closed by default when secret is unset
    assert verify_webhook_signature(body, None, None) is False
    assert verify_webhook_signature(body, None, None, allow_unsigned=True) is True


def test_parse_unified_diff_added_lines_computes_right_side_line_numbers():
    entries = parse_unified_diff_added_lines(SAMPLE_DIFF)
    assert len(entries) == 2
    # Context line is line 10, deleted line doesn't advance RIGHT line, first '+' is line 11
    assert entries[0]["path"] == "app/db.py"
    assert entries[0]["new_line"] == 11
    assert entries[0]["raw_line"] == 7
    assert entries[1]["new_line"] == 12


def test_map_findings_to_inline_comments_groups_same_line_and_adds_suggestion():
    sec = [
        {
            "severity": "critical",
            "line": 7,
            "message": "Potential SQL injection via f-string.",
            "recommendation": "Use parameterized queries.",
            "suggested_fix": 'row = db.execute("SELECT * FROM users WHERE id = :id", {"id": uid}).fetchone()',
        }
    ]
    style = [
        {
            "severity": "low",
            "file_path": "app/db.py",
            "snippet": 'row = db.execute(f"SELECT * FROM users WHERE id = {uid}").fetchone()',
            "message": "Consider adding type annotations.",
        }
    ]
    comments = map_findings_to_inline_comments(SAMPLE_DIFF, sec, style)
    assert len(comments) == 1
    c = comments[0]
    assert c["path"] == "app/db.py"
    assert c["line"] == 11
    assert c["side"] == "RIGHT"
    assert "```suggestion" in c["body"]
    assert "Security · CRITICAL" in c["body"]
    assert "Quality · LOW" in c["body"]


def test_post_github_pr_review_retries_as_comment_for_own_pr():
    res_422 = MagicMock(status_code=422, text="Can not request changes on your own pull request")
    res_200 = MagicMock(status_code=200)
    res_200.json.return_value = {"html_url": "https://github.com/octocat/repo/pull/1#review-1"}

    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = [res_422, res_200]

    fake_settings = MagicMock(is_github_configured=True, github_token="ghp_test")
    with (
        patch("app.github.get_effective_settings", return_value=fake_settings),
        patch("app.github.httpx.Client", return_value=mock_client),
    ):
        result = post_github_pr_review(
            repo_full_name="octocat/repo",
            pr_number=1,
            body="Summary",
            inline_comments=[{"path": "app/db.py", "line": 11, "side": "RIGHT", "body": "Fix SQLi"}],
            request_changes=True,
        )
        assert result["mode"] == "review"
        assert result["event"] == "COMMENT"
        assert result["inline_comments_posted"] == 1


def test_format_pr_comment_markdown_with_ai_overview():
    md = format_pr_comment_markdown(
        pr_title="Fix auth check",
        status="completed",
        final_summary="Fallback text.",
        security_count=1,
        style_count=2,
        test_status="passed",
        human_decision="approved",
        review_overview={
            "what_changed": "Added a user lookup endpoint.",
            "headline": "Hold merge until SQL query is parameterized.",
            "key_risks": ["Query input is interpolated directly into SQL."],
            "next_step": "Switch to bound query parameters.",
        },
    )
    assert "What changed:** Added a user lookup endpoint." in md
    assert "Hold merge until SQL query is parameterized." in md
    assert "Switch to bound query parameters." in md


def test_github_webhook_ping_and_pr_opened():
    fake_pr = {
        "repo_full_name": "octocat/hello-world",
        "pr_number": 42,
        "pr_title": "Add greeting helper",
        "github_url": "https://github.com/octocat/hello-world/pull/42",
        "diff_text": "+ def greet() -> str:\n+     return 'hi'",
    }
    fake_task = MagicMock(id="gh-task-1")
    created_thread_id = None

    fake_eff = MagicMock(github_webhook_secret=None, allow_unsigned_webhooks=True)
    try:
        with (
            patch("app.main.get_effective_settings", return_value=fake_eff),
            patch("app.main.fetch_github_pr", return_value=fake_pr),
            patch("app.main.run_pr_triage_task.delay", return_value=fake_task) as mock_delay,
            TestClient(app) as client,
        ):
            ping = client.post("/webhooks/github", headers={"X-GitHub-Event": "ping"}, json={})
            assert ping.status_code == 202
            assert ping.json() == {"status": "pong"}

            payload = {
                "action": "opened",
                "repository": {"full_name": "octocat/hello-world"},
                "pull_request": {"number": 42},
            }
            res = client.post(
                "/webhooks/github",
                headers={"X-GitHub-Event": "pull_request"},
                content=json.dumps(payload),
            )
            assert res.status_code == 202
            body = res.json()
            created_thread_id = body["thread_id"]
            assert body["repo_full_name"] == "octocat/hello-world"
            assert body["pr_number"] == 42
            mock_delay.assert_called_once_with(created_thread_id)
    finally:
        if created_thread_id:
            db = SessionLocal()
            try:
                db.query(PRRun).filter(PRRun.thread_id == created_thread_id).delete()
                db.commit()
            finally:
                db.close()
