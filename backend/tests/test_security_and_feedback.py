from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.agents.tools import run_sandboxed_pytest
from app.db.postgres import AppSetting, DismissedFinding, EscalationRequest, PRRun, SessionLocal
from app.github import verify_webhook_signature
from app.main import app
from app.security import decrypt_secret, encrypt_secret, is_encrypted


def test_fernet_roundtrip_and_legacy_plaintext_fallback():
    enc = encrypt_secret("sk-proj-supersecret-123456")
    assert is_encrypted(enc)
    assert "supersecret" not in enc
    assert decrypt_secret(enc) == "sk-proj-supersecret-123456"
    # Legacy plaintext transparently returned
    assert decrypt_secret("legacy-plain-token") == "legacy-plain-token"


def test_settings_encrypts_secret_at_rest_in_postgres():
    db = SessionLocal()
    try:
        with TestClient(app) as client:
            res = client.put(
                "/settings",
                json={"github_webhook_secret": "whsec_encrypted_check_7777"},
            )
            assert res.status_code == 200
            row = db.query(AppSetting).filter(AppSetting.key == "github_webhook_secret").first()
            assert row is not None
            assert row.value.startswith("enc:v1:")
            assert "whsec_encrypted_check_7777" not in row.value
            assert decrypt_secret(row.value) == "whsec_encrypted_check_7777"
    finally:
        db.query(AppSetting).filter(AppSetting.key == "github_webhook_secret").delete()
        db.commit()
        db.close()


def test_webhook_fails_closed_without_secret():
    body = b'{"action":"opened"}'
    assert verify_webhook_signature(body, None, None) is False
    assert verify_webhook_signature(body, None, None, allow_unsigned=True) is True


def test_pytest_runner_blocks_path_traversal():
    res = run_sandboxed_pytest.invoke({"target_path": "../../../etc"})
    assert res["status"] == "skipped"
    assert "outside repository root" in res["summary"]


def test_atomic_escalation_resolve_blocks_double_resume():
    db = SessionLocal()
    tid = "atomic-test-thread"
    esc_id = None
    try:
        run = PRRun(thread_id=tid, pr_title="atomic test", diff_text="+ x = 1", status="awaiting_human")
        db.add(run)
        db.commit()
        db.refresh(run)

        esc = EscalationRequest(
            thread_id=tid,
            run_id=run.id,
            reason="Critical test",
            severity="critical",
            proposed_action="Block PR",
            status="pending",
        )
        db.add(esc)
        db.commit()
        db.refresh(esc)
        esc_id = esc.id

        fake_task = MagicMock(id="resume-1")
        with (
            patch("app.main.resume_pr_triage_task.delay", return_value=fake_task) as mock_delay,
            TestClient(app) as client,
        ):
            r1 = client.post(
                f"/escalations/{esc_id}/resolve",
                json={"decision": "approved", "feedback": "First click"},
            )
            assert r1.status_code == 200
            r2 = client.post(
                f"/escalations/{esc_id}/resolve",
                json={"decision": "rejected", "feedback": "Double click"},
            )
            assert r2.status_code == 409
            mock_delay.assert_called_once()
    finally:
        db.query(EscalationRequest).filter(EscalationRequest.thread_id == tid).delete()
        db.query(PRRun).filter(PRRun.thread_id == tid).delete()
        db.commit()
        db.close()


def test_dismiss_and_undo_finding_feedback_loop():
    db = SessionLocal()
    tid = "fp-test-thread"
    try:
        db.add(PRRun(thread_id=tid, pr_title="fp test", diff_text="+ print('hi')", status="completed"))
        db.commit()

        with (
            patch("app.main.store_episodic_memory") as mock_store,
            patch("app.main.delete_episodic_memory") as mock_delete,
            TestClient(app) as client,
        ):
            create = client.post(
                f"/runs/{tid}/findings/dismiss",
                json={
                    "finding_kind": "style",
                    "fingerprint": "style:print:avoid print",
                    "rule_id": "style",
                    "message": "Avoid print in prod",
                    "snippet": "print('hi')",
                    "reason": "CLI helper script",
                },
            )
            assert create.status_code == 201
            dismiss_id = create.json()["id"]
            mock_store.assert_called_once()

            detail = client.get(f"/runs/{tid}")
            assert detail.status_code == 200
            assert len(detail.json()["dismissed_findings"]) == 1

            undo = client.delete(f"/runs/{tid}/findings/dismiss/{dismiss_id}")
            assert undo.status_code == 204
            mock_delete.assert_called_once_with(f"fp-{dismiss_id}")
    finally:
        db.query(DismissedFinding).filter(DismissedFinding.thread_id == tid).delete()
        db.query(PRRun).filter(PRRun.thread_id == tid).delete()
        db.commit()
        db.close()
