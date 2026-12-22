from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.db.postgres import PRChatMessage, PRRun, SessionLocal
from app.github import format_pr_comment_markdown
from app.main import app
from app.repo_config import (
    filter_diff_by_paths,
    matching_path_instructions,
    parse_repo_config,
)


def test_parse_repo_config_supports_coderabbit_nested_reviews_schema():
    raw = """
reviews:
  profile: chill
  sequence_diagrams: false
  path_filters:
    - "!**/*.lock"
    - "!dist/**"
  path_instructions:
    - path: "backend/app/routes/**"
      instructions: "Always verify ownership."
"""
    cfg = parse_repo_config(raw)
    assert cfg.profile == "chill"
    assert cfg.sequence_diagrams is False
    assert "!**/*.lock" in cfg.path_filters
    assert len(cfg.path_instructions) == 1


def test_filter_diff_and_match_path_instructions():
    diff = """diff --git a/package-lock.json b/package-lock.json
--- a/package-lock.json
+++ b/package-lock.json
@@ -1 +1 @@
+{"lock": true}
diff --git a/backend/app/routes/users.py b/backend/app/routes/users.py
--- a/backend/app/routes/users.py
+++ b/backend/app/routes/users.py
@@ -1 +1 @@
+def get_user(): pass
"""
    cfg = parse_repo_config(
        """
path_filters:
  - "!package-lock.json"
path_instructions:
  - path: "backend/app/routes/**"
    instructions: "Check auth."
"""
    )
    filtered, skipped = filter_diff_by_paths(diff, cfg.path_filters)
    assert skipped == ["package-lock.json"]
    assert "package-lock.json" not in filtered
    assert "backend/app/routes/users.py" in filtered

    matched = matching_path_instructions(filtered, cfg)
    assert len(matched) == 1
    assert matched[0]["instructions"] == "Check auth."


def test_markdown_includes_mermaid_sequence_diagram():
    md = format_pr_comment_markdown(
        pr_title="API update",
        status="completed",
        final_summary="",
        security_count=0,
        style_count=0,
        test_status="passed",
        human_decision=None,
        review_overview={
            "what_changed": "Updated flow.",
            "headline": "Looks good.",
            "key_risks": [],
            "sequence_diagram": "sequenceDiagram\n  Client->>API: GET /users\n  API-->>Client: 200 OK",
            "next_step": "Merge.",
        },
    )
    assert "```mermaid" in md
    assert "sequenceDiagram" in md


def test_pr_chat_endpoints_and_save_learning():
    tid = "chat-smoke-run"
    db = SessionLocal()
    try:
        db.add(PRRun(thread_id=tid, pr_title="chat test", diff_text="+ x = 1", status="completed"))
        db.commit()

        fake_llm = MagicMock()
        fake_llm.invoke.return_value = MagicMock(content="Use parameterized queries instead.")

        with (
            patch("app.main.get_worker_llm", return_value=fake_llm),
            patch("app.main.store_episodic_memory") as mock_store,
            TestClient(app) as client,
        ):
            res = client.post(
                f"/runs/{tid}/chat",
                json={"message": "Prefer early returns in helpers.", "save_as_learning": True},
            )
            assert res.status_code == 201
            assert res.json()["role"] == "assistant"
            assert "parameterized" in res.json()["content"]
            mock_store.assert_called_once()

            hist = client.get(f"/runs/{tid}/chat")
            assert hist.status_code == 200
            assert len(hist.json()) == 2
    finally:
        db.query(PRChatMessage).filter(PRChatMessage.thread_id == tid).delete()
        db.query(PRRun).filter(PRRun.thread_id == tid).delete()
        db.commit()
        db.close()
