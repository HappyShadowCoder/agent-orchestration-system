from unittest.mock import MagicMock, patch

from app.agents.workers import (
    SecurityAssessment,
    SecurityFindingSchema,
    StyleFindingSchema,
    StyleReview,
    performance_style_node,
    security_node,
)


def _mock_llm(response):
    llm = MagicMock()
    structured = MagicMock()
    structured.invoke.return_value = response
    llm.with_structured_output.return_value = structured
    return llm


def test_style_node_drops_ungrounded_hallucinations_and_fake_type_notes():
    diff = (
        "diff --git a/helpers.py b/helpers.py\n"
        "+ def clamp_score(value: float, low: float = 0.0, high: float = 1.0) -> float:\n"
        "+     return max(low, min(high, value))\n"
        "+ active = [r for r in rows if r[\"expires_at\"] < current]\n"
    )
    review = StyleReview(
        findings=[
            # Phantom N+1 query with no matching snippet -> MUST be dropped
            StyleFindingSchema(
                category="performance",
                severity="high",
                message="Detected N+1 database query pattern inside a loop.",
                suggestion="Use eager loading.",
                snippet=None,
            ),
            # Fake missing type annotation on already-annotated def -> MUST be dropped
            StyleFindingSchema(
                category="style",
                severity="medium",
                message="Missing type annotations for function parameters and return type.",
                suggestion="Add type hints.",
                snippet="def clamp_score(value: float, low: float = 0.0, high: float = 1.0) -> float:",
            ),
            # Valid grounded finding (duplicated twice) -> MUST keep exactly 1 copy with line number
            StyleFindingSchema(
                category="maintainability",
                severity="high",
                message="Inverted expiry comparison keeps expired entries instead of active ones.",
                suggestion="Use > instead of <.",
                snippet='active = [r for r in rows if r["expires_at"] < current]',
            ),
            StyleFindingSchema(
                category="maintainability",
                severity="high",
                message="Inverted expiry comparison keeps expired entries instead of active ones.",
                suggestion="Use > instead of <.",
                snippet='active = [r for r in rows if r["expires_at"] < current]',
            ),
        ],
        summary="Checked style.",
    )
    state = {"thread_id": "t-ground-style", "pr_title": "helpers", "diff_text": diff}
    with (
        patch("app.agents.workers.get_worker_llm", return_value=_mock_llm(review)),
        patch("app.agents.workers.lookup_coding_guidelines") as mock_g,
        patch("app.agents.workers.log_tool_call"),
        patch("app.agents.workers._load_run_repo_config") as mock_cfg,
    ):
        from app.repo_config import RepoConfig

        mock_cfg.return_value = RepoConfig(profile="assertive")
        mock_g.invoke.return_value = {"guidelines": ["Add type annotations"], "past_lessons": []}
        out = performance_style_node(state)

    notes = out["style_findings"]
    assert len(notes) == 1
    assert "Inverted expiry" in notes[0]["message"]
    assert notes[0]["line"] == 4


def test_security_node_renumbers_colliding_llm_ids_and_drops_ungrounded():
    diff = (
        "diff --git a/hook.py b/hook.py\n"
        "+ data = yaml.load(raw_body, Loader=yaml.Loader)\n"
        "+ is_valid = provided_sig == expected\n"
        "+ response = requests.get(endpoint_url, timeout=10)\n"
    )
    assessment = SecurityAssessment(
        findings=[
            # Hallucinated snippet not present in diff -> MUST be dropped
            SecurityFindingSchema(
                rule_id="SEC-001",
                severity="high",
                message="Hardcoded AWS secret detected.",
                recommendation="Remove it.",
                snippet="aws_key = 'FAKE_LINE_NOT_IN_DIFF'",
            ),
            # Valid distinct LLM finding colliding with static SEC-001 -> renumbered to AI-SEC-01
            SecurityFindingSchema(
                rule_id="SEC-001",
                severity="high",
                message="Potential SSRF: unvalidated remote URL passed to requests.get.",
                recommendation="Validate scheme and host allowlist.",
                snippet="response = requests.get(endpoint_url, timeout=10)",
            ),
        ],
        summary="Reviewed.",
    )
    state = {"thread_id": "t-ground-sec", "pr_title": "hook", "diff_text": diff}
    with (
        patch("app.agents.workers.get_worker_llm", return_value=_mock_llm(assessment)),
        patch("app.agents.workers.query_episodic_memory", return_value=[]),
        patch("app.agents.workers.log_tool_call"),
        patch("app.agents.workers._load_run_repo_config") as mock_cfg,
    ):
        from app.repo_config import RepoConfig

        mock_cfg.return_value = RepoConfig(profile="assertive")
        out = security_node(state)

    findings = out["security_findings"]
    assert not any("AWS secret" in f["message"] for f in findings)
    rule_ids = {f["rule_id"] for f in findings}
    assert "SEC-006" in rule_ids
    assert "SEC-009" in rule_ids
    assert "AI-SEC-01" in rule_ids
    assert len(findings) == 3


def test_chunk_diff_by_file_preserves_large_multifile_prs_and_reports_omissions():
    from app.agents.workers import _chunk_diff_by_file

    file_a = "diff --git a/a.py b/a.py\n" + ("+ x = 1\n" * 400)
    file_b = "diff --git a/b.py b/b.py\n" + ("+ y = 2\n" * 400)
    file_c = "diff --git a/c.py b/c.py\n+ z = 3\n"
    chunks, omitted = _chunk_diff_by_file(file_a + file_b + file_c, max_chars=4000)
    # file_a (~3.2k) gets chunk 1; file_b (~3.2k) + file_c (32B) pack cleanly into chunk 2
    assert len(chunks) == 2
    assert omitted == 0
    joined = "".join(chunks)
    assert "diff --git a/a.py b/a.py" in joined
    assert "diff --git a/b.py b/b.py" in joined
    assert "diff --git a/c.py b/c.py" in joined

    # Verify anything past max_chunks is reported instead of silently dropped
    many = "".join(f"diff --git a/f{i}.py b/f{i}.py\n+ a = {i}\n" for i in range(6))
    capped_chunks, omitted_chars = _chunk_diff_by_file(many, max_chars=40, max_chunks=2)
    assert len(capped_chunks) == 2
    assert omitted_chars > 0


def test_api_key_middleware_blocks_unauthenticated_when_configured(monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import app

    monkeypatch.setattr("app.main.get_settings", lambda: Settings(aos_api_key="super-secret-test-key"))
    with TestClient(app) as client:
        # /health remains public
        assert client.get("/health").status_code == 200
        # Protected route rejects missing or wrong key
        assert client.get("/sample-prs").status_code == 401
        assert client.get("/sample-prs", headers={"Authorization": "Bearer wrong"}).status_code == 401
        # Valid Bearer or X-API-Key succeeds
        assert client.get("/sample-prs", headers={"Authorization": "Bearer super-secret-test-key"}).status_code == 200
        assert client.get("/sample-prs", headers={"X-API-Key": "super-secret-test-key"}).status_code == 200


def test_partial_review_cannot_be_marked_looks_good():
    from app.agents.supervisor import ReviewOverviewSchema, generate_review_overview

    big_diff = "".join(f"diff --git a/f{i}.py b/f{i}.py\n" + ("+ x = 1\n" * 600) for i in range(12))
    fake_overview = ReviewOverviewSchema(
        verdict="looks_good",
        review_effort=2,
        merge_risk="minimal",
        what_changed="Added files.",
        headline="Looks clean.",
        key_risks=[],
        next_step="Merge.",
    )
    with patch("app.agents.supervisor.get_worker_llm", return_value=_mock_llm(fake_overview)):
        data = generate_review_overview("Huge PR", big_diff, [], [])

    assert data["verdict"] != "looks_good"
    assert data["verdict"] == "suggestions"
    assert data["merge_risk"] != "minimal"
    assert any("partial review" in r.lower() for r in data["key_risks"])

    # Failing tests must force action_required and at least high merge risk
    with patch("app.agents.supervisor.get_worker_llm", return_value=_mock_llm(fake_overview)):
        failed_data = generate_review_overview(
            "Small PR", "+ x = 1\n", [], [], test_results={"status": "failed"}
        )
    assert failed_data["verdict"] == "action_required"
    assert failed_data["merge_risk"] == "high"
    assert any("test" in r.lower() and "fail" in r.lower() for r in failed_data["key_risks"])

    # Timed-out tests must also never produce looks_good
    with patch("app.agents.supervisor.get_worker_llm", return_value=_mock_llm(fake_overview)):
        timeout_data = generate_review_overview(
            "Small PR", "+ x = 1\n", [], [], test_results={"status": "timeout"}
        )
    assert timeout_data["verdict"] == "action_required"
    assert timeout_data["merge_risk"] == "medium"
    assert any("timed out" in r.lower() for r in timeout_data["key_risks"])
