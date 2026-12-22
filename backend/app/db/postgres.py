from collections.abc import Generator
from datetime import datetime, timezone
from functools import lru_cache

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.config import get_settings

settings = get_settings()

# --- 1. SQLAlchemy Engine & Session (for FastAPI + Celery app tables) ---
engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


class Base(DeclarativeBase):
    pass


class PRRun(Base):
    """Tracks each PR / diff triage workflow submitted via FastAPI or the React UI."""

    __tablename__ = "pr_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # thread_id links this DB row to LangGraph's PostgresSaver checkpoint thread
    thread_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    pr_title: Mapped[str] = mapped_column(String(255))
    diff_text: Mapped[str] = mapped_column(Text)
    # Status lifecycle: queued -> running -> awaiting_human (if HITL) -> completed / failed
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    final_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON-encoded AI-generated plain-English Review Overview (verdict, what_changed, headline, key_risks, next_step)
    review_overview_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Optional `.aos.yml` / `.coderabbit.yaml` repository config snapshot applied to this run
    repo_config_yaml: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Optional GitHub PR metadata (populated by /runs/from-github or /webhooks/github)
    repo_full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    github_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    github_comment_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class EscalationRequest(Base):
    """Stores Human-in-the-Loop (HITL) pauses triggered by LangGraph interrupt()."""

    __tablename__ = "escalation_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("pr_runs.id", ondelete="CASCADE"))
    reason: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(32), default="critical")
    proposed_action: Mapped[str] = mapped_column(Text)
    # Status lifecycle: pending -> approved / rejected
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    human_feedback: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ToolAuditLog(Base):
    """Immutable log of every agent step and tool execution for observability."""

    __tablename__ = "tool_audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    agent_name: Mapped[str] = mapped_column(String(64))
    tool_name: Mapped[str] = mapped_column(String(64))
    input_summary: Mapped[str] = mapped_column(Text)
    output_summary: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class AppSetting(Base):
    """Runtime key/value settings shared between FastAPI and Celery workers.

    Overrides `.env` defaults without restarting processes when updated from the
    React Settings container (API tokens, model choices, and HITL guardrails).
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class DismissedFinding(Base):
    """Tracks findings marked as false positives / intentionally accepted by maintainers.

    Paired with a ChromaDB episodic memory entry so future agent reviews stop repeating them.
    """

    __tablename__ = "dismissed_findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    repo_full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    finding_kind: Mapped[str] = mapped_column(String(32))  # "security" or "style"
    fingerprint: Mapped[str] = mapped_column(String(255), index=True)
    rule_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class PRChatMessage(Base):
    """Stores interactive Q&A messages about a specific PR review run."""

    __tablename__ = "pr_chat_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    role: Mapped[str] = mapped_column(String(16))  # "user" or "assistant"
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a SQLAlchemy session and closes it safely."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# --- 2. LangGraph PostgresSaver (for durable graph checkpoints & HITL resume) ---
@lru_cache
def _get_checkpoint_pool() -> ConnectionPool:
    """Create a psycopg ConnectionPool configured for LangGraph's PostgresSaver.

    autocommit=True is required so PostgresSaver.setup() can run DDL migrations
    and save checkpoints without hanging inside an open transaction block.
    row_factory=dict_row is required because PostgresSaver reads columns by name.
    """
    return ConnectionPool(
        conninfo=settings.database_url,
        max_size=10,
        open=True,
        kwargs={"autocommit": True, "row_factory": dict_row},
    )


def get_checkpointer() -> PostgresSaver:
    """Return a LangGraph PostgresSaver backed by the shared connection pool."""
    return PostgresSaver(_get_checkpoint_pool())


def init_db() -> None:
    """Create both our application tables and LangGraph's internal checkpoint tables."""
    Base.metadata.create_all(bind=engine)
    # Lightweight idempotent column migrations for existing local Postgres volumes
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE pr_runs ADD COLUMN IF NOT EXISTS repo_full_name VARCHAR(255)"))
        conn.execute(text("ALTER TABLE pr_runs ADD COLUMN IF NOT EXISTS pr_number INTEGER"))
        conn.execute(text("ALTER TABLE pr_runs ADD COLUMN IF NOT EXISTS github_url VARCHAR(500)"))
        conn.execute(text("ALTER TABLE pr_runs ADD COLUMN IF NOT EXISTS github_comment_url VARCHAR(500)"))
        conn.execute(text("ALTER TABLE pr_runs ADD COLUMN IF NOT EXISTS review_overview_json TEXT"))
        conn.execute(text("ALTER TABLE pr_runs ADD COLUMN IF NOT EXISTS repo_config_yaml TEXT"))
    checkpointer = get_checkpointer()
    checkpointer.setup()
