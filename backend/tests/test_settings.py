from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.db.postgres import AppSetting, SessionLocal
from app.main import app
from app.runtime_settings import mask_secret


def test_mask_secret():
    assert mask_secret(None) is None
    assert mask_secret("sk-your-openai-key-here") is None
    assert mask_secret("sk-proj-1234567890ABCD") == "sk-pro••••ABCD"
    assert mask_secret("short") == "••••rt"


def test_settings_get_put_and_never_leaks_raw_keys():
    db = SessionLocal()
    try:
        # Clean test keys before/after
        with TestClient(app) as client:
            res = client.get("/settings")
            assert res.status_code == 200
            data = res.json()
            assert "tokens" in data
            assert "models" in data
            assert "catalog" in data
            assert "openai" in data["catalog"]
            assert "anthropic" in data["catalog"]

            put = client.put(
                "/settings",
                json={
                    "supervisor_provider": "openai",
                    "supervisor_model": "gpt-4o-mini",
                    "max_iterations": 6,
                    "github_webhook_secret": "whsec_test_9999",
                },
            )
            assert put.status_code == 200
            body = put.json()
            assert body["models"]["supervisor_model"] == "gpt-4o-mini"
            assert body["guardrails"]["max_iterations"] == 6
            # Confirm raw secret is never returned
            assert "whsec_test_9999" not in str(body)
            assert body["tokens"]["github_webhook_secret"]["configured"] is True
            assert body["tokens"]["github_webhook_secret"]["preview"] == "whsec_••••9999"
    finally:
        db.query(AppSetting).filter(
            AppSetting.key.in_(
                ["supervisor_provider", "supervisor_model", "max_iterations", "github_webhook_secret"]
            )
        ).delete(synchronize_session=False)
        db.commit()
        db.close()


def test_settings_test_endpoint_openai_and_github():
    mock_res = MagicMock(status_code=200)
    mock_res.json.return_value = {"login": "HappyShadowCoder"}
    mock_client = MagicMock()
    mock_client.__enter__.return_value.get.return_value = mock_res

    with (
        patch("app.runtime_settings.httpx.Client", return_value=mock_client),
        TestClient(app) as client,
    ):
        gh = client.post("/settings/test", json={"target": "github", "token": "ghp_fake_token"})
        assert gh.status_code == 200
        assert gh.json()["ok"] is True
        assert "HappyShadowCoder" in gh.json()["message"]

        oa = client.post(
            "/settings/test",
            json={"target": "openai", "token": "sk-proj-fake", "model": "gpt-4o-mini"},
        )
        assert oa.status_code == 200
        assert oa.json()["ok"] is True
