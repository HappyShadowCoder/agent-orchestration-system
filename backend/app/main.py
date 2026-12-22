import asyncio
import hmac
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

import httpx
import redis.asyncio as aioredis
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import desc, func, text, update
from sqlalchemy.orm import Session

from app.agents.graph import get_graph
from app.agents.supervisor import generate_review_overview
from app.config import get_settings
from app.db.chroma import (
    add_guideline,
    delete_episodic_memory,
    delete_guideline,
    get_chroma_client,
    list_episodic_memories,
    list_guidelines,
    query_episodic_memory,
    query_guidelines,
    seed_default_guidelines,
    store_episodic_memory,
)
from app.db.postgres import (
    DismissedFinding,
    EscalationRequest,
    PRChatMessage,
    PRRun,
    ToolAuditLog,
    get_db,
    init_db,
)
from app.github import (
    fetch_github_pr,
    format_pr_comment_markdown,
    map_findings_to_inline_comments,
    parse_github_pr_url,
    post_github_pr_review,
    verify_webhook_signature,
)
from app.llm import get_worker_llm
from app.repo_config import (
    filter_diff_by_paths,
    parse_repo_config,
    summarize_repo_config,
)
from app.runtime_settings import (
    get_effective_settings,
    get_public_settings,
    test_api_token,
    update_runtime_settings,
)
from app.sample_prs import SAMPLE_PRS
from app.schemas import (
    AddGuidelineRequest,
    AuditLogResponse,
    ChatMessageRequest,
    ChatMessageResponse,
    CreateRunFromGitHubRequest,
    CreateRunRequest,
    CreateRunResponse,
    DismissedFindingResponse,
    DismissFindingRequest,
    EscalationResponse,
    ResolveEscalationRequest,
    ResolveEscalationResponse,
    RunDetailResponse,
    RunSummaryResponse,
    SamplePRResponse,
    TestTokenRequest,
    UpdateSettingsRequest,
)
from app.worker.events import channel_name, get_redis_client, get_run_history, history_key
from app.worker.tasks import resume_pr_triage_task, run_pr_triage_task

logger = logging.getLogger(__name__)
settings = get_settings()

_TERMINAL_EVENTS = {"completed", "failed", "interrupted"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize Postgres tables and seed default ChromaDB guidelines on startup."""
    init_db()
    try:
        seed_default_guidelines()
    except Exception as exc:
        logger.warning("Could not seed ChromaDB guidelines on startup: %s", exc)
    yield


app = FastAPI(
    title="Agent Orchestration System API",
    description="Autonomous PR & Code-Review Triage powered by LangGraph, Celery, Redis, PostgreSQL, and ChromaDB.",
    version="0.1.0",
    lifespan=lifespan,
)

_ALLOWED_ORIGINS = [
    origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_PUBLIC_PATHS = {"/health", "/docs", "/openapi.json", "/redoc", "/webhooks/github"}


@app.middleware("http")
async def require_api_key_if_configured(request: Request, call_next):
    """Opt-in bearer / X-API-Key auth for non-localhost deployments.

    When AOS_API_KEY is unset (local dev), requests pass through unchanged.
    When AOS_API_KEY is set, every non-public endpoint requires a constant-time match.
    """
    expected_key = get_settings().aos_api_key
    if (
        expected_key
        and request.method != "OPTIONS"
        and request.url.path not in _PUBLIC_PATHS
    ):
        auth_header = request.headers.get("authorization", "")
        bearer = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        provided = request.headers.get("x-api-key") or bearer
        if not provided or not hmac.compare_digest(provided, expected_key):
            return JSONResponse(status_code=401, content={"detail": "Invalid or missing API key."})
    return await call_next(request)


@app.get("/health")
def health_check(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Check connectivity across PostgreSQL, Redis, ChromaDB, and LLM configuration."""
    pg_ok = False
    redis_ok = False
    chroma_ok = False

    try:
        db.execute(text("SELECT 1"))
        pg_ok = True
    except Exception as exc:
        logger.warning("Postgres healthcheck failed: %s", exc)

    try:
        import redis as sync_redis

        client = sync_redis.Redis.from_url(settings.redis_url)
        redis_ok = bool(client.ping())
    except Exception as exc:
        logger.warning("Redis healthcheck failed: %s", exc)

    try:
        get_chroma_client().heartbeat()
        chroma_ok = True
    except Exception as exc:
        logger.warning("ChromaDB healthcheck failed: %s", exc)

    effective = get_effective_settings()
    return {
        "status": "ok" if (pg_ok and redis_ok and chroma_ok) else "degraded",
        "services": {
            "postgres": pg_ok,
            "redis": redis_ok,
            "chromadb": chroma_ok,
        },
        "models": {
            "supervisor": f"{effective.supervisor_provider}:{effective.supervisor_model}",
            "worker": f"{effective.worker_provider}:{effective.worker_model}",
            "embedding": effective.embedding_model,
            "openai_configured": effective.is_provider_configured("openai"),
            "anthropic_configured": effective.is_provider_configured("anthropic"),
            "github_configured": effective.is_github_configured,
        },
        "guardrails": {
            "max_iterations": effective.max_iterations,
            "hitl_confidence_threshold": effective.hitl_confidence_threshold,
            "require_approval_for_critical": effective.hitl_require_approval_for_critical,
        },
    }


@app.get("/settings")
def get_settings_endpoint() -> dict[str, Any]:
    """Return masked API token status, active model selections, guardrails, and model catalog."""
    return get_public_settings()


@app.put("/settings")
def update_settings_endpoint(payload: UpdateSettingsRequest) -> dict[str, Any]:
    """Save API tokens, model choices, and guardrails to Postgres `app_settings`."""
    return update_runtime_settings(payload.model_dump(exclude_none=True))


@app.post("/settings/test")
def test_token_endpoint(payload: TestTokenRequest) -> dict[str, Any]:
    """Validate an OpenAI, Anthropic, or GitHub API token (newly entered or saved)."""
    return test_api_token(
        target=payload.target,
        token_override=payload.token,
        model_override=payload.model,
    )


@app.get("/sample-prs", response_model=list[SamplePRResponse])
def get_sample_prs() -> list[dict[str, str]]:
    """Return built-in sample PR diffs for one-click local demos."""
    return SAMPLE_PRS


@app.post("/runs", response_model=CreateRunResponse, status_code=202)
def create_run(payload: CreateRunRequest, db: Session = Depends(get_db)) -> CreateRunResponse:
    """Create a PR triage run in Postgres and enqueue it onto Celery."""
    thread_id = f"pr-{uuid.uuid4().hex[:12]}"
    pr_run = PRRun(
        thread_id=thread_id,
        pr_title=payload.pr_title.strip(),
        diff_text=payload.diff_text,
        repo_config_yaml=payload.repo_config_yaml,
        status="queued",
    )
    db.add(pr_run)
    db.commit()
    db.refresh(pr_run)

    async_result = run_pr_triage_task.delay(thread_id)
    return CreateRunResponse(
        id=pr_run.id,
        thread_id=thread_id,
        task_id=async_result.id,
        pr_title=pr_run.pr_title,
        status=pr_run.status,
    )


@app.post("/runs/from-github", response_model=CreateRunResponse, status_code=202)
def create_run_from_github(
    payload: CreateRunFromGitHubRequest,
    db: Session = Depends(get_db),
) -> CreateRunResponse:
    """Fetch a live Pull Request diff from GitHub URL and enqueue multi-agent triage."""
    try:
        owner, repo, pr_number = parse_github_pr_url(payload.pr_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        pr_data = fetch_github_pr(owner, repo, pr_number)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"GitHub API error fetching PR #{pr_number}: {exc.response.text[:300]}",
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch GitHub PR: {exc}") from exc

    if not pr_data["diff_text"].strip():
        raise HTTPException(status_code=400, detail="Fetched GitHub PR contains an empty diff.")

    thread_id = f"pr-{uuid.uuid4().hex[:12]}"
    pr_run = PRRun(
        thread_id=thread_id,
        pr_title=pr_data["pr_title"][:255],
        diff_text=pr_data["diff_text"],
        repo_config_yaml=pr_data.get("repo_config_yaml"),
        status="queued",
        repo_full_name=pr_data["repo_full_name"],
        pr_number=pr_data["pr_number"],
        github_url=pr_data["github_url"],
    )
    db.add(pr_run)
    db.commit()
    db.refresh(pr_run)

    async_result = run_pr_triage_task.delay(thread_id)
    return CreateRunResponse(
        id=pr_run.id,
        thread_id=thread_id,
        task_id=async_result.id,
        pr_title=pr_run.pr_title,
        status=pr_run.status,
        repo_full_name=pr_run.repo_full_name,
        pr_number=pr_run.pr_number,
        github_url=pr_run.github_url,
    )


@app.post("/webhooks/github", status_code=202)
async def github_webhook(
    request: Request,
    x_github_event: str | None = Header(default=None),
    x_hub_signature_256: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Receive GitHub pull_request webhooks and trigger autonomous triage."""
    raw_body = await request.body()
    eff = get_effective_settings()
    if not verify_webhook_signature(
        raw_body,
        x_hub_signature_256,
        eff.github_webhook_secret,
        allow_unsigned=eff.allow_unsigned_webhooks,
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing GitHub webhook signature. Configure GITHUB_WEBHOOK_SECRET in Settings.",
        )

    if x_github_event == "ping":
        return {"status": "pong"}

    if x_github_event != "pull_request":
        return {"status": "ignored", "event": x_github_event}

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Malformed webhook JSON payload.") from exc

    action = payload.get("action")
    if action not in {"opened", "synchronize", "reopened"}:
        return {"status": "ignored", "action": action}

    repo_full_name = (payload.get("repository") or {}).get("full_name")
    pr_info = payload.get("pull_request") or {}
    pr_number = pr_info.get("number")
    if not repo_full_name or not pr_number or "/" not in repo_full_name:
        raise HTTPException(status_code=400, detail="Missing repository or pull_request metadata.")

    owner, repo = repo_full_name.split("/", 1)
    try:
        pr_data = fetch_github_pr(owner, repo, int(pr_number))
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"GitHub API error fetching PR #{pr_number}: {exc.response.text[:300]}",
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch GitHub PR: {exc}") from exc

    thread_id = f"pr-{uuid.uuid4().hex[:12]}"
    pr_run = PRRun(
        thread_id=thread_id,
        pr_title=pr_data["pr_title"][:255],
        diff_text=pr_data["diff_text"],
        repo_config_yaml=pr_data.get("repo_config_yaml"),
        status="queued",
        repo_full_name=pr_data["repo_full_name"],
        pr_number=pr_data["pr_number"],
        github_url=pr_data["github_url"],
    )
    db.add(pr_run)
    db.commit()
    db.refresh(pr_run)

    async_result = run_pr_triage_task.delay(thread_id)
    return {
        "status": "queued",
        "thread_id": thread_id,
        "task_id": async_result.id,
        "repo_full_name": pr_run.repo_full_name,
        "pr_number": pr_run.pr_number,
    }


@app.post("/runs/{thread_id}/generate-overview")
def generate_run_overview(thread_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Generate and persist a real AI plain-English Review Overview for any run (including past runs)."""
    pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
    if not pr_run:
        raise HTTPException(status_code=404, detail=f"Run '{thread_id}' not found.")

    security_findings: list[dict[str, Any]] = []
    style_findings: list[dict[str, Any]] = []
    test_results: dict[str, Any] | None = None
    human_decision: str | None = None
    human_feedback: str | None = None
    try:
        snapshot = get_graph().get_state({"configurable": {"thread_id": thread_id}})
        values = snapshot.values or {}
        security_findings = values.get("security_findings") or []
        style_findings = values.get("style_findings") or []
        test_results = values.get("test_results")
        human_decision = values.get("human_decision")
        human_feedback = values.get("human_feedback")
    except Exception as exc:
        logger.warning("Could not load checkpoint for overview %s: %s", thread_id, exc)

    overview = generate_review_overview(
        pr_title=pr_run.pr_title,
        diff_text=pr_run.diff_text,
        security_findings=security_findings,
        style_findings=style_findings,
        test_results=test_results,
        human_decision=human_decision,
        human_feedback=human_feedback,
        include_sequence_diagram=parse_repo_config(pr_run.repo_config_yaml).sequence_diagrams,
    )
    pr_run.review_overview_json = json.dumps(overview)
    db.commit()
    return {"thread_id": thread_id, "review_overview": overview}


@app.post("/runs/{thread_id}/post-github-comment")
def post_run_github_comment(thread_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Post an inline GitHub PR Review (with suggestion blocks) + summary comment."""
    pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
    if not pr_run:
        raise HTTPException(status_code=404, detail=f"Run '{thread_id}' not found.")
    if not pr_run.repo_full_name or not pr_run.pr_number:
        raise HTTPException(status_code=400, detail="This run is not linked to a GitHub PR.")

    security_findings: list[dict[str, Any]] = []
    style_findings: list[dict[str, Any]] = []
    test_status = None
    human_decision = None
    review_overview: dict[str, Any] | None = None
    if pr_run.review_overview_json:
        try:
            review_overview = json.loads(pr_run.review_overview_json)
        except json.JSONDecodeError:
            pass

    try:
        snapshot = get_graph().get_state({"configurable": {"thread_id": thread_id}})
        values = snapshot.values or {}
        security_findings = values.get("security_findings") or []
        style_findings = values.get("style_findings") or []
        test_status = (values.get("test_results") or {}).get("status")
        human_decision = values.get("human_decision")
        if not review_overview:
            review_overview = values.get("review_overview")
    except Exception:
        pass

    markdown = format_pr_comment_markdown(
        pr_title=pr_run.pr_title,
        status=pr_run.status,
        final_summary=pr_run.final_summary,
        security_count=len(security_findings),
        style_count=len(style_findings),
        test_status=test_status,
        human_decision=human_decision,
        review_overview=review_overview,
    )

    inline_comments = map_findings_to_inline_comments(
        diff_text=pr_run.diff_text,
        security_findings=security_findings,
        style_findings=style_findings,
    )
    has_critical = any(f.get("severity") == "critical" for f in security_findings)
    request_changes = has_critical and human_decision != "rejected"

    try:
        result = post_github_pr_review(
            repo_full_name=pr_run.repo_full_name,
            pr_number=pr_run.pr_number,
            body=markdown,
            inline_comments=inline_comments,
            request_changes=request_changes,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"GitHub API error posting review: {exc.response.text[:300]}",
        ) from exc

    pr_run.github_comment_url = result["comment_url"]
    db.commit()
    return {**result, "thread_id": thread_id}


@app.get("/runs", response_model=list[RunSummaryResponse])
def list_runs(
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[RunSummaryResponse]:
    """List recent PR triage runs with pending escalation counts."""
    runs = db.query(PRRun).order_by(desc(PRRun.created_at)).limit(limit).all()
    if not runs:
        return []

    pending_counts = dict(
        db.query(EscalationRequest.run_id, func.count(EscalationRequest.id))
        .filter(EscalationRequest.status == "pending")
        .group_by(EscalationRequest.run_id)
        .all()
    )

    return [
        RunSummaryResponse(
            id=run.id,
            thread_id=run.thread_id,
            pr_title=run.pr_title,
            status=run.status,
            final_summary=run.final_summary,
            repo_full_name=run.repo_full_name,
            pr_number=run.pr_number,
            github_url=run.github_url,
            github_comment_url=run.github_comment_url,
            created_at=run.created_at,
            updated_at=run.updated_at,
            pending_escalations=pending_counts.get(run.id, 0),
        )
        for run in runs
    ]


@app.delete("/runs/{thread_id}", status_code=204)
def delete_run(thread_id: str, db: Session = Depends(get_db)) -> None:
    """Delete a PR review run and clean up related logs, escalations, checkpoints, and Redis history."""
    pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
    if not pr_run:
        raise HTTPException(status_code=404, detail=f"Run '{thread_id}' not found.")

    db.query(ToolAuditLog).filter(ToolAuditLog.thread_id == thread_id).delete()
    db.query(DismissedFinding).filter(DismissedFinding.thread_id == thread_id).delete()
    db.query(PRChatMessage).filter(PRChatMessage.thread_id == thread_id).delete()
    db.query(EscalationRequest).filter(EscalationRequest.thread_id == thread_id).delete()
    db.delete(pr_run)
    db.commit()

    # Best-effort cleanup of LangGraph checkpoint rows, Redis replay history, and episodic summary
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        try:
            db.execute(text(f"DELETE FROM {table} WHERE thread_id = :tid"), {"tid": thread_id})
            db.commit()
        except Exception:
            db.rollback()

    try:
        get_redis_client().delete(history_key(thread_id))
    except Exception as exc:
        logger.warning("Could not delete Redis history for %s: %s", thread_id, exc)

    try:
        delete_episodic_memory(f"run-{thread_id}")
    except Exception as exc:
        logger.warning("Could not delete ChromaDB memory for %s: %s", thread_id, exc)


@app.get("/runs/{thread_id}", response_model=RunDetailResponse)
def get_run_detail(thread_id: str, db: Session = Depends(get_db)) -> RunDetailResponse:
    """Return full state, specialist findings, tool audit logs, escalations, and event history."""
    pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
    if not pr_run:
        raise HTTPException(status_code=404, detail=f"Run '{thread_id}' not found.")

    audit_logs = (
        db.query(ToolAuditLog)
        .filter(ToolAuditLog.thread_id == thread_id)
        .order_by(ToolAuditLog.created_at.asc())
        .all()
    )
    escalations = (
        db.query(EscalationRequest)
        .filter(EscalationRequest.thread_id == thread_id)
        .order_by(EscalationRequest.created_at.desc())
        .all()
    )
    dismissed = (
        db.query(DismissedFinding)
        .filter(DismissedFinding.thread_id == thread_id)
        .order_by(DismissedFinding.created_at.desc())
        .all()
    )

    # Pull structured specialist outputs from LangGraph's durable PostgresSaver checkpoint
    security_findings: list[dict[str, Any]] = []
    style_findings: list[dict[str, Any]] = []
    test_results: dict[str, Any] | None = None
    human_decision: str | None = None
    human_feedback: str | None = None
    review_overview: dict[str, Any] | None = None
    if pr_run.review_overview_json:
        try:
            review_overview = json.loads(pr_run.review_overview_json)
        except json.JSONDecodeError:
            pass
    try:
        snapshot = get_graph().get_state({"configurable": {"thread_id": thread_id}})
        values = snapshot.values or {}
        security_findings = values.get("security_findings") or []
        style_findings = values.get("style_findings") or []
        test_results = values.get("test_results")
        human_decision = values.get("human_decision")
        human_feedback = values.get("human_feedback")
        if not review_overview:
            review_overview = values.get("review_overview")
    except Exception as exc:
        logger.warning("Could not load LangGraph checkpoint for %s: %s", thread_id, exc)

    try:
        events = get_run_history(thread_id)
    except Exception as exc:
        logger.warning("Could not load Redis event history for %s: %s", thread_id, exc)
        events = []

    cfg = parse_repo_config(pr_run.repo_config_yaml)
    _, skipped_files = filter_diff_by_paths(pr_run.diff_text, cfg.path_filters)
    repo_config_summary = summarize_repo_config(cfg, skipped_files)

    return RunDetailResponse(
        id=pr_run.id,
        thread_id=pr_run.thread_id,
        pr_title=pr_run.pr_title,
        diff_text=pr_run.diff_text,
        status=pr_run.status,
        final_summary=pr_run.final_summary,
        review_overview=review_overview,
        repo_config=repo_config_summary,
        repo_full_name=pr_run.repo_full_name,
        pr_number=pr_run.pr_number,
        github_url=pr_run.github_url,
        github_comment_url=pr_run.github_comment_url,
        created_at=pr_run.created_at,
        updated_at=pr_run.updated_at,
        security_findings=security_findings,
        style_findings=style_findings,
        test_results=test_results,
        human_decision=human_decision,
        human_feedback=human_feedback,
        audit_logs=[
            AuditLogResponse(
                id=log.id,
                agent_name=log.agent_name,
                tool_name=log.tool_name,
                input_summary=log.input_summary,
                output_summary=log.output_summary,
                created_at=log.created_at,
            )
            for log in audit_logs
        ],
        escalations=[
            EscalationResponse(
                id=esc.id,
                thread_id=esc.thread_id,
                run_id=esc.run_id,
                pr_title=pr_run.pr_title,
                reason=esc.reason,
                severity=esc.severity,
                proposed_action=esc.proposed_action,
                status=esc.status,
                human_feedback=esc.human_feedback,
                created_at=esc.created_at,
                resolved_at=esc.resolved_at,
            )
            for esc in escalations
        ],
        dismissed_findings=[
            DismissedFindingResponse(
                id=d.id,
                thread_id=d.thread_id,
                repo_full_name=d.repo_full_name,
                finding_kind=d.finding_kind,
                fingerprint=d.fingerprint,
                rule_id=d.rule_id,
                message=d.message,
                snippet=d.snippet,
                reason=d.reason,
                created_at=d.created_at,
            )
            for d in dismissed
        ],
        events=events,
    )


@app.get("/runs/{thread_id}/stream")
async def stream_run_events(thread_id: str, request: Request) -> StreamingResponse:
    """Server-Sent Events endpoint: replays Redis history then streams live Pub/Sub updates."""

    async def event_generator():
        redis_client = aioredis.from_url(settings.redis_url, decode_responses=True)
        pubsub = redis_client.pubsub()
        await pubsub.subscribe(channel_name(thread_id))

        seen_keys: set[str] = set()
        try:
            # 1. Replay events emitted before the SSE connection opened
            history = get_run_history(thread_id)
            for evt in history:
                dedup_key = f"{evt.get('timestamp')}:{evt.get('type')}:{evt.get('node')}"
                seen_keys.add(dedup_key)
                yield f"data: {json.dumps(evt, default=str)}\n\n"
            if history and history[-1].get("type") in _TERMINAL_EVENTS:
                return

            # 2. Stream live events from Redis Pub/Sub until a terminal event or disconnect
            while True:
                if await request.is_disconnected():
                    break
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg and msg.get("type") == "message":
                    raw = msg["data"]
                    try:
                        parsed = json.loads(raw)
                        dedup_key = f"{parsed.get('timestamp')}:{parsed.get('type')}:{parsed.get('node')}"
                        if dedup_key in seen_keys:
                            continue
                        seen_keys.add(dedup_key)
                        yield f"data: {raw}\n\n"
                        if parsed.get("type") in _TERMINAL_EVENTS:
                            break
                    except json.JSONDecodeError:
                        continue
                else:
                    # Keep SSE connection open through idle LLM calls
                    yield ": keepalive\n\n"
                    await asyncio.sleep(0.25)
        finally:
            await pubsub.unsubscribe(channel_name(thread_id))
            await pubsub.aclose()
            await redis_client.aclose()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/escalations", response_model=list[EscalationResponse])
def list_escalations(
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[EscalationResponse]:
    """List HITL escalation tickets, optionally filtered by status (pending/approved/rejected)."""
    query = (
        db.query(EscalationRequest, PRRun.pr_title)
        .join(PRRun, EscalationRequest.run_id == PRRun.id)
        .order_by(desc(EscalationRequest.created_at))
    )
    if status:
        query = query.filter(EscalationRequest.status == status)

    rows = query.all()
    return [
        EscalationResponse(
            id=esc.id,
            thread_id=esc.thread_id,
            run_id=esc.run_id,
            pr_title=pr_title,
            reason=esc.reason,
            severity=esc.severity,
            proposed_action=esc.proposed_action,
            status=esc.status,
            human_feedback=esc.human_feedback,
            created_at=esc.created_at,
            resolved_at=esc.resolved_at,
        )
        for esc, pr_title in rows
    ]


@app.post("/escalations/{escalation_id}/resolve", response_model=ResolveEscalationResponse)
def resolve_escalation(
    escalation_id: int,
    payload: ResolveEscalationRequest,
    db: Session = Depends(get_db),
) -> ResolveEscalationResponse:
    """Atomically resolve a pending HITL escalation and enqueue Celery resume once.

    Using a conditional UPDATE (`WHERE id = :id AND status = 'pending'`) prevents
    double-clicks or concurrent requests from dispatching duplicate resume workers.
    """
    existing = db.query(EscalationRequest).filter(EscalationRequest.id == escalation_id).first()
    if not existing:
        raise HTTPException(status_code=404, detail=f"Escalation {escalation_id} not found.")

    feedback = payload.feedback.strip() or None
    now = datetime.now(timezone.utc)
    stmt = (
        update(EscalationRequest)
        .where(
            EscalationRequest.id == escalation_id,
            EscalationRequest.status == "pending",
        )
        .values(status=payload.decision, human_feedback=feedback, resolved_at=now)
    )
    res = db.execute(stmt)
    if res.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"Escalation {escalation_id} was already resolved.",
        )

    pr_run = db.query(PRRun).filter(PRRun.id == existing.run_id).first()
    if pr_run:
        pr_run.status = "running"

    db.commit()
    db.refresh(existing)

    async_result = resume_pr_triage_task.delay(
        existing.thread_id,
        payload.decision,
        feedback or "",
    )
    return ResolveEscalationResponse(
        id=existing.id,
        thread_id=existing.thread_id,
        status=existing.status,
        task_id=async_result.id,
        human_feedback=existing.human_feedback,
    )


@app.post("/runs/{thread_id}/findings/dismiss", response_model=DismissedFindingResponse, status_code=201)
def dismiss_finding(
    thread_id: str,
    payload: DismissFindingRequest,
    db: Session = Depends(get_db),
) -> DismissedFindingResponse:
    """Mark a finding as a false positive and store a correction lesson in ChromaDB."""
    pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
    if not pr_run:
        raise HTTPException(status_code=404, detail=f"Run '{thread_id}' not found.")

    existing = (
        db.query(DismissedFinding)
        .filter(
            DismissedFinding.thread_id == thread_id,
            DismissedFinding.fingerprint == payload.fingerprint,
        )
        .first()
    )
    if existing:
        return DismissedFindingResponse.model_validate(existing, from_attributes=True)

    record = DismissedFinding(
        thread_id=thread_id,
        repo_full_name=pr_run.repo_full_name,
        finding_kind=payload.finding_kind,
        fingerprint=payload.fingerprint,
        rule_id=payload.rule_id,
        message=payload.message.strip(),
        snippet=payload.snippet,
        reason=payload.reason.strip(),
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    # Store corrective feedback in ChromaDB so future Security & Quality reviews learn from it
    try:
        lesson = (
            f"FALSE POSITIVE / IGNORE ({payload.finding_kind}"
            f"{f' · {payload.rule_id}' if payload.rule_id else ''}): "
            f"{payload.message.strip()}. "
            f"{f'Snippet: {payload.snippet.strip()}. ' if payload.snippet else ''}"
            f"Maintainer note: {payload.reason.strip()}"
        )
        store_episodic_memory(
            thread_id=thread_id,
            summary=lesson,
            metadata={
                "thread_id": thread_id,
                "repo": pr_run.repo_full_name or "local",
                "human_decision": "false_positive",
                "finding_kind": payload.finding_kind,
            },
            doc_id=f"fp-{record.id}",
        )
    except Exception as exc:
        logger.warning("Failed to store false-positive lesson in ChromaDB: %s", exc)

    return DismissedFindingResponse(
        id=record.id,
        thread_id=record.thread_id,
        repo_full_name=record.repo_full_name,
        finding_kind=record.finding_kind,
        fingerprint=record.fingerprint,
        rule_id=record.rule_id,
        message=record.message,
        snippet=record.snippet,
        reason=record.reason,
        created_at=record.created_at,
    )


@app.delete("/runs/{thread_id}/findings/dismiss/{dismiss_id}", status_code=204)
def undo_dismiss_finding(
    thread_id: str,
    dismiss_id: int,
    db: Session = Depends(get_db),
) -> None:
    """Restore a dismissed finding and remove its false-positive lesson from ChromaDB."""
    record = (
        db.query(DismissedFinding)
        .filter(DismissedFinding.id == dismiss_id, DismissedFinding.thread_id == thread_id)
        .first()
    )
    if not record:
        raise HTTPException(status_code=404, detail="Dismissed finding not found.")
    db.delete(record)
    db.commit()
    try:
        delete_episodic_memory(f"fp-{dismiss_id}")
    except Exception as exc:
        logger.warning("Failed to delete false-positive lesson fp-%s: %s", dismiss_id, exc)


@app.get("/runs/{thread_id}/chat", response_model=list[ChatMessageResponse])
def list_pr_chat_messages(thread_id: str, db: Session = Depends(get_db)) -> list[ChatMessageResponse]:
    """List interactive Q&A messages for a specific PR review run."""
    rows = (
        db.query(PRChatMessage)
        .filter(PRChatMessage.thread_id == thread_id)
        .order_by(PRChatMessage.created_at.asc())
        .all()
    )
    return [
        ChatMessageResponse(
            id=r.id,
            thread_id=r.thread_id,
            role=r.role,  # type: ignore[arg-type]
            content=r.content,
            created_at=r.created_at,
        )
        for r in rows
    ]


@app.post("/runs/{thread_id}/chat", response_model=ChatMessageResponse, status_code=201)
def send_pr_chat_message(
    thread_id: str,
    payload: ChatMessageRequest,
    db: Session = Depends(get_db),
) -> ChatMessageResponse:
    """Ask a follow-up question about a PR review, grounded in its diff, findings, and memory."""
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
    if not pr_run:
        raise HTTPException(status_code=404, detail=f"Run '{thread_id}' not found.")

    user_text = payload.message.strip()
    user_msg = PRChatMessage(thread_id=thread_id, role="user", content=user_text)
    db.add(user_msg)
    db.commit()

    # Optionally persist explicit team preference into ChromaDB Learnings
    if payload.save_as_learning:
        try:
            store_episodic_memory(
                thread_id=thread_id,
                summary=f"TEAM PREFERENCE / LEARNING (from PR chat on '{pr_run.pr_title}'): {user_text}",
                metadata={
                    "thread_id": thread_id,
                    "repo": pr_run.repo_full_name or "local",
                    "human_decision": "learning",
                },
                doc_id=f"learn-{user_msg.id}",
            )
        except Exception as exc:
            logger.warning("Failed to save PR chat learning: %s", exc)

    security_findings: list[dict[str, Any]] = []
    style_findings: list[dict[str, Any]] = []
    try:
        values = get_graph().get_state({"configurable": {"thread_id": thread_id}}).values or {}
        security_findings = values.get("security_findings") or []
        style_findings = values.get("style_findings") or []
    except Exception:
        pass

    guidelines: list[dict[str, Any]] = []
    try:
        guidelines = query_guidelines(f"{pr_run.pr_title}\n{user_text}", k=3)
    except Exception:
        pass

    history = (
        db.query(PRChatMessage)
        .filter(PRChatMessage.thread_id == thread_id)
        .order_by(PRChatMessage.created_at.asc())
        .all()
    )[-10:]

    lc_messages = [
        SystemMessage(
            content=(
                "You are an expert code reviewer answering follow-up questions about this Pull Request. "
                "Be concrete, accurate, and concise. Include exact code fixes when asked. "
                f"PR Title: {pr_run.pr_title}\n"
                f"Security Findings: {json.dumps(security_findings[:10], default=str)}\n"
                f"Quality Notes: {json.dumps(style_findings[:10], default=str)}\n"
                f"Repo Guidelines: {json.dumps(guidelines, default=str)}\n\n"
                f"PR Diff:\n{pr_run.diff_text[:5500]}"
            )
        )
    ]
    for msg in history:
        if msg.role == "user":
            lc_messages.append(HumanMessage(content=msg.content))
        else:
            lc_messages.append(AIMessage(content=msg.content))

    reply = get_worker_llm().invoke(lc_messages)
    reply_text = str(getattr(reply, "content", reply)).strip()

    assistant_msg = PRChatMessage(thread_id=thread_id, role="assistant", content=reply_text)
    db.add(assistant_msg)
    db.commit()
    db.refresh(assistant_msg)

    return ChatMessageResponse(
        id=assistant_msg.id,
        thread_id=assistant_msg.thread_id,
        role="assistant",
        content=assistant_msg.content,
        created_at=assistant_msg.created_at,
    )


@app.get("/memory/guidelines")
def get_guidelines() -> list[dict[str, Any]]:
    return list_guidelines()


@app.post("/memory/guidelines", status_code=201)
def create_guideline(payload: AddGuidelineRequest) -> dict[str, Any]:
    doc_id = payload.id.strip() if payload.id else f"rule-{uuid.uuid4().hex[:8]}"
    return add_guideline(doc_id=doc_id, text=payload.text.strip(), category=payload.category)


@app.delete("/memory/guidelines/{doc_id}", status_code=204)
def remove_guideline(doc_id: str) -> None:
    delete_guideline(doc_id)


@app.get("/memory/episodic")
def get_episodic_memory(limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
    return list_episodic_memories(limit=limit)


@app.get("/memory/search")
def search_memory(q: str = Query(..., min_length=2), k: int = Query(default=4, ge=1, le=10)) -> dict[str, Any]:
    return {
        "query": q,
        "guidelines": query_guidelines(q, k=k),
        "episodic": query_episodic_memory(q, k=k),
    }
