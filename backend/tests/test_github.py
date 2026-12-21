import hashlib
import hmac
import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.db.postgres import PRRun, SessionLocal
from app.github import (
    format_pr_comment_markdown,
    parse_github_pr_url,
    verify_webhook_signature,
)
from app.main import app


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
    assert verify_webhook_signature(body, None, None) is True


def test_format_pr_comment_markdown():
    md = format_pr_comment_markdown(
        pr_title="Fix auth check",
        status="completed",
        final_summary="All checks passed.",
        security_count=0,
        style_count=2,
        test_status="passed",
        human_decision="approved",
    )
    assert "## AOS Multi-Agent PR Triage: `COMPLETED`" in md
    assert "**Security Findings:** 0" in md
    assert "**Human Escalation Decision:** `APPROVED`" in md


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

    try:
        with (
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
