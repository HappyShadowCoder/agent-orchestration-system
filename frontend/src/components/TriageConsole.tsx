import {
  ArrowCounterClockwise,
  ArrowSquareOut,
  CheckCircle,
  GitBranch,
  Play,
  ShieldWarning,
  Trash,
  WarningCircle,
  X,
} from "@phosphor-icons/react";
import { useEffect, useMemo, useState } from "react";
import { api, subscribeRunEvents } from "../api";
import type { RunDetail, RunEvent, RunSummary, SamplePR } from "../types";
import {
  buildFindingFingerprint,
  DiffViewer,
  type InlineFindingItem,
} from "./DiffViewer";
import { PRChatTab } from "./PRChatTab";
import { ReviewOverview } from "./ReviewOverview";
import { StatusBadge } from "./StatusBadge";

interface TriageConsoleProps {
  runs: RunSummary[];
  samples: SamplePR[];
  selectedThreadId: string | null;
  onSelectThread: (threadId: string) => void;
  onRunCreated: (threadId: string) => void;
  onStateChanged: () => void;
  onDeleteRun: (threadId: string) => void;
}

const PIPELINE_STEPS = [
  { key: "supervisor", label: "Supervisor" },
  { key: "security", label: "Security" },
  { key: "performance_style", label: "Style & Perf" },
  { key: "test_runner", label: "Pytest" },
  { key: "hitl_escalation", label: "HITL Gate" },
];

type DetailTab = "timeline" | "findings" | "summary" | "audit" | "diff" | "chat";
type InputMode = "diff" | "github";

export function TriageConsole({
  runs,
  samples,
  selectedThreadId,
  onSelectThread,
  onRunCreated,
  onStateChanged,
  onDeleteRun,
}: TriageConsoleProps) {
  const [inputMode, setInputMode] = useState<InputMode>("diff");
  const [prTitle, setPrTitle] = useState("");
  const [diffText, setDiffText] = useState("");
  const [repoConfigYaml, setRepoConfigYaml] = useState("");
  const [showYamlConfig, setShowYamlConfig] = useState(false);
  const [githubUrl, setGithubUrl] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [liveEvents, setLiveEvents] = useState<RunEvent[]>([]);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [activeTab, setActiveTab] = useState<DetailTab>("timeline");

  const [feedback, setFeedback] = useState("");
  const [resolving, setResolving] = useState(false);
  const [generatingOverview, setGeneratingOverview] = useState(false);
  const [postingComment, setPostingComment] = useState(false);
  const [commentNotice, setCommentNotice] = useState<string | null>(null);
  const [sseConnected, setSseConnected] = useState(false);
  const [busyDismissFp, setBusyDismissFp] = useState<string | null>(null);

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
        const created = await api.createRun(
          prTitle.trim(),
          diffText,
          repoConfigYaml.trim() || undefined
        );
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

  async function handleGenerateOverview() {
    if (!selectedThreadId) return;
    setGeneratingOverview(true);
    try {
      const res = await api.generateOverview(selectedThreadId);
      setDetail((prev) =>
        prev ? { ...prev, review_overview: res.review_overview } : prev
      );
    } finally {
      setGeneratingOverview(false);
    }
  }

  async function handleDismissFinding(item: InlineFindingItem, reason: string) {
    if (!selectedThreadId) return;
    setBusyDismissFp(item.fingerprint);
    try {
      await api.dismissFinding(selectedThreadId, {
        finding_kind: item.kind,
        fingerprint: item.fingerprint,
        rule_id: item.rule_id,
        message: item.message,
        snippet: item.snippet,
        reason,
      });
      const updated = await api.getRun(selectedThreadId);
      setDetail(updated);
    } finally {
      setBusyDismissFp(null);
    }
  }

  async function handleUndoDismiss(dismissId: number) {
    if (!selectedThreadId) return;
    await api.undoDismissFinding(selectedThreadId, dismissId);
    const updated = await api.getRun(selectedThreadId);
    setDetail(updated);
  }

  async function handlePostGitHubComment() {
    if (!selectedThreadId) return;
    setPostingComment(true);
    setCommentNotice(null);
    try {
      const res = await api.postGitHubComment(selectedThreadId);
      const inlineCount = res.inline_comments_posted ?? 0;
      const modeLabel =
        inlineCount > 0
          ? `with ${inlineCount} inline diff comment${inlineCount > 1 ? "s" : ""}`
          : "as summary comment";
      setCommentNotice(`Posted PR review (${modeLabel}): ${res.comment_url}`);
      const updated = await api.getRun(selectedThreadId);
      setDetail(updated);
    } catch (err) {
      setCommentNotice(err instanceof Error ? err.message : "Failed to post GitHub review.");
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

  // Empty / New Review State: clean flat composer
  if (!selectedThreadId) {
    return (
      <div className="max-w-3xl mx-auto space-y-6 animate-enter">
        <div>
          <h1 className="font-serif text-4xl tracking-tight text-[#F5F5F4]">
            Start a PR Review
          </h1>
          <p className="mt-1.5 text-sm text-[#8B8B95]">
            Paste a unified diff or import a GitHub Pull Request URL to run security, code quality, and test checks.
          </p>
        </div>

        <section className="card-flat p-6">
          <div className="flex items-center justify-between gap-3 mb-5">
            <h2 className="text-sm font-semibold tracking-tight text-[#F5F5F4]">
              Review Input
            </h2>
            <div className="flex items-center rounded-md border border-[#26262C] bg-[#0C0C0E] p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => {
                  setInputMode("diff");
                  setSubmitError(null);
                }}
                className={`px-3 py-1 rounded font-medium transition-colors ${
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
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded font-medium transition-colors ${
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
                      Quick sample diffs
                    </p>
                    <div className="flex flex-wrap gap-2">
                      {samples.map((s) => (
                        <button
                          key={s.key}
                          type="button"
                          onClick={() => loadSample(s)}
                          className="btn-ghost px-3 py-1.5 text-xs"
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
                    className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2.5 text-sm text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316]"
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
                    rows={9}
                    placeholder="+ def fetch_user(uid):&#10;+     return db.execute(f&quot;SELECT * FROM users WHERE id={uid}&quot;)"
                    className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2.5 font-mono text-xs text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316] resize-y"
                    required
                  />
                </div>

                <div className="pt-1">
                  <button
                    type="button"
                    onClick={() => setShowYamlConfig((p) => !p)}
                    className="text-[11px] font-mono text-[#8B8B95] hover:text-[#FDBA74] transition-colors"
                  >
                    {showYamlConfig ? "− Hide optional .aos.yml config" : "+ Attach optional .aos.yml config"}
                  </button>
                  {showYamlConfig && (
                    <textarea
                      value={repoConfigYaml}
                      onChange={(e) => setRepoConfigYaml(e.target.value)}
                      rows={5}
                      placeholder={"profile: assertive\nsequence_diagrams: true\npath_filters:\n  - '!**/*.lock'\n  - '!dist/**'\npath_instructions:\n  - path: 'app/routes/**'\n    instructions: 'Verify user ownership on every lookup.'"}
                      className="mt-2 w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 font-mono text-[11px] text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316] resize-y"
                    />
                  )}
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
                  Fetches the live PR title and unified diff directly from GitHub. Works on public PRs without a token. Add a GitHub token in{" "}
                  <strong className="text-[#FDBA74]">Settings</strong> for private repos or posting inline reviews back to GitHub.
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
                  : "Starting review..."
                : inputMode === "github"
                  ? "Fetch & Review GitHub PR"
                  : "Run PR Review"}
            </button>
          </form>
        </section>

        {/* Mobile-only Recent Runs fallback */}
        {runs.length > 0 && (
          <section className="md:hidden card-flat p-5">
            <h2 className="text-xs font-semibold uppercase tracking-[0.06em] text-[#8B8B95] mb-3">
              Recent Runs ({runs.length})
            </h2>
            <div className="divide-y divide-[#26262C]">
              {runs.slice(0, 6).map((run) => (
                <button
                  key={run.thread_id}
                  type="button"
                  onClick={() => onSelectThread(run.thread_id)}
                  className="w-full text-left py-2.5 flex items-center justify-between gap-2"
                >
                  <span className="text-xs text-[#F5F5F4] truncate">{run.pr_title}</span>
                  <StatusBadge value={run.status} />
                </button>
              ))}
            </div>
          </section>
        )}
      </div>
    );
  }

  // Selected Run Detail Workspace (directly on canvas — no outer box wrapper)
  return (
    <div className="space-y-5 animate-enter">
      {loadingDetail && !detail ? (
        <div className="py-24 text-center text-xs text-[#8B8B95]">
          Loading review details...
        </div>
      ) : detail ? (
        <>
          {/* Header */}
          <div className="flex flex-wrap items-start justify-between gap-3 pb-4 border-b border-[#26262C]">
            <div className="min-w-0">
              <div className="flex items-center gap-2.5 flex-wrap">
                <h1 className="text-lg font-semibold tracking-tight text-[#F5F5F4]">
                  {detail.pr_title}
                </h1>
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
                    live
                  </span>
                )}
              </div>
            </div>

            <div className="flex items-center gap-4 text-xs text-[#8B8B95]">
              <span>
                Security:{" "}
                <strong className="text-[#F5F5F4]">{detail.security_findings.length}</strong>
              </span>
              <span>
                Quality:{" "}
                <strong className="text-[#F5F5F4]">{detail.style_findings.length}</strong>
              </span>
              <span>
                Tests:{" "}
                <strong className="text-[#FB923C]">
                  {detail.test_results?.status ?? "pending"}
                </strong>
              </span>
              <button
                type="button"
                onClick={() => onDeleteRun(detail.thread_id)}
                className="btn-ghost p-1.5 text-[#8B8B95] hover:text-[#FCA5A5] hover:border-[#EF4444]"
                title="Delete this run"
                aria-label="Delete run"
              >
                <Trash weight="regular" className="w-3.5 h-3.5" />
              </button>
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
                  "Publish this review summary directly onto the GitHub pull request."
                )}
              </span>
              <button
                type="button"
                disabled={postingComment}
                onClick={handlePostGitHubComment}
                className="btn-ghost px-3 py-1.5 text-xs font-medium inline-flex items-center gap-1.5"
              >
                <GitBranch weight="bold" className="w-3.5 h-3.5 text-[#F97316]" />
                {postingComment ? "Posting review..." : "Post Inline Review to GitHub"}
              </button>
            </div>
          )}

          {commentNotice && (
            <p className="mt-3 rounded-md border border-[#F97316]/30 bg-[#F97316]/10 px-3 py-2 text-xs text-[#FDBA74] break-all">
              {commentNotice}
            </p>
          )}

          {/* Pipeline Node Strip */}
          <div className="py-2 flex items-center gap-2 overflow-x-auto">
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

          {/* Plain-English Review Overview (AI-generated when available) */}
          <ReviewOverview
            detail={detail}
            generating={generatingOverview}
            onGenerate={handleGenerateOverview}
          />

          {/* Inline HITL Escalation Banner */}
          {pendingEscalation && (
            <div className="my-4 rounded-lg border border-[#F59E0B]/40 bg-[#F59E0B]/10 p-4">
              <div className="flex items-start gap-2.5">
                <ShieldWarning weight="bold" className="w-5 h-5 text-[#FCD34D] shrink-0 mt-0.5" />
                <div className="flex-1 min-w-0">
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <p className="text-xs font-semibold uppercase tracking-[0.06em] text-[#FCD34D]">
                      Approval Needed Before Continuing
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
                      placeholder="Optional note explaining your decision"
                      className="flex-1 rounded-md border border-[#F59E0B]/30 bg-[#0C0C0E] px-3 py-1.5 text-xs text-[#F5F5F4] placeholder:text-[#71717A] focus:outline-none focus:border-[#F97316]"
                    />
                    <button
                      type="button"
                      disabled={resolving}
                      onClick={() => handleResolve("approved")}
                      className="btn-primary px-3.5 py-1.5 text-xs"
                    >
                      Approve Block
                    </button>
                    <button
                      type="button"
                      disabled={resolving}
                      onClick={() => handleResolve("rejected")}
                      className="btn-ghost px-3.5 py-1.5 text-xs font-medium text-[#FCA5A5] hover:border-[#EF4444]"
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
                { id: "chat", label: "Chat" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`px-3.5 py-2 text-xs font-medium border-b-2 transition-colors whitespace-nowrap ${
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
          <div className="pt-4">
            {activeTab === "timeline" && (
              <div className="space-y-3">
                {liveEvents.length === 0 ? (
                  <p className="text-xs text-[#8B8B95] py-4">
                    Waiting for worker updates...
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
                  <h4 className="text-[10px] font-mono uppercase tracking-[0.12em] text-[#8A8A94] mb-2.5">
                    Security Findings ({detail.security_findings.length})
                  </h4>
                  {detail.security_findings.length === 0 ? (
                    <p className="text-xs text-[#71717A]">No security findings recorded.</p>
                  ) : (
                    <div className="divide-y divide-white/[0.06] border-t border-white/[0.06]">
                      {detail.security_findings.map((f, idx) => {
                        const fp = buildFindingFingerprint("security", f.message, f.snippet);
                        const dismissed = detail.dismissed_findings?.find(
                          (d) => d.fingerprint === fp
                        );
                        return (
                          <div
                            key={idx}
                            className={`py-3.5 ${dismissed ? "opacity-55" : ""}`}
                          >
                            <div className="flex items-center justify-between gap-2 flex-wrap">
                              <div className="flex items-center gap-2 flex-wrap">
                                <StatusBadge value={f.severity} />
                                <span className="font-mono text-[11px] text-[#A1A1AA]">
                                  {f.rule_id ?? "SEC"}
                                  {f.line ? ` · line ${f.line}` : ""}
                                </span>
                                {dismissed && (
                                  <span className="rounded-full bg-white/[0.08] px-2 py-0.5 text-[10px] font-mono text-[#A1A1AA]">
                                    Dismissed
                                  </span>
                                )}
                              </div>
                              {dismissed ? (
                                <button
                                  type="button"
                                  disabled={busyDismissFp === fp}
                                  onClick={() => handleUndoDismiss(dismissed.id)}
                                  className="btn-ghost inline-flex items-center gap-1 px-2.5 py-1 text-[10px]"
                                >
                                  <ArrowCounterClockwise weight="light" className="w-3 h-3" />
                                  Undo
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  disabled={busyDismissFp === fp}
                                  onClick={() =>
                                    handleDismissFinding(
                                      {
                                        kind: "security",
                                        fingerprint: fp,
                                        rule_id: f.rule_id,
                                        severity: f.severity,
                                        message: f.message,
                                        snippet: f.snippet,
                                        suggested_fix: f.suggested_fix,
                                        file_path: f.file_path,
                                      },
                                      "Dismissed from Findings tab."
                                    )
                                  }
                                  className="btn-ghost inline-flex items-center gap-1 px-2.5 py-1 text-[10px]"
                                >
                                  <X weight="light" className="w-3 h-3" />
                                  Not an Issue
                                </button>
                              )}
                            </div>
                            <p
                              className={`mt-1.5 text-xs text-[#F4F4F5] ${
                                dismissed ? "line-through text-[#8A8A94]" : ""
                              }`}
                            >
                              {f.message}
                            </p>
                            {f.snippet && (
                              <pre className="mt-2 rounded-lg bg-[#08080A] border border-white/[0.07] p-2.5 text-[11px] overflow-x-auto text-[#FDBA74]">
                                {f.snippet}
                              </pre>
                            )}
                            {f.recommendation && !dismissed && (
                              <p className="mt-1.5 text-xs text-[#8A8A94]">
                                Fix: {f.recommendation}
                              </p>
                            )}
                            {f.suggested_fix && !dismissed && (
                              <div className="mt-2">
                                <span className="text-[10px] uppercase tracking-[0.1em] text-[#FB923C] font-mono">
                                  Suggested Fix
                                </span>
                                <pre className="mt-1 rounded-lg bg-[#08080A] border border-[#F97316]/30 p-2.5 text-[11px] overflow-x-auto text-[#FDBA74]">
                                  {f.suggested_fix}
                                </pre>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                <div>
                  <h4 className="text-[10px] font-mono uppercase tracking-[0.12em] text-[#8A8A94] mb-2.5">
                    Performance & Style Notes ({detail.style_findings.length})
                  </h4>
                  {detail.style_findings.length === 0 ? (
                    <p className="text-xs text-[#71717A]">
                      No style or performance notes recorded.
                    </p>
                  ) : (
                    <div className="divide-y divide-white/[0.06] border-t border-white/[0.06]">
                      {detail.style_findings.map((f, idx) => {
                        const fp = buildFindingFingerprint("style", f.message, f.snippet);
                        const dismissed = detail.dismissed_findings?.find(
                          (d) => d.fingerprint === fp
                        );
                        return (
                          <div
                            key={idx}
                            className={`py-3.5 ${dismissed ? "opacity-55" : ""}`}
                          >
                            <div className="flex items-center justify-between gap-2 flex-wrap">
                              <div className="flex items-center gap-2 flex-wrap">
                                <StatusBadge value={f.severity} />
                                <span className="text-[11px] font-mono uppercase text-[#A1A1AA]">
                                  {f.category}
                                  {f.line ? ` · line ${f.line}` : ""}
                                </span>
                                {dismissed && (
                                  <span className="rounded-full bg-white/[0.08] px-2 py-0.5 text-[10px] font-mono text-[#A1A1AA]">
                                    Dismissed
                                  </span>
                                )}
                              </div>
                              {dismissed ? (
                                <button
                                  type="button"
                                  disabled={busyDismissFp === fp}
                                  onClick={() => handleUndoDismiss(dismissed.id)}
                                  className="btn-ghost inline-flex items-center gap-1 px-2.5 py-1 text-[10px]"
                                >
                                  <ArrowCounterClockwise weight="light" className="w-3 h-3" />
                                  Undo
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  disabled={busyDismissFp === fp}
                                  onClick={() =>
                                    handleDismissFinding(
                                      {
                                        kind: "style",
                                        fingerprint: fp,
                                        rule_id: f.category,
                                        severity: f.severity,
                                        message: f.message,
                                        snippet: f.snippet,
                                        suggested_fix: f.suggested_fix,
                                        file_path: f.file_path,
                                      },
                                      "Dismissed from Findings tab."
                                    )
                                  }
                                  className="btn-ghost inline-flex items-center gap-1 px-2.5 py-1 text-[10px]"
                                >
                                  <X weight="light" className="w-3 h-3" />
                                  Not an Issue
                                </button>
                              )}
                            </div>
                            <p
                              className={`mt-1.5 text-xs text-[#F4F4F5] ${
                                dismissed ? "line-through text-[#8A8A94]" : ""
                              }`}
                            >
                              {f.message}
                            </p>
                            {f.snippet && (
                              <pre className="mt-2 rounded bg-[#070709] border border-white/[0.06] px-2.5 py-1.5 text-[11px] font-mono text-[#D4D4D8] overflow-x-auto">
                                {f.snippet}
                              </pre>
                            )}
                            {f.suggestion && !dismissed && (
                              <p className="mt-1.5 text-xs text-[#8A8A94]">
                                Suggestion: {f.suggestion}
                              </p>
                            )}
                            {f.suggested_fix && !dismissed && (
                              <div className="mt-2">
                                <span className="text-[10px] uppercase tracking-[0.1em] text-[#FB923C] font-mono">
                                  Suggested Fix
                                </span>
                                <pre className="mt-1 rounded-lg bg-[#08080A] border border-[#F97316]/30 p-2.5 text-[11px] overflow-x-auto text-[#FDBA74]">
                                  {f.suggested_fix}
                                </pre>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                <div>
                  <h4 className="text-[10px] font-mono uppercase tracking-[0.12em] text-[#8A8A94] mb-2">
                    Test Result
                  </h4>
                  {!detail.test_results ? (
                    <p className="text-xs text-[#71717A]">Tests have not run yet.</p>
                  ) : (
                    <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-3.5">
                      <div className="flex items-center gap-2">
                        <StatusBadge value={detail.test_results.status} />
                        <span className="font-mono text-[11px] text-[#8A8A94]">
                          exit_code={String(detail.test_results.exit_code)}
                        </span>
                      </div>
                      <pre className="mt-2 rounded-lg bg-[#08080A] border border-white/[0.06] p-2.5 text-[11px] overflow-x-auto text-[#D4D4D8]">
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
                    Final report will appear here once the review completes.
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
              <DiffViewer
                diffText={detail.diff_text}
                securityFindings={detail.security_findings}
                styleFindings={detail.style_findings}
                dismissedFindings={detail.dismissed_findings ?? []}
                onDismiss={handleDismissFinding}
                onUndoDismiss={handleUndoDismiss}
              />
            )}

            {activeTab === "chat" && <PRChatTab threadId={detail.thread_id} />}
          </div>
        </>
      ) : null}
    </div>
  );
}
