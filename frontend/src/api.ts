import type {
  AppSettingsResponse,
  Escalation,
  HealthResponse,
  MemoryItem,
  RunDetail,
  RunEvent,
  RunSummary,
  SamplePR,
  TokenTestResult,
  UpdateSettingsPayload,
} from "./types";

const API_BASE = "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(detail || `HTTP ${res.status}`);
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export const api = {
  getHealth: () => request<HealthResponse>("/health"),
  getSamplePRs: () => request<SamplePR[]>("/sample-prs"),
  listRuns: () => request<RunSummary[]>("/runs"),
  getRun: (threadId: string) => request<RunDetail>(`/runs/${threadId}`),
  createRun: (prTitle: string, diffText: string) =>
    request<{ id: number; thread_id: string; task_id: string; status: string }>("/runs", {
      method: "POST",
      body: JSON.stringify({ pr_title: prTitle, diff_text: diffText }),
    }),
  createRunFromGitHub: (prUrl: string) =>
    request<{
      id: number;
      thread_id: string;
      task_id: string;
      status: string;
      repo_full_name?: string | null;
      pr_number?: number | null;
      github_url?: string | null;
    }>("/runs/from-github", {
      method: "POST",
      body: JSON.stringify({ pr_url: prUrl }),
    }),
  postGitHubComment: (threadId: string) =>
    request<{ comment_url: string; thread_id: string }>(
      `/runs/${threadId}/post-github-comment`,
      { method: "POST" }
    ),
  listEscalations: (status?: string) =>
    request<Escalation[]>(status ? `/escalations?status=${encodeURIComponent(status)}` : "/escalations"),
  resolveEscalation: (id: number, decision: "approved" | "rejected", feedback: string) =>
    request<{ id: number; thread_id: string; status: string; task_id: string }>(
      `/escalations/${id}/resolve`,
      {
        method: "POST",
        body: JSON.stringify({ decision, feedback }),
      }
    ),
  listGuidelines: () => request<MemoryItem[]>("/memory/guidelines"),
  addGuideline: (text: string, category: string) =>
    request<MemoryItem>("/memory/guidelines", {
      method: "POST",
      body: JSON.stringify({ text, category }),
    }),
  deleteGuideline: (id: string) =>
    request<void>(`/memory/guidelines/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  listEpisodic: () => request<MemoryItem[]>("/memory/episodic"),
  searchMemory: (q: string) =>
    request<{ query: string; guidelines: MemoryItem[]; episodic: MemoryItem[] }>(
      `/memory/search?q=${encodeURIComponent(q)}`
    ),
  getSettings: () => request<AppSettingsResponse>("/settings"),
  updateSettings: (payload: UpdateSettingsPayload) =>
    request<AppSettingsResponse>("/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  testToken: (target: "openai" | "anthropic" | "github", token?: string, model?: string) =>
    request<TokenTestResult>("/settings/test", {
      method: "POST",
      body: JSON.stringify({
        target,
        token: token?.trim() || undefined,
        model: model?.trim() || undefined,
      }),
    }),
};

export function subscribeRunEvents(
  threadId: string,
  onEvent: (event: RunEvent) => void,
  onError?: () => void
): () => void {
  const source = new EventSource(`${API_BASE}/runs/${threadId}/stream`);
  source.onmessage = (evt) => {
    try {
      const parsed = JSON.parse(evt.data) as RunEvent;
      onEvent(parsed);
    } catch {
      // Ignore malformed frames
    }
  };
  source.onerror = () => {
    onError?.();
  };
  return () => source.close();
}
