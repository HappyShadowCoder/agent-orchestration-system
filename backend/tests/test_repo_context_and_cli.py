from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from app.cli_review import CLIFinding, CLIReviewResult, review_pr
from app.repo_context import build_repo_context

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_build_repo_context_collects_full_file_callers_and_definitions(tmp_path: Path):
    # Create helper definition in another module
    (tmp_path / "auth.py").write_text(
        "def require_owner(user_id: int, owner_id: int) -> None:\n"
        "    if user_id != owner_id:\n"
        "        raise PermissionError('forbidden')\n",
        encoding="utf-8",
    )
    # Create changed service module calling require_owner
    (tmp_path / "invoices.py").write_text(
        "from auth import require_owner\n\n"
        "def delete_invoice(invoice_id: int, user_id: int, owner_id: int) -> bool:\n"
        "    require_owner(user_id, owner_id)\n"
        "    return True\n",
        encoding="utf-8",
    )
    # Create caller in another module
    (tmp_path / "routes.py").write_text(
        "from invoices import delete_invoice\n\n"
        "def handle_delete(inv_id: int, uid: int, oid: int) -> dict:\n"
        "    delete_invoice(inv_id, uid, oid)\n"
        "    return {'ok': True}\n",
        encoding="utf-8",
    )
    diff = (
        "diff --git a/invoices.py b/invoices.py\n"
        "--- a/invoices.py\n"
        "+++ b/invoices.py\n"
        "@@ -3,3 +3,3 @@\n"
        "+    require_owner(user_id, owner_id)\n"
    )
    ctx = build_repo_context(tmp_path, diff)
    assert ctx.stats()["files_loaded"] == 1
    assert ctx.changed_files[0]["path"] == "invoices.py"
    assert "from auth import require_owner" in ctx.changed_files[0]["content"]
    assert any(d["symbol"] == "require_owner" and d["path"] == "auth.py" for d in ctx.definitions)
    assert any(c["symbol"] == "delete_invoice" and c["path"] == "routes.py" for c in ctx.callers)

    rendered = ctx.format_for_prompt()
    assert "### Full Changed Files" in rendered
    assert "### Callers of Changed Functions" in rendered
    assert "### Referenced Helper Definitions" in rendered


def test_build_repo_context_blocks_traversal_and_symlinks(tmp_path: Path):
    outside = tmp_path / "secret.py"
    outside.write_text("SECRET = 'top-secret'\n", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "link.py").symlink_to(outside)

    diff = (
        "diff --git a/../secret.py b/../secret.py\n"
        "+++ b/../secret.py\n"
        "@@ -1 +1 @@\n"
        "+SECRET = 'top-secret'\n"
        "diff --git a/link.py b/link.py\n"
        "+++ b/link.py\n"
        "@@ -1 +1 @@\n"
        "+SECRET = 'top-secret'\n"
    )
    ctx = build_repo_context(repo, diff)
    assert ctx.is_empty


def test_cli_review_dry_run_uses_repo_context_and_grounds_findings(tmp_path: Path):
    (tmp_path / "app.py").write_text(
        "def run_query(db, uid: str):\n"
        '    return db.execute(f"SELECT * FROM users WHERE id={uid}")\n',
        encoding="utf-8",
    )
    diff = (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,2 +1,2 @@\n"
        '+    return db.execute(f"SELECT * FROM users WHERE id={uid}")\n'
    )
    fake_pr = {
        "repo_full_name": "acme/demo",
        "pr_number": 7,
        "pr_title": "Add user query",
        "github_url": "https://github.com/acme/demo/pull/7",
        "diff_text": diff,
        "repo_config_yaml": None,
    }
    fake_review = CLIReviewResult(
        verdict="action_required",
        what_changed="Added a user query helper.",
        headline="SQL injection risk.",
        findings=[
            # Valid grounded finding
            CLIFinding(
                rule_id="DG-01",
                kind="security",
                severity="critical",
                message="Potential SQL injection via f-string.",
                recommendation="Use parameterized query.",
                file_path="app.py",
                snippet='return db.execute(f"SELECT * FROM users WHERE id={uid}")',
                suggested_fix='return db.execute("SELECT * FROM users WHERE id = ?", (uid,))',
            ),
            # Hallucinated snippet not in diff -> must be dropped
            CLIFinding(
                rule_id="DG-02",
                kind="security",
                severity="high",
                message="Fake leak.",
                recommendation="Remove it.",
                snippet="api_key = 'NOT_IN_DIFF'",
            ),
        ],
        next_step="Parameterize the query.",
    )
    fake_llm = MagicMock()
    fake_structured = MagicMock()
    fake_structured.invoke.return_value = fake_review
    fake_llm.with_structured_output.return_value = fake_structured

    with (
        patch("app.cli_review.fetch_github_pr", return_value=fake_pr),
        patch("app.cli_review._build_llm", return_value=fake_llm),
        patch("app.cli_review.post_github_pr_review") as mock_post,
    ):
        out = review_pr("acme/demo", 7, workspace=tmp_path, dry_run=True)

    assert out["verdict"] == "action_required"
    assert out["context_stats"]["files_loaded"] == 1
    assert out["security_count"] == 1
    assert out["inline_comments_count"] == 1
    mock_post.assert_not_called()


def test_github_action_and_example_workflow_are_valid_yaml():
    action = yaml.safe_load((_REPO_ROOT / "action.yml").read_text(encoding="utf-8"))
    assert action["runs"]["using"] == "composite"
    assert "openai-api-key" in action["inputs"]

    wf = yaml.safe_load(
        (_REPO_ROOT / ".github/workflows/diffgate-review.example.yml").read_text(encoding="utf-8")
    )
    on_block = wf.get("on") if "on" in wf else wf.get(True, {})
    assert "pull_request" in on_block
    assert wf["permissions"]["pull-requests"] == "write"
