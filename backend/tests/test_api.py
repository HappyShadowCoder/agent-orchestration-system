from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.db.postgres import PRRun, SessionLocal
from app.main import app


def test_sample_prs_endpoint():
    with TestClient(app) as client:
        res = client.get("/sample-prs")
        assert res.status_code == 200
        data = res.json()
        assert len(data) == 3
        keys = {item["key"] for item in data}
        assert "critical-sqli-secret" in keys


def test_create_run_enqueues_celery_task():
    fake_task = MagicMock(id="celery-task-123")
    created_thread_id = None
    try:
        with (
            patch("app.main.run_pr_triage_task.delay", return_value=fake_task) as mock_delay,
            TestClient(app) as client,
        ):
            res = client.post(
                "/runs",
                json={
                    "pr_title": "test(api): smoke test enqueue",
                    "diff_text": "+ def ping() -> str:\n+     return 'pong'",
                },
            )
            assert res.status_code == 202
            body = res.json()
            created_thread_id = body["thread_id"]
            assert body["status"] == "queued"
            assert body["task_id"] == "celery-task-123"
            assert created_thread_id.startswith("pr-")
            mock_delay.assert_called_once_with(created_thread_id)
    finally:
        if created_thread_id:
            db = SessionLocal()
            try:
                db.query(PRRun).filter(PRRun.thread_id == created_thread_id).delete()
                db.commit()
            finally:
                db.close()


def test_delete_run_removes_record_and_returns_204():
    tid = "delete-smoke-run"
    db = SessionLocal()
    try:
        db.add(PRRun(thread_id=tid, pr_title="delete test", diff_text="+ pass", status="completed"))
        db.commit()
    finally:
        db.close()

    with TestClient(app) as client:
        res = client.delete(f"/runs/{tid}")
        assert res.status_code == 204
        assert client.get(f"/runs/{tid}").status_code == 404
        assert client.delete(f"/runs/{tid}").status_code == 404
