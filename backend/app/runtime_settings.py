import time
from typing import Any, Literal

import httpx

from app.config import ProviderName, Settings, get_settings
from app.security import decrypt_secret, encrypt_secret

# Curated model catalog shown in the React Settings container (users can also enter a custom model)
MODEL_CATALOG: dict[str, list[str]] = {
    "openai": [
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
        "gpt-4.1-mini",
        "gpt-4.1-nano",
        "o3-mini",
    ],
    "anthropic": [
        "claude-sonnet-4-20250514",
        "claude-3-7-sonnet-latest",
        "claude-3-5-sonnet-latest",
        "claude-3-5-haiku-latest",
    ],
    "embeddings": [
        "text-embedding-3-small",
        "text-embedding-3-large",
    ],
}

# Plain-English expectations for each model shown inside the Settings UI
MODEL_METADATA: dict[str, dict[str, str]] = {
    "gpt-4o": {
        "tier": "Recommended",
        "speed": "Medium",
        "cost": "$$",
        "expect": "Best OpenAI balance for real PR reviews: catches subtle SQLi, IDOR, and async bugs with low false positives.",
    },
    "gpt-4.1": {
        "tier": "Recommended",
        "speed": "Medium",
        "cost": "$$",
        "expect": "Strong instruction following and structured code-review fixes on multi-file diffs.",
    },
    "gpt-4o-mini": {
        "tier": "Budget / Fast",
        "speed": "Fast",
        "cost": "$",
        "expect": "Great for quick local tests & routing, but misses subtle security flaws (timing attacks, IDOR) and may hallucinate style notes.",
    },
    "gpt-4.1-mini": {
        "tier": "Balanced",
        "speed": "Fast",
        "cost": "$",
        "expect": "Sharper than gpt-4o-mini at similar speed; solid budget pick for workers.",
    },
    "gpt-4.1-nano": {
        "tier": "Ultra-Fast",
        "speed": "Fastest",
        "cost": "$",
        "expect": "Cheapest option for smoke tests only—expect lower security recall.",
    },
    "o3-mini": {
        "tier": "Reasoning",
        "speed": "Slower",
        "cost": "$$",
        "expect": "Deep logic tracing on tricky algorithms, billing math, or concurrency PRs.",
    },
    "claude-sonnet-4-20250514": {
        "tier": "Recommended",
        "speed": "Medium",
        "cost": "$$",
        "expect": "Top overall code-review quality, crisp plain-English walkthroughs, and accurate suggested fixes.",
    },
    "claude-3-7-sonnet-latest": {
        "tier": "Balanced",
        "speed": "Medium",
        "cost": "$$",
        "expect": "Strong security & architecture analysis with low false-positive noise.",
    },
    "claude-3-5-sonnet-latest": {
        "tier": "Balanced",
        "speed": "Medium",
        "cost": "$$",
        "expect": "Reliable multi-file PR reviewer with clean Python/TypeScript fix suggestions.",
    },
    "claude-3-5-haiku-latest": {
        "tier": "Budget / Fast",
        "speed": "Fast",
        "cost": "$",
        "expect": "Fast & inexpensive for routing or simple PRs; pair with Sonnet for security-critical reviews.",
    },
    "text-embedding-3-small": {
        "tier": "Recommended",
        "speed": "Fast",
        "cost": "$",
        "expect": "Default ChromaDB embedding model. Fast, cheap, and accurate for repo guidelines.",
    },
    "text-embedding-3-large": {
        "tier": "High Accuracy",
        "speed": "Medium",
        "cost": "$$",
        "expect": "Higher semantic recall for very large guideline libraries (re-index if switching).",
    },
}

SECRET_KEYS = {
    "openai_api_key",
    "anthropic_api_key",
    "github_token",
    "github_webhook_secret",
}

ALLOWED_SETTING_KEYS = SECRET_KEYS | {
    "supervisor_provider",
    "supervisor_model",
    "worker_provider",
    "worker_model",
    "fallback_provider",
    "fallback_model",
    "embedding_model",
    "max_iterations",
    "hitl_confidence_threshold",
    "hitl_require_approval_for_critical",
}


def mask_secret(value: str | None) -> str | None:
    """Return a non-sensitive masked preview of an API token (never expose full keys to UI)."""
    if not value:
        return None
    if value.startswith("sk-your-") or value.startswith("sk-ant-your-") or value.startswith("ghp_your-"):
        return None
    if len(value) <= 8:
        return "••••" + value[-2:]
    return f"{value[:6]}••••{value[-4:]}"


def _load_db_overrides() -> dict[str, str]:
    """Read dynamic runtime settings stored in Postgres `app_settings`."""
    try:
        from app.db.postgres import AppSetting, SessionLocal
    except Exception:
        # Standalone CLI / GitHub Action mode runs purely from env vars without DB packages
        return {}

    db = SessionLocal()
    try:
        rows = db.query(AppSetting).all()
        return {row.key: row.value for row in rows}
    except Exception:
        # Gracefully fall back to .env defaults if table isn't initialized yet
        return {}
    finally:
        db.close()


def get_effective_settings() -> Settings:
    """Merge `.env` defaults with runtime DB overrides so FastAPI and Celery stay in sync."""
    base = get_settings().model_copy()
    overrides = _load_db_overrides()

    for key, raw_val in overrides.items():
        if key not in ALLOWED_SETTING_KEYS:
            continue
        if key in SECRET_KEYS:
            # Decrypt Fernet-encrypted secrets stored at rest; empty string clears the token
            decrypted = decrypt_secret(raw_val) if raw_val else ""
            setattr(base, key, decrypted or None)
        elif key == "max_iterations":
            try:
                base.max_iterations = max(1, min(30, int(raw_val)))
            except ValueError:
                pass
        elif key == "hitl_confidence_threshold":
            try:
                base.hitl_confidence_threshold = max(0.0, min(1.0, float(raw_val)))
            except ValueError:
                pass
        elif key == "hitl_require_approval_for_critical":
            base.hitl_require_approval_for_critical = raw_val.lower() in {"true", "1", "yes"}
        elif key in {"supervisor_provider", "worker_provider", "fallback_provider"}:
            if raw_val in {"openai", "anthropic"}:
                setattr(base, key, raw_val)
        else:
            if raw_val:
                setattr(base, key, raw_val)

    return base


def get_public_settings() -> dict[str, Any]:
    """Return safe settings payload for the UI (tokens are masked, never returned raw)."""
    s = get_effective_settings()
    return {
        "tokens": {
            "openai_api_key": {
                "configured": s.is_provider_configured("openai"),
                "preview": mask_secret(s.openai_api_key),
            },
            "anthropic_api_key": {
                "configured": s.is_provider_configured("anthropic"),
                "preview": mask_secret(s.anthropic_api_key),
            },
            "github_token": {
                "configured": s.is_github_configured,
                "preview": mask_secret(s.github_token),
            },
            "github_webhook_secret": {
                "configured": bool(s.github_webhook_secret),
                "preview": mask_secret(s.github_webhook_secret),
            },
        },
        "models": {
            "supervisor_provider": s.supervisor_provider,
            "supervisor_model": s.supervisor_model,
            "worker_provider": s.worker_provider,
            "worker_model": s.worker_model,
            "fallback_provider": s.fallback_provider,
            "fallback_model": s.fallback_model,
            "embedding_model": s.embedding_model,
        },
        "guardrails": {
            "max_iterations": s.max_iterations,
            "hitl_confidence_threshold": s.hitl_confidence_threshold,
            "hitl_require_approval_for_critical": s.hitl_require_approval_for_critical,
        },
        "catalog": MODEL_CATALOG,
        "model_meta": MODEL_METADATA,
    }


def update_runtime_settings(updates: dict[str, Any]) -> dict[str, Any]:
    """Persist settings overrides to PostgreSQL `app_settings`.

    For secret keys:
    - Omitted / None -> keep existing value untouched
    - Non-empty string -> save new token
    - Listed in `clear_tokens` -> clear to empty string
    """
    from app.db.postgres import AppSetting, SessionLocal

    clear_tokens: set[str] = set(updates.get("clear_tokens") or [])
    db = SessionLocal()
    try:
        def _upsert(key: str, value: str) -> None:
            row = db.query(AppSetting).filter(AppSetting.key == key).first()
            if row:
                row.value = value
            else:
                db.add(AppSetting(key=key, value=value))

        for key in clear_tokens:
            if key in SECRET_KEYS:
                _upsert(key, "")

        for key, value in updates.items():
            if key not in ALLOWED_SETTING_KEYS or value is None:
                continue
            if key in SECRET_KEYS:
                stripped = str(value).strip()
                if stripped:
                    _upsert(key, encrypt_secret(stripped))
            elif key == "hitl_require_approval_for_critical":
                _upsert(key, "true" if value else "false")
            else:
                _upsert(key, str(value).strip())

        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    return get_public_settings()


def test_api_token(
    target: Literal["openai", "anthropic", "github"],
    token_override: str | None = None,
    model_override: str | None = None,
) -> dict[str, Any]:
    """Live-test an API token (either newly typed or already saved) and report status + latency."""
    s = get_effective_settings()
    start = time.perf_counter()

    def _elapsed_ms() -> int:
        return int((time.perf_counter() - start) * 1000)

    if target == "openai":
        api_key = (token_override or "").strip() or s.openai_api_key
        if not api_key or api_key.startswith("sk-your-"):
            return {"ok": False, "target": target, "message": "No OpenAI API key provided or saved."}
        model = (model_override or "").strip() or s.worker_model or "gpt-4o-mini"
        # Use OpenAI /v1/models check first so it works for every model and costs $0
        try:
            with httpx.Client(timeout=12.0) as client:
                res = client.get(
                    "https://api.openai.com/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                )
            if res.status_code == 200:
                return {
                    "ok": True,
                    "target": target,
                    "latency_ms": _elapsed_ms(),
                    "message": f"Valid OpenAI key (active target: {model}).",
                }
            return {
                "ok": False,
                "target": target,
                "latency_ms": _elapsed_ms(),
                "message": f"OpenAI rejected key (HTTP {res.status_code}): {res.text[:160]}",
            }
        except Exception as exc:
            return {"ok": False, "target": target, "message": f"Connection error: {exc}"}

    if target == "anthropic":
        api_key = (token_override or "").strip() or s.anthropic_api_key
        if not api_key or api_key.startswith("sk-ant-your-"):
            return {"ok": False, "target": target, "message": "No Anthropic API key provided or saved."}
        try:
            with httpx.Client(timeout=12.0) as client:
                res = client.get(
                    "https://api.anthropic.com/v1/models",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                    },
                )
            if res.status_code == 200:
                return {
                    "ok": True,
                    "target": target,
                    "latency_ms": _elapsed_ms(),
                    "message": "Valid Anthropic key.",
                }
            return {
                "ok": False,
                "target": target,
                "latency_ms": _elapsed_ms(),
                "message": f"Anthropic rejected key (HTTP {res.status_code}): {res.text[:160]}",
            }
        except Exception as exc:
            return {"ok": False, "target": target, "message": f"Connection error: {exc}"}

    if target == "github":
        token = (token_override or "").strip() or s.github_token
        if not token or token.startswith("ghp_your-"):
            return {"ok": False, "target": target, "message": "No GitHub token provided or saved."}
        try:
            with httpx.Client(timeout=12.0) as client:
                res = client.get(
                    "https://api.github.com/user",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "aos-pr-triage/0.2",
                    },
                )
            if res.status_code == 200:
                login = res.json().get("login", "unknown")
                return {
                    "ok": True,
                    "target": target,
                    "latency_ms": _elapsed_ms(),
                    "message": f"Authenticated as @{login}.",
                }
            return {
                "ok": False,
                "target": target,
                "latency_ms": _elapsed_ms(),
                "message": f"GitHub rejected token (HTTP {res.status_code}).",
            }
        except Exception as exc:
            return {"ok": False, "target": target, "message": f"Connection error: {exc}"}

    return {"ok": False, "target": target, "message": f"Unsupported target: {target}"}


def validate_provider_name(provider: str) -> ProviderName:
    if provider not in {"openai", "anthropic"}:
        raise ValueError(f"Unsupported provider: {provider}")
    return provider  # type: ignore[return-value]
