export interface HealthResponse {
  status: "ok" | "degraded";
  services: {
    postgres: boolean;
    redis: boolean;
    chromadb: boolean;
  };
  models: {
    supervisor: string;
    worker: string;
    embedding: string;
    openai_configured: boolean;
    anthropic_configured: boolean;
    github_configured?: boolean;
  };
  guardrails: {
    max_iterations: number;
    hitl_confidence_threshold: number;
    require_approval_for_critical: boolean;
  };
}

export interface SamplePR {
  key: string;
  title: string;
  description: string;
  expected_outcome: string;
  diff_text: string;
}

export interface RunSummary {
  id: number;
  thread_id: string;
  pr_title: string;
  status: "queued" | "running" | "awaiting_human" | "completed" | "failed" | string;
  final_summary: string | null;
  repo_full_name?: string | null;
  pr_number?: number | null;
  github_url?: string | null;
  github_comment_url?: string | null;
  created_at: string;
  updated_at: string;
  pending_escalations: number;
}

export interface SecurityFinding {
  rule_id?: string;
  severity: "critical" | "high" | "medium" | "low" | string;
  line?: number;
  file_path?: string | null;
  snippet?: string | null;
  message: string;
  recommendation?: string;
  suggested_fix?: string | null;
}

export interface StyleFinding {
  category: string;
  severity: string;
  line?: number;
  file_path?: string | null;
  snippet?: string | null;
  message: string;
  suggestion?: string;
  suggested_fix?: string | null;
}

export interface AIFileSummary {
  path: string;
  summary: string;
}

export interface AIReviewOverview {
  verdict: "looks_good" | "suggestions" | "action_required" | "needs_decision" | string;
  review_effort?: number | null;
  merge_risk?: "minimal" | "low" | "medium" | "high" | "critical" | string | null;
  what_changed: string;
  headline: string;
  key_risks: string[];
  file_summaries?: AIFileSummary[];
  sequence_diagram?: string | null;
  next_step: string;
}

export interface RepoConfigSummary {
  profile: "chill" | "assertive" | string;
  sequence_diagrams: boolean;
  path_filters: string[];
  path_instructions_count: number;
  skipped_files: string[];
}

export interface ChatMessage {
  id: number;
  thread_id: string;
  role: "user" | "assistant";
  content: string;
  created_at: string;
}

export interface TestResults {
  status: string;
  exit_code: number | null;
  summary: string;
}

export interface AuditLog {
  id: number;
  agent_name: string;
  tool_name: string;
  input_summary: string;
  output_summary: string;
  created_at: string;
}

export interface Escalation {
  id: number;
  thread_id: string;
  run_id: number;
  pr_title: string | null;
  reason: string;
  severity: string;
  proposed_action: string;
  status: "pending" | "approved" | "rejected" | string;
  human_feedback: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface RunEvent {
  type: string;
  thread_id: string;
  timestamp: string;
  node?: string;
  status?: string;
  message?: string;
  next_worker?: string;
  iteration_count?: number;
  confidence_score?: number;
  security_findings_count?: number;
  style_findings_count?: number;
  human_decision?: string;
  error?: string;
  escalation?: {
    reason?: string;
    severity?: string;
    proposed_action?: string;
  };
}

export interface DismissedFinding {
  id: number;
  thread_id: string;
  repo_full_name: string | null;
  finding_kind: "security" | "style" | string;
  fingerprint: string;
  rule_id: string | null;
  message: string;
  snippet: string | null;
  reason: string | null;
  created_at: string;
}

export interface RunDetail {
  id: number;
  thread_id: string;
  pr_title: string;
  diff_text: string;
  status: string;
  final_summary: string | null;
  review_overview?: AIReviewOverview | null;
  repo_config?: RepoConfigSummary | null;
  repo_full_name?: string | null;
  pr_number?: number | null;
  github_url?: string | null;
  github_comment_url?: string | null;
  created_at: string;
  updated_at: string;
  security_findings: SecurityFinding[];
  style_findings: StyleFinding[];
  test_results: TestResults | null;
  human_decision: string | null;
  human_feedback: string | null;
  audit_logs: AuditLog[];
  escalations: Escalation[];
  dismissed_findings: DismissedFinding[];
  events: RunEvent[];
}

export interface MemoryItem {
  id?: string;
  text: string;
  metadata: Record<string, unknown>;
  distance?: number;
}

export interface TokenStatus {
  configured: boolean;
  preview: string | null;
}

export interface AppSettingsResponse {
  tokens: {
    openai_api_key: TokenStatus;
    anthropic_api_key: TokenStatus;
    github_token: TokenStatus;
    github_webhook_secret: TokenStatus;
  };
  models: {
    supervisor_provider: "openai" | "anthropic";
    supervisor_model: string;
    worker_provider: "openai" | "anthropic";
    worker_model: string;
    fallback_provider: "openai" | "anthropic";
    fallback_model: string;
    embedding_model: string;
  };
  guardrails: {
    max_iterations: number;
    hitl_confidence_threshold: number;
    hitl_require_approval_for_critical: boolean;
  };
  catalog: {
    openai: string[];
    anthropic: string[];
    embeddings: string[];
  };
  model_meta?: Record<
    string,
    {
      tier: string;
      speed: string;
      cost: string;
      expect: string;
    }
  >;
}

export interface UpdateSettingsPayload {
  openai_api_key?: string;
  anthropic_api_key?: string;
  github_token?: string;
  github_webhook_secret?: string;
  clear_tokens?: string[];
  supervisor_provider?: "openai" | "anthropic";
  supervisor_model?: string;
  worker_provider?: "openai" | "anthropic";
  worker_model?: string;
  fallback_provider?: "openai" | "anthropic";
  fallback_model?: string;
  embedding_model?: string;
  max_iterations?: number;
  hitl_confidence_threshold?: number;
  hitl_require_approval_for_critical?: boolean;
}

export interface TokenTestResult {
  ok: boolean;
  target: "openai" | "anthropic" | "github";
  latency_ms?: number;
  message: string;
}
