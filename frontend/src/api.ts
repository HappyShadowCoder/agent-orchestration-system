import type {
  AIReviewOverview,
  AppSettingsResponse,
  ChatMessage,
  DismissedFinding,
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
const API_KEY_STORAGE = "aos_api_key";

export function getStoredApiKey(): string {
  try {
    return window.sessionStorage.getItem(API_KEY_STORAGE) ?? "";
  } catch {
    return "";
  }
}

export function setStoredApiKey(key: string): void {
  try {
    if (key.trim()) {
      window.sessionStorage.setItem(API_KEY_STORAGE, key.trim());
    } else {
      window.sessionStorage.removeItem(API_KEY_STORAGE);
    }
  } catch {
    // Ignore storage errors in restricted contexts
  }
}

function authHeaders(extra?: HeadersInit): HeadersInit {
  const token = getStoredApiKey();
  return {
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(extra ?? {}),
  };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: authHeaders({ "Content-Type": "application/json", ...(init?.headers ?? {}) }),
  });
  if (res.status === 401) {
    window.dispatchEvent(new CustomEvent("aos:unauthorized"));
  }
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
  deleteRun: (threadId: string) =>
    request<void>(`/runs/${encodeURIComponent(threadId)}`, { method: "DELETE" }),
  createRun: (prTitle: string, diffText: string, repoConfigYaml?: string) =>
    request<{ id: number; thread_id: string; task_id: string; status: string }>("/runs", {
      method: "POST",
      body: JSON.stringify({
        pr_title: prTitle,
        diff_text: diffText,
        repo_config_yaml: repoConfigYaml?.trim() || undefined,
      }),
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
  generateOverview: (threadId: string) =>
    request<{ thread_id: string; review_overview: AIReviewOverview }>(
      `/runs/${threadId}/generate-overview`,
      { method: "POST" }
    ),
  dismissFinding: (
    threadId: string,
    payload: {
      finding_kind: "security" | "style";
      fingerprint: string;
      rule_id?: string | null;
      message: string;
      snippet?: string | null;
      reason?: string;
    }
  ) =>
    request<DismissedFinding>(`/runs/${threadId}/findings/dismiss`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  undoDismissFinding: (threadId: string, dismissId: number) =>
    request<void>(`/runs/${threadId}/findings/dismiss/${dismissId}`, {
      method: "DELETE",
    }),
  listChatMessages: (threadId: string) =>
    request<ChatMessage[]>(`/runs/${encodeURIComponent(threadId)}/chat`),
  sendChatMessage: (threadId: string, message: string, saveAsLearning: boolean) =>
    request<ChatMessage>(`/runs/${encodeURIComponent(threadId)}/chat`, {
      method: "POST",
      body: JSON.stringify({ message, save_as_learning: saveAsLearning }),
    }),
  postGitHubComment: (threadId: string) =>
    request<{
      comment_url: string;
      thread_id: string;
      inline_comments_posted?: number;
      mode?: string;
      event?: string;
    }>(`/runs/${threadId}/post-github-comment`, { method: "POST" }),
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
  // Use fetch + ReadableStream instead of EventSource so Authorization headers
  // work when AOS_API_KEY is enabled (never exposing API keys in URL query strings).
  // Reconnects automatically if a non-terminal stream closes cleanly.
  const controller = new AbortController();
  const terminalTypes = new Set(["completed", "failed", "interrupted"]);
  let reconnectTimer: number | null = null;
  let sawTerminal = false;

  const connect = async () => {
    if (controller.signal.aborted || sawTerminal) return;
    try {
      const res = await fetch(`${API_BASE}/runs/${encodeURIComponent(threadId)}/stream`, {
        headers: authHeaders({ Accept: "text/event-stream" }),
        signal: controller.signal,
      });
      if (res.status === 401) {
        window.dispatchEvent(new CustomEvent("aos:unauthorized"));
        onError?.();
        return;
      }
      if (!res.ok || !res.body) {
        onError?.();
        return;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (!controller.signal.aborted) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() ?? "";
        for (const frame of frames) {
          for (const line of frame.split("\n")) {
            if (line.startsWith("data:")) {
              const raw = line.slice(5).trim();
              if (!raw) continue;
              try {
                const parsed = JSON.parse(raw) as RunEvent;
                if (parsed.type && terminalTypes.has(parsed.type)) {
                  sawTerminal = true;
                }
                onEvent(parsed);
              } catch {
                // Ignore malformed SSE frames
              }
            }
          }
        }
      }

      if (!controller.signal.aborted && !sawTerminal) {
        reconnectTimer = window.setTimeout(connect, 2000);
      }
    } catch {
      if (!controller.signal.aborted) {
        onError?.();
      }
    }
  };

  void connect();

  return () => {
    controller.abort();
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer);
    }
  };
}
