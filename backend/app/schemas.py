from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class CreateRunRequest(BaseModel):
    pr_title: str = Field(..., min_length=3, max_length=255)
    diff_text: str = Field(..., min_length=5)
    repo_config_yaml: str | None = Field(default=None, max_length=20000)


class ChatMessageResponse(BaseModel):
    id: int
    thread_id: str
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime


class ChatMessageRequest(BaseModel):
    message: str = Field(..., min_length=2, max_length=4000)
    save_as_learning: bool = False


class CreateRunFromGitHubRequest(BaseModel):
    pr_url: str = Field(..., min_length=15, max_length=500)


class CreateRunResponse(BaseModel):
    id: int
    thread_id: str
    task_id: str
    pr_title: str
    status: str
    repo_full_name: str | None = None
    pr_number: int | None = None
    github_url: str | None = None


class RunSummaryResponse(BaseModel):
    id: int
    thread_id: str
    pr_title: str
    status: str
    final_summary: str | None
    repo_full_name: str | None = None
    pr_number: int | None = None
    github_url: str | None = None
    github_comment_url: str | None = None
    created_at: datetime
    updated_at: datetime
    pending_escalations: int = 0


class AuditLogResponse(BaseModel):
    id: int
    agent_name: str
    tool_name: str
    input_summary: str
    output_summary: str
    created_at: datetime


class EscalationResponse(BaseModel):
    id: int
    thread_id: str
    run_id: int
    pr_title: str | None = None
    reason: str
    severity: str
    proposed_action: str
    status: str
    human_feedback: str | None
    created_at: datetime
    resolved_at: datetime | None


class DismissedFindingResponse(BaseModel):
    id: int
    thread_id: str
    repo_full_name: str | None = None
    finding_kind: str
    fingerprint: str
    rule_id: str | None = None
    message: str
    snippet: str | None = None
    reason: str | None = None
    created_at: datetime


class DismissFindingRequest(BaseModel):
    finding_kind: Literal["security", "style"]
    fingerprint: str = Field(..., min_length=3, max_length=255)
    rule_id: str | None = Field(default=None, max_length=64)
    message: str = Field(..., min_length=3, max_length=2000)
    snippet: str | None = Field(default=None, max_length=1000)
    reason: str = Field(default="Marked as false positive / accepted pattern.", max_length=1000)


class RunDetailResponse(BaseModel):
    id: int
    thread_id: str
    pr_title: str
    diff_text: str
    status: str
    final_summary: str | None
    review_overview: dict[str, Any] | None = None
    repo_config: dict[str, Any] | None = None
    repo_full_name: str | None = None
    pr_number: int | None = None
    github_url: str | None = None
    github_comment_url: str | None = None
    created_at: datetime
    updated_at: datetime
    security_findings: list[dict[str, Any]] = Field(default_factory=list)
    style_findings: list[dict[str, Any]] = Field(default_factory=list)
    test_results: dict[str, Any] | None = None
    human_decision: str | None = None
    human_feedback: str | None = None
    audit_logs: list[AuditLogResponse] = Field(default_factory=list)
    escalations: list[EscalationResponse] = Field(default_factory=list)
    dismissed_findings: list[DismissedFindingResponse] = Field(default_factory=list)
    events: list[dict[str, Any]] = Field(default_factory=list)


class ResolveEscalationRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    feedback: str = Field(default="", max_length=2000)


class ResolveEscalationResponse(BaseModel):
    id: int
    thread_id: str
    status: str
    task_id: str
    human_feedback: str | None


class AddGuidelineRequest(BaseModel):
    id: str | None = Field(default=None, max_length=64)
    text: str = Field(..., min_length=10, max_length=2000)
    category: Literal["security", "performance", "style", "testing"] = "style"


class SamplePRResponse(BaseModel):
    key: str
    title: str
    description: str
    expected_outcome: str
    diff_text: str


class UpdateSettingsRequest(BaseModel):
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    github_token: str | None = None
    github_webhook_secret: str | None = None
    clear_tokens: list[str] = Field(default_factory=list)

    supervisor_provider: Literal["openai", "anthropic"] | None = None
    supervisor_model: str | None = None
    worker_provider: Literal["openai", "anthropic"] | None = None
    worker_model: str | None = None
    fallback_provider: Literal["openai", "anthropic"] | None = None
    fallback_model: str | None = None
    embedding_model: str | None = None

    max_iterations: int | None = Field(default=None, ge=1, le=30)
    hitl_confidence_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    hitl_require_approval_for_critical: bool | None = None


class TestTokenRequest(BaseModel):
    target: Literal["openai", "anthropic", "github"]
    token: str | None = None
    model: str | None = None
