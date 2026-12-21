import {
  ArrowSquareOut,
  CheckCircle,
  Code,
  GitBranch,
  Play,
  ShieldWarning,
  TerminalWindow,
  WarningCircle,
} from "@phosphor-icons/react";
import { useEffect, useMemo, useState } from "react";
import { api, subscribeRunEvents } from "../api";
import type { RunDetail, RunEvent, RunSummary, SamplePR } from "../types";
import { StatusBadge } from "./StatusBadge";

interface TriageConsoleProps {
  runs: RunSummary[];
  samples: SamplePR[];
  selectedThreadId: string | null;
  onSelectThread: (threadId: string) => void;
  onRunCreated: (threadId: string) => void;
  onStateChanged: () => void;
}

const PIPELINE_STEPS = [
  { key: "supervisor", label: "Supervisor" },
  { key: "security", label: "Security" },
  { key: "performance_style", label: "Style & Perf" },
  { key: "test_runner", label: "Pytest" },
  { key: "hitl_escalation", label: "HITL Gate" },
];

type DetailTab = "timeline" | "findings" | "summary" | "audit" | "diff";
type InputMode = "diff" | "github";

export function TriageConsole({
  runs,
  samples,
  selectedThreadId,
  onSelectThread,
  onRunCreated,
  onStateChanged,
}: TriageConsoleProps) {
  const [inputMode, setInputMode] = useState<InputMode>("diff");
  const [prTitle, setPrTitle] = useState("");
  const [diffText, setDiffText] = useState("");
  const [githubUrl, setGithubUrl] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [liveEvents, setLiveEvents] = useState<RunEvent[]>([]);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [activeTab, setActiveTab] = useState<DetailTab>("timeline");

  const [feedback, setFeedback] = useState("");
  const [resolving, setResolving] = useState(false);
  const [postingComment, setPostingComment] = useState(false);
  const [commentNotice, setCommentNotice] = useState<string | null>(null);
  const [sseConnected, setSseConnected] = useState(false);

  // Load detail + subscribe to SSE when selectedThreadId changes
  useEffect(() => {
    setCommentNotice(null);
    if (!selectedThreadId) {
      setDetail(null);
      setLiveEvents([]);
      return;
    }

    let cancelled = false;
    setLoadingDetail(true);
    setLiveEvents([]);

    api
      .getRun(selectedThreadId)
      .then((data) => {
        if (!cancelled) {
          setDetail(data);
          setLiveEvents(data.events ?? []);
        }
      })
      .catch(() => {
        if (!cancelled) setDetail(null);
      })
      .finally(() => {
        if (!cancelled) setLoadingDetail(false);
      });

    setSseConnected(true);
    const unsubscribe = subscribeRunEvents(
      selectedThreadId,
      (evt) => {
        if (cancelled) return;
        setLiveEvents((prev) => {
          const exists = prev.some(
            (e) =>
              e.timestamp === evt.timestamp && e.type === evt.type && e.node === evt.node
          );
          return exists ? prev : [...prev, evt];
        });
        if (
          evt.type === "interrupted" ||
          evt.type === "completed" ||
          evt.type === "failed" ||
          evt.type === "resumed"
        ) {
          api.getRun(selectedThreadId).then((d) => {
            if (!cancelled) setDetail(d);
          });
          onStateChanged();
        }
      },
      () => {
        if (!cancelled) setSseConnected(false);
      }
    );

    return () => {
      cancelled = true;
      setSseConnected(false);
      unsubscribe();
    };
  }, [selectedThreadId, onStateChanged]);

  // Lightweight polling safety net while run is active
  useEffect(() => {
    if (!selectedThreadId || !detail) return;
    if (detail.status !== "queued" && detail.status !== "running") return;

    const timer = window.setInterval(() => {
      api.getRun(selectedThreadId).then((data) => {
        setDetail(data);
        if (data.events?.length) {
          setLiveEvents(data.events);
        }
        if (data.status !== "queued" && data.status !== "running") {
          onStateChanged();
        }
      });
    }, 2000);

    return () => window.clearInterval(timer);
  }, [selectedThreadId, detail?.status, onStateChanged]);

  const completedNodes = useMemo(() => {
    const set = new Set<string>();
    for (const evt of liveEvents) {
      if (evt.node) set.add(evt.node);
    }
    if (detail?.security_findings?.length) set.add("security");
    if (detail?.style_findings?.length) set.add("performance_style");
    if (detail?.test_results) set.add("test_runner");
    if (detail?.escalations?.length) set.add("hitl_escalation");
    return set;
  }, [liveEvents, detail]);

  const pendingEscalation =
    detail?.status === "awaiting_human"
      ? detail.escalations.find((e) => e.status === "pending")
      : undefined;

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setSubmitError(null);
    try {
      if (inputMode === "github") {
        if (!githubUrl.trim()) return;
        const created = await api.createRunFromGitHub(githubUrl.trim());
        setGithubUrl("");
        onRunCreated(created.thread_id);
        setActiveTab("timeline");
      } else {
        if (!prTitle.trim() || !diffText.trim()) return;
        const created = await api.createRun(prTitle.trim(), diffText);
        onRunCreated(created.thread_id);
        setActiveTab("timeline");
      }
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : "Failed to submit PR triage run.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleResolve(decision: "approved" | "rejected") {
    if (!pendingEscalation || !selectedThreadId) return;
    setResolving(true);
    try {
      await api.resolveEscalation(pendingEscalation.id, decision, feedback);
      setFeedback("");
      const updated = await api.getRun(selectedThreadId);
      setDetail(updated);
      onStateChanged();
    } finally {
      setResolving(false);
    }
  }

  async function handlePostGitHubComment() {
    if (!selectedThreadId) return;
    setPostingComment(true);
    setCommentNotice(null);
    try {
      const res = await api.postGitHubComment(selectedThreadId);
      setCommentNotice(`Posted review comment: ${res.comment_url}`);
      const updated = await api.getRun(selectedThreadId);
      setDetail(updated);
    } catch (err) {
      setCommentNotice(err instanceof Error ? err.message : "Failed to post GitHub comment.");
    } finally {
      setPostingComment(false);
    }
  }

  function loadSample(sample: SamplePR) {
    setInputMode("diff");
    setPrTitle(sample.title);
    setDiffText(sample.diff_text);
    setSubmitError(null);
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
      {/* Left Column: Submit Form + Recent Runs */}
      <div className="lg:col-span-5 flex flex-col gap-6">
        <section className="card-flat p-6 animate-enter">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm font-semibold tracking-tight text-[#F5F5F4]">
              Submit PR for Triage
            </h2>
            <div className="flex items-center rounded-md border border-[#26262C] bg-[#0C0C0E] p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => {
                  setInputMode("diff");
                  setSubmitError(null);
                }}
                className={`px-2.5 py-1 rounded font-medium transition-colors ${
                  inputMode === "diff"
                    ? "bg-[#F97316] text-[#0C0C0E]"
                    : "text-[#8B8B95] hover:text-[#F5F5F4]"
                }`}
              >
                Paste Diff
              </button>
              <button
                type="button"
                onClick={() => {
                  setInputMode("github");
                  setSubmitError(null);
                }}
                className={`inline-flex items-center gap-1 px-2.5 py-1 rounded font-medium transition-colors ${
                  inputMode === "github"
                    ? "bg-[#F97316] text-[#0C0C0E]"
                    : "text-[#8B8B95] hover:text-[#F5F5F4]"
                }`}
              >
                <GitBranch weight="bold" className="w-3 h-3" />
                GitHub PR
              </button>
            </div>
          </div>

          <form onSubmit={handleSubmit} className="space-y-4">
            {inputMode === "diff" ? (
              <>
                {samples.length > 0 && (
                  <div>
                    <p className="text-[11px] uppercase tracking-[0.06em] text-[#8B8B95] mb-2">
                      Load sample diff
                    </p>
                    <div className="flex flex-wrap gap-2">
                      {samples.map((s) => (
                        <button
                          key={s.key}
                          type="button"
                          onClick={() => loadSample(s)}
                          className="btn-ghost px-2.5 py-1 text-xs"
                          title={s.expected_outcome}
                        >
                          {s.key === "critical-sqli-secret"
                            ? "Critical SQLi + Key"
                            : s.key === "perf-n-plus-one"
                              ? "N+1 & Sync I/O"
                              : "Clean Refactor"}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                <div>
                  <label className="block text-xs font-medium text-[#D4D4D8] mb-1.5">
                    PR Title
                  </label>
                  <input
                    type="text"
                    value={prTitle}
                    onChange={(e) => setPrTitle(e.target.value)}
                    placeholder="feat(billing): add invoice lookup endpoint"
                    className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 text-sm text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316]"
                    required
                  />
                </div>

                <div>
                  <label className="block text-xs font-medium text-[#D4D4D8] mb-1.5">
                    Unified Diff or Code Snippet
                  </label>
                  <textarea
                    value={diffText}
                    onChange={(e) => setDiffText(e.target.value)}
                    rows={7}
                    placeholder="+ def fetch_user(uid):&#10;+     return db.execute(f&quot;SELECT * FROM users WHERE id={uid}&quot;)"
                    className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 font-mono text-xs text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316] resize-y"
                    required
                  />
                </div>
              </>
            ) : (
              <div className="space-y-3 py-2">
                <div>
                  <label className="block text-xs font-medium text-[#D4D4D8] mb-1.5">
                    GitHub Pull Request URL
                  </label>
                  <input
                    type="url"
                    value={githubUrl}
                    onChange={(e) => setGithubUrl(e.target.value)}
                    placeholder="https://github.com/owner/repo/pull/123"
                    className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2.5 font-mono text-xs text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316]"
                    required
                  />
                </div>
                <p className="text-xs text-[#8B8B95] leading-relaxed">
                  Fetches the live PR title and unified diff directly from GitHub. Works on any
                  public PR without a token. Add{" "}
                  <code className="text-[#FDBA74]">GITHUB_TOKEN</code> in{" "}
                  <code className="text-[#FDBA74]">.env</code> for private repos or posting review
                  comments back to the PR.
                </p>
              </div>
            )}

            {submitError && (
              <p className="rounded-md border border-[#EF4444]/30 bg-[#EF4444]/10 px-3 py-2 text-xs text-[#FCA5A5]">
                {submitError}
              </p>
            )}

            <button
              type="submit"
              disabled={
                submitting ||
                (inputMode === "diff" ? !prTitle.trim() || !diffText.trim() : !githubUrl.trim())
              }
              className="btn-primary w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 text-sm"
            >
              <Play weight="bold" className="w-3.5 h-3.5" />
              {submitting
                ? inputMode === "github"
                  ? "Fetching PR diff..."
                  : "Enqueuing Celery task..."
                : inputMode === "github"
                  ? "Fetch & Triage GitHub PR"
                  : "Run Multi-Agent Triage"}
            </button>
          </form>
        </section>

        <section className="card-flat p-6 animate-enter" style={{ animationDelay: "60ms" }}>
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-semibold tracking-tight text-[#F5F5F4]">
              Recent Runs
            </h2>
            <span className="font-mono text-[11px] text-[#8B8B95]">{runs.length} total</span>
          </div>

          {runs.length === 0 ? (
            <p className="py-8 text-center text-xs text-[#8B8B95]">
              No PR triage runs yet. Load a sample diff or import a GitHub PR above.
            </p>
          ) : (
            <div className="divide-y divide-[#26262C] max-h-[380px] overflow-y-auto -mx-2 px-2">
              {runs.map((run) => {
                const active = run.thread_id === selectedThreadId;
                return (
                  <button
                    key={run.thread_id}
                    type="button"
                    onClick={() => onSelectThread(run.thread_id)}
                    className={`w-full text-left py-3 px-2.5 rounded-md transition-colors ${
                      active
                        ? "bg-[#F97316]/10 border-l-2 border-[#F97316]"
                        : "hover:bg-[#1A1A1F] border-l-2 border-transparent"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <p className="text-xs font-medium text-[#F5F5F4] truncate">
                        {run.pr_title}
                      </p>
                      <StatusBadge value={run.status} />
                    </div>
                    <div className="mt-1.5 flex items-center justify-between text-[11px] text-[#8B8B95] font-mono">
                      <span>
                        {run.repo_full_name && run.pr_number
                          ? `${run.repo_full_name}#${run.pr_number}`
                          : run.thread_id}
                      </span>
                      <span className={run.pending_escalations > 0 ? "text-[#FCD34D]" : ""}>
                        {run.pending_escalations > 0
                          ? `${run.pending_escalations} HITL pending`
                          : new Date(run.created_at).toLocaleTimeString([], {
                              hour: "2-digit",
                              minute: "2-digit",
                            })}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </section>
      </div>

      {/* Right Column: Live Run Detail */}
      <div className="lg:col-span-7">
        <section
          className="card-flat p-6 min-h-[620px] flex flex-col animate-enter"
          style={{ animationDelay: "100ms" }}
        >
          {!selectedThreadId ? (
            <div className="flex-1 flex flex-col items-center justify-center text-center px-6">
              <TerminalWindow weight="regular" className="w-9 h-9 text-[#F97316]/80 mb-3" />
              <h3 className="text-sm font-medium text-[#F5F5F4]">No run selected</h3>
              <p className="mt-1 text-xs text-[#8B8B95] max-w-sm">
                Submit a diff or import a GitHub PR URL to inspect live Supervisor delegation,
                specialist findings, Postgres checkpoints, and HITL interrupts.
              </p>
            </div>
          ) : loadingDetail && !detail ? (
            <div className="flex-1 flex items-center justify-center text-xs text-[#8B8B95]">
              Loading workflow state...
            </div>
          ) : detail ? (
            <>
              {/* Header */}
              <div className="flex flex-wrap items-start justify-between gap-3 pb-4 border-b border-[#26262C]">
                <div className="min-w-0">
                  <div className="flex items-center gap-2.5 flex-wrap">
                    <h2 className="text-base font-semibold tracking-tight text-[#F5F5F4] truncate">
                      {detail.pr_title}
                    </h2>
                    <StatusBadge value={detail.status} />
                  </div>
                  <div className="mt-1.5 flex items-center gap-3 flex-wrap text-[11px] font-mono text-[#8B8B95]">
                    <span>{detail.thread_id}</span>
                    {detail.github_url && (
                      <a
                        href={detail.github_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 text-[#FB923C] hover:text-[#FDBA74] underline underline-offset-2"
                      >
                        {detail.repo_full_name}#{detail.pr_number}
                        <ArrowSquareOut className="w-3 h-3" />
                      </a>
                    )}
                    {sseConnected && (detail.status === "queued" || detail.status === "running") && (
                      <span className="inline-flex items-center gap-1 text-[#FB923C]">
                        <span className="w-1.5 h-1.5 rounded-full bg-[#F97316] animate-pulse" />
                        SSE live
                      </span>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-3 text-xs text-[#8B8B95]">
                  <span>
                    Sec:{" "}
                    <strong className="text-[#F5F5F4]">{detail.security_findings.length}</strong>
                  </span>
                  <span>
                    Style:{" "}
                    <strong className="text-[#F5F5F4]">{detail.style_findings.length}</strong>
                  </span>
                  <span>
                    Tests:{" "}
                    <strong className="text-[#FB923C]">
                      {detail.test_results?.status ?? "pending"}
                    </strong>
                  </span>
                </div>
              </div>

              {/* GitHub Action Strip (for GitHub-linked runs) */}
              {detail.repo_full_name && detail.pr_number && (
                <div className="py-3 border-b border-[#26262C] flex items-center justify-between gap-3 flex-wrap">
                  <span className="text-xs text-[#8B8B95]">
                    {detail.github_comment_url ? (
                      <a
                        href={detail.github_comment_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 text-[#FB923C] hover:underline"
                      >
                        Review comment posted on GitHub
                        <ArrowSquareOut className="w-3 h-3" />
                      </a>
                    ) : (
                      "Publish this triage summary directly onto the GitHub PR."
                    )}
                  </span>
                  <button
                    type="button"
                    disabled={postingComment}
                    onClick={handlePostGitHubComment}
                    className="btn-ghost px-3 py-1.5 text-xs font-medium inline-flex items-center gap-1.5"
                  >
                    <GitBranch weight="bold" className="w-3.5 h-3.5 text-[#F97316]" />
                    {postingComment ? "Posting..." : "Post Review to GitHub"}
                  </button>
                </div>
              )}

              {commentNotice && (
                <p className="mt-3 rounded-md border border-[#F97316]/30 bg-[#F97316]/10 px-3 py-2 text-xs text-[#FDBA74] break-all">
                  {commentNotice}
                </p>
              )}

              {/* Pipeline Node Strip (Orange theme, no green) */}
              <div className="py-4 border-b border-[#26262C] flex items-center gap-2 overflow-x-auto">
                {PIPELINE_STEPS.map((step, idx) => {
                  const done = completedNodes.has(step.key);
                  const isPausedHere =
                    step.key === "hitl_escalation" && detail.status === "awaiting_human";
                  return (
                    <div key={step.key} className="flex items-center gap-2 shrink-0">
                      <div
                        className={`px-2.5 py-1 rounded-md border text-[11px] font-mono flex items-center gap-1.5 ${
                          isPausedHere
                            ? "bg-[#F59E0B]/15 border-[#F59E0B]/40 text-[#FCD34D]"
                            : done
                              ? "bg-[#F97316]/12 border-[#F97316]/40 text-[#FB923C]"
                              : "bg-[#1A1A1F] border-[#26262C] text-[#71717A]"
                        }`}
                      >
                        {isPausedHere ? (
                          <WarningCircle weight="bold" className="w-3.5 h-3.5" />
                        ) : done ? (
                          <CheckCircle weight="bold" className="w-3.5 h-3.5" />
                        ) : null}
                        {step.label}
                      </div>
                      {idx < PIPELINE_STEPS.length - 1 && (
                        <span className="text-[#3F3F46] text-xs">/</span>
                      )}
                    </div>
                  );
                })}
              </div>

              {/* Inline HITL Escalation Banner */}
              {pendingEscalation && (
                <div className="my-4 rounded-lg border border-[#F59E0B]/40 bg-[#F59E0B]/10 p-4">
                  <div className="flex items-start gap-2.5">
                    <ShieldWarning weight="bold" className="w-5 h-5 text-[#FCD34D] shrink-0 mt-0.5" />
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center justify-between gap-2 flex-wrap">
                        <p className="text-xs font-semibold uppercase tracking-[0.06em] text-[#FCD34D]">
                          Human-in-the-Loop Interrupt Active
                        </p>
                        <StatusBadge value={pendingEscalation.severity} />
                      </div>
                      <p className="mt-1.5 text-sm text-[#F5F5F4]">{pendingEscalation.reason}</p>
                      <p className="mt-1 text-xs text-[#D4D4D8]">
                        Proposed action:{" "}
                        <span className="font-medium text-[#FDBA74]">
                          {pendingEscalation.proposed_action}
                        </span>
                      </p>

                      <div className="mt-3 flex flex-col sm:flex-row gap-2">
                        <input
                          type="text"
                          value={feedback}
                          onChange={(e) => setFeedback(e.target.value)}
                          placeholder="Optional reviewer note (saved to Postgres + ChromaDB memory)"
                          className="flex-1 rounded-md border border-[#F59E0B]/30 bg-[#0C0C0E] px-3 py-1.5 text-xs text-[#F5F5F4] placeholder:text-[#71717A] focus:outline-none focus:border-[#F97316]"
                        />
                        <button
                          type="button"
                          disabled={resolving}
                          onClick={() => handleResolve("approved")}
                          className="btn-primary px-3 py-1.5 text-xs"
                        >
                          Approve Block
                        </button>
                        <button
                          type="button"
                          disabled={resolving}
                          onClick={() => handleResolve("rejected")}
                          className="btn-ghost px-3 py-1.5 text-xs font-medium text-[#FCA5A5] hover:border-[#EF4444]"
                        >
                          Reject / Override
                        </button>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {/* Tabs */}
              <div className="mt-4 flex items-center gap-1 border-b border-[#26262C] overflow-x-auto">
                {(
                  [
                    { id: "timeline", label: `Trace (${liveEvents.length})` },
                    {
                      id: "findings",
                      label: `Findings (${detail.security_findings.length + detail.style_findings.length})`,
                    },
                    { id: "summary", label: "Summary" },
                    { id: "audit", label: `Tool Audit (${detail.audit_logs.length})` },
                    { id: "diff", label: "Diff" },
                  ] as const
                ).map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setActiveTab(tab.id)}
                    className={`px-3 py-2 text-xs font-medium border-b-2 transition-colors whitespace-nowrap ${
                      activeTab === tab.id
                        ? "border-[#F97316] text-[#F5F5F4]"
                        : "border-transparent text-[#8B8B95] hover:text-[#F5F5F4]"
                    }`}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>

              {/* Tab Content */}
              <div className="pt-4 flex-1 overflow-y-auto max-h-[480px]">
                {activeTab === "timeline" && (
                  <div className="space-y-3">
                    {liveEvents.length === 0 ? (
                      <p className="text-xs text-[#8B8B95] py-4">
                        Waiting for Celery worker events on Redis Pub/Sub...
                      </p>
                    ) : (
                      liveEvents.map((evt, i) => (
                        <div
                          key={`${evt.timestamp}-${i}`}
                          className="rounded-md border border-[#26262C] bg-[#1A1A1F] p-3"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                              <span className="font-mono text-[11px] font-medium text-[#FDBA74]">
                                {evt.node ?? evt.type}
                              </span>
                              <StatusBadge value={evt.status ?? evt.type} />
                            </div>
                            <span className="font-mono text-[10px] text-[#71717A]">
                              {new Date(evt.timestamp).toLocaleTimeString()}
                            </span>
                          </div>
                          {evt.message && (
                            <p className="mt-1.5 text-xs text-[#D4D4D8] whitespace-pre-wrap">
                              {evt.message}
                            </p>
                          )}
                          {evt.error && (
                            <p className="mt-1.5 text-xs text-[#FCA5A5] font-mono">
                              {evt.error}
                            </p>
                          )}
                        </div>
                      ))
                    )}
                  </div>
                )}

                {activeTab === "findings" && (
                  <div className="space-y-5">
                    <div>
                      <h4 className="text-xs font-semibold uppercase tracking-[0.06em] text-[#8B8B95] mb-2">
                        Security Agent Findings ({detail.security_findings.length})
                      </h4>
                      {detail.security_findings.length === 0 ? (
                        <p className="text-xs text-[#71717A]">No security findings recorded.</p>
                      ) : (
                        <div className="space-y-2">
                          {detail.security_findings.map((f, idx) => (
                            <div
                              key={idx}
                              className="rounded-md border border-[#26262C] bg-[#1A1A1F] p-3"
                            >
                              <div className="flex items-center justify-between gap-2">
                                <span className="font-mono text-[11px] text-[#F5F5F4]">
                                  {f.rule_id ?? "SEC"}
                                  {f.line ? ` · line ${f.line}` : ""}
                                </span>
                                <StatusBadge value={f.severity} />
                              </div>
                              <p className="mt-1 text-xs text-[#F5F5F4]">{f.message}</p>
                              {f.snippet && (
                                <pre className="mt-2 rounded bg-[#0C0C0E] border border-[#26262C] p-2 text-[11px] overflow-x-auto text-[#FDBA74]">
                                  {f.snippet}
                                </pre>
                              )}
                              {f.recommendation && (
                                <p className="mt-1.5 text-xs text-[#8B8B95]">
                                  Fix: {f.recommendation}
                                </p>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>

                    <div>
                      <h4 className="text-xs font-semibold uppercase tracking-[0.06em] text-[#8B8B95] mb-2">
                        Performance & Style Notes ({detail.style_findings.length})
                      </h4>
                      {detail.style_findings.length === 0 ? (
                        <p className="text-xs text-[#71717A]">
                          No style or performance notes recorded.
                        </p>
                      ) : (
                        <div className="space-y-2">
                          {detail.style_findings.map((f, idx) => (
                            <div
                              key={idx}
                              className="rounded-md border border-[#26262C] bg-[#1A1A1F] p-3"
                            >
                              <div className="flex items-center justify-between gap-2">
                                <span className="text-[11px] font-mono uppercase text-[#D4D4D8]">
                                  {f.category}
                                </span>
                                <StatusBadge value={f.severity} />
                              </div>
                              <p className="mt-1 text-xs text-[#F5F5F4]">{f.message}</p>
                              {f.suggestion && (
                                <p className="mt-1 text-xs text-[#8B8B95]">
                                  Suggestion: {f.suggestion}
                                </p>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>

                    <div>
                      <h4 className="text-xs font-semibold uppercase tracking-[0.06em] text-[#8B8B95] mb-2">
                        Test-Runner Result
                      </h4>
                      {!detail.test_results ? (
                        <p className="text-xs text-[#71717A]">Pytest has not run yet.</p>
                      ) : (
                        <div className="rounded-md border border-[#26262C] bg-[#1A1A1F] p-3">
                          <div className="flex items-center gap-2">
                            <StatusBadge value={detail.test_results.status} />
                            <span className="font-mono text-[11px] text-[#8B8B95]">
                              exit_code={String(detail.test_results.exit_code)}
                            </span>
                          </div>
                          <pre className="mt-2 rounded bg-[#0C0C0E] border border-[#26262C] p-2 text-[11px] overflow-x-auto text-[#D4D4D8]">
                            {detail.test_results.summary}
                          </pre>
                        </div>
                      )}
                    </div>
                  </div>
                )}

                {activeTab === "summary" && (
                  <div className="space-y-3">
                    {detail.human_decision && (
                      <div className="rounded-md border border-[#26262C] bg-[#1A1A1F] p-3 flex items-center justify-between">
                        <span className="text-xs text-[#D4D4D8]">
                          Human review decision recorded
                        </span>
                        <StatusBadge value={detail.human_decision} />
                      </div>
                    )}
                    {detail.final_summary ? (
                      <pre className="whitespace-pre-wrap font-sans text-sm text-[#D4D4D8] leading-relaxed bg-[#1A1A1F] border border-[#26262C] rounded-md p-4">
                        {detail.final_summary}
                      </pre>
                    ) : (
                      <p className="text-xs text-[#8B8B95]">
                        Final summary will appear here once the Supervisor routes to FINISH.
                      </p>
                    )}
                  </div>
                )}

                {activeTab === "audit" && (
                  <div className="space-y-2">
                    {detail.audit_logs.length === 0 ? (
                      <p className="text-xs text-[#8B8B95]">No tool calls logged yet.</p>
                    ) : (
                      detail.audit_logs.map((log) => (
                        <div
                          key={log.id}
                          className="rounded-md border border-[#26262C] bg-[#1A1A1F] p-3 text-xs"
                        >
                          <div className="flex items-center justify-between font-mono text-[11px]">
                            <span className="text-[#FB923C] font-medium">
                              {log.agent_name} → {log.tool_name}
                            </span>
                            <span className="text-[#71717A]">
                              {new Date(log.created_at).toLocaleTimeString()}
                            </span>
                          </div>
                          <p className="mt-1 text-[#8B8B95]">In: {log.input_summary}</p>
                          <p className="mt-0.5 text-[#D4D4D8]">Out: {log.output_summary}</p>
                        </div>
                      ))
                    )}
                  </div>
                )}

                {activeTab === "diff" && (
                  <div className="rounded-md border border-[#26262C] bg-[#0C0C0E] p-3">
                    <div className="flex items-center gap-1.5 text-[11px] font-mono text-[#8B8B95] mb-2">
                      <Code weight="bold" className="w-3.5 h-3.5 text-[#F97316]" />
                      Submitted Diff
                    </div>
                    <pre className="text-xs overflow-x-auto leading-relaxed">
                      {detail.diff_text.split("\n").map((line, i) => {
                        const cls =
                          line.startsWith("+") && !line.startsWith("+++")
                            ? "text-[#FDBA74] bg-[#F97316]/10"
                            : line.startsWith("-") && !line.startsWith("---")
                              ? "text-[#FCA5A5] bg-[#EF4444]/10"
                              : line.startsWith("@@")
                                ? "text-[#FB923C]"
                                : "text-[#A1A1AA]";
                        return (
                          <div key={i} className={`px-2 -mx-2 ${cls}`}>
                            {line || " "}
                          </div>
                        );
                      })}
                    </pre>
                  </div>
                )}
              </div>
            </>
          ) : null}
        </section>
      </div>
    </div>
  );
}
