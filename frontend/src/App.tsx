import {
  Brain,
  GearSix,
  GitPullRequest,
  Plus,
  ShieldWarning,
  Trash,
} from "@phosphor-icons/react";
import { useCallback, useEffect, useState } from "react";
import { api, setStoredApiKey } from "./api";
import { EscalationsInbox } from "./components/EscalationsInbox";
import { MemoryExplorer } from "./components/MemoryExplorer";
import { SettingsModal } from "./components/SettingsModal";
import { TriageConsole } from "./components/TriageConsole";
import type { Escalation, HealthResponse, RunSummary, SamplePR } from "./types";

type NavTab = "console" | "escalations" | "memory";

function runDotColor(status: string): string {
  switch (status) {
    case "completed":
    case "approved":
    case "passed":
      return "bg-[#F97316]";
    case "awaiting_human":
    case "pending":
      return "bg-[#F59E0B]";
    case "failed":
    case "rejected":
      return "bg-[#EF4444]";
    default:
      return "bg-[#71717A] animate-pulse";
  }
}

export function App() {
  const [activeNav, setActiveNav] = useState<NavTab>("console");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [samples, setSamples] = useState<SamplePR[]>([]);
  const [escalations, setEscalations] = useState<Escalation[]>([]);
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [authRequired, setAuthRequired] = useState(false);
  const [apiKeyInput, setApiKeyInput] = useState("");

  const refreshData = useCallback(async () => {
    try {
      const [h, r, e] = await Promise.all([
        api.getHealth(),
        api.listRuns(),
        api.listEscalations(),
      ]);
      setHealth(h);
      setRuns(r);
      setEscalations(e);
    } catch {
      // Backend might still be starting up
    }
  }, []);

  useEffect(() => {
    const onUnauthorized = () => setAuthRequired(true);
    window.addEventListener("aos:unauthorized", onUnauthorized);
    refreshData();
    api.getSamplePRs().then(setSamples).catch(() => {});
    const id = window.setInterval(refreshData, 5000);
    return () => {
      window.removeEventListener("aos:unauthorized", onUnauthorized);
      window.clearInterval(id);
    };
  }, [refreshData]);

  function handleUnlock(e: React.FormEvent) {
    e.preventDefault();
    setStoredApiKey(apiKeyInput);
    setAuthRequired(false);
    setApiKeyInput("");
    refreshData();
    api.getSamplePRs().then(setSamples).catch(() => {});
  }

  const pendingCount = escalations.filter((e) => e.status === "pending").length;

  function handleRunCreated(threadId: string) {
    setSelectedThreadId(threadId);
    setActiveNav("console");
    refreshData();
  }

  function handleOpenRun(threadId: string) {
    setSelectedThreadId(threadId);
    setActiveNav("console");
  }

  function handleNewReview() {
    setSelectedThreadId(null);
    setActiveNav("console");
  }

  async function handleDeleteRun(threadId: string) {
    if (!window.confirm("Delete this PR review run and its history?")) return;
    await api.deleteRun(threadId);
    if (selectedThreadId === threadId) {
      setSelectedThreadId(null);
    }
    refreshData();
  }

  return (
    <div className="min-h-screen flex flex-col bg-[#0C0C0E] text-[#D4D4D8]">
      {/* Minimal Top Navbar: App Name + Settings Icon Only */}
      <header className="sticky top-0 z-30 h-14 shrink-0 bg-[#0C0C0E]/95 backdrop-blur-md border-b border-[#26262C] px-5 flex items-center justify-between">
        <button type="button" onClick={handleNewReview} className="flex items-center gap-2.5 group">
          <img
            src="/logo.svg"
            alt="DiffGate logo"
            className="w-7 h-7 shrink-0 transition-transform duration-150 group-hover:scale-105"
          />
          <span className="font-serif text-2xl tracking-tight text-[#F5F5F4] leading-none">
            DiffGate
          </span>
        </button>

        <button
          type="button"
          onClick={() => setSettingsOpen(true)}
          className="btn-ghost p-2 text-[#D4D4D8] hover:text-[#F5F5F4]"
          aria-label="Open Settings"
          title="Settings"
        >
          <GearSix weight="bold" className="w-4 h-4 text-[#F97316]" />
        </button>
      </header>

      {/* Sidebar + Main Workspace */}
      <div className="flex-1 flex flex-col md:flex-row min-h-0">
        {/* Left Sidebar */}
        <aside className="w-full md:w-64 shrink-0 border-b md:border-b-0 md:border-r border-[#26262C] bg-[#101013] flex flex-col md:sticky md:top-14 md:h-[calc(100vh-3.5rem)]">
          <div className="p-3 space-y-3">
            <button
              type="button"
              onClick={handleNewReview}
              className="btn-primary w-full inline-flex items-center justify-center gap-2 px-3 py-2 text-xs"
            >
              <Plus weight="bold" className="w-3.5 h-3.5" />
              New PR Review
            </button>

            <nav className="flex md:flex-col gap-1 overflow-x-auto md:overflow-visible">
              <button
                type="button"
                onClick={() => setActiveNav("console")}
                className={`inline-flex items-center gap-2.5 px-3 py-2 rounded-md text-xs font-medium transition-colors whitespace-nowrap ${
                  activeNav === "console"
                    ? "bg-[#F97316]/15 text-[#FB923C] border border-[#F97316]/30"
                    : "text-[#8B8B95] hover:text-[#F5F5F4] hover:bg-[#1A1A1F] border border-transparent"
                }`}
              >
                <GitPullRequest weight="bold" className="w-4 h-4 shrink-0" />
                Console
              </button>

              <button
                type="button"
                onClick={() => setActiveNav("escalations")}
                className={`inline-flex items-center justify-between gap-2 px-3 py-2 rounded-md text-xs font-medium transition-colors whitespace-nowrap ${
                  activeNav === "escalations"
                    ? "bg-[#F97316]/15 text-[#FB923C] border border-[#F97316]/30"
                    : "text-[#8B8B95] hover:text-[#F5F5F4] hover:bg-[#1A1A1F] border border-transparent"
                }`}
              >
                <span className="inline-flex items-center gap-2.5">
                  <ShieldWarning weight="bold" className="w-4 h-4 shrink-0" />
                  Escalations
                </span>
                {pendingCount > 0 && (
                  <span className="inline-flex items-center justify-center min-w-[18px] h-[18px] rounded-full bg-[#F59E0B]/20 text-[#FCD34D] text-[10px] font-mono px-1">
                    {pendingCount}
                  </span>
                )}
              </button>

              <button
                type="button"
                onClick={() => setActiveNav("memory")}
                className={`inline-flex items-center gap-2.5 px-3 py-2 rounded-md text-xs font-medium transition-colors whitespace-nowrap ${
                  activeNav === "memory"
                    ? "bg-[#F97316]/15 text-[#FB923C] border border-[#F97316]/30"
                    : "text-[#8B8B95] hover:text-[#F5F5F4] hover:bg-[#1A1A1F] border border-transparent"
                }`}
              >
                <Brain weight="bold" className="w-4 h-4 shrink-0" />
                Memory
              </button>
            </nav>
          </div>

          {/* Recent Runs inside Sidebar */}
          <div className="hidden md:flex flex-col flex-1 min-h-0 border-t border-[#26262C]">
            <div className="px-4 py-2.5 flex items-center justify-between">
              <span className="text-[10px] font-semibold uppercase tracking-[0.07em] text-[#71717A]">
                Recent Runs
              </span>
              <span className="font-mono text-[10px] text-[#71717A]">{runs.length}</span>
            </div>

            {runs.length === 0 ? (
              <p className="px-4 py-6 text-[11px] text-[#71717A]">
                No runs yet. Click New PR Review to start.
              </p>
            ) : (
              <div className="flex-1 overflow-y-auto px-2 pb-3 space-y-0.5">
                {runs.map((run) => {
                  const active = activeNav === "console" && run.thread_id === selectedThreadId;
                  return (
                    <div
                      key={run.thread_id}
                      className={`group relative flex items-center rounded-md transition-colors ${
                        active
                          ? "bg-[#1A1A1F] border border-[#F97316]/35"
                          : "hover:bg-[#16161B] border border-transparent"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => handleOpenRun(run.thread_id)}
                        className="flex-1 min-w-0 text-left px-2.5 py-2 pr-8"
                      >
                        <div className="flex items-center gap-2">
                          <span
                            className={`w-1.5 h-1.5 rounded-full shrink-0 ${runDotColor(run.status)}`}
                          />
                          <span className="text-xs text-[#F5F5F4] truncate font-medium">
                            {run.pr_title}
                          </span>
                        </div>
                        <div className="mt-1 pl-3.5 flex items-center justify-between gap-2 text-[10px] font-mono text-[#71717A]">
                          <span className="truncate">
                            {run.repo_full_name && run.pr_number
                              ? `${run.repo_full_name.split("/")[1]}#${run.pr_number}`
                              : run.thread_id}
                          </span>
                          <span className="shrink-0">
                            {run.pending_escalations > 0
                              ? "action"
                              : new Date(run.created_at).toLocaleTimeString([], {
                                  hour: "2-digit",
                                  minute: "2-digit",
                                })}
                          </span>
                        </div>
                      </button>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          handleDeleteRun(run.thread_id);
                        }}
                        className="absolute right-1.5 p-1 rounded text-[#71717A] opacity-0 group-hover:opacity-100 hover:text-[#FCA5A5] hover:bg-[#EF4444]/10 transition-all"
                        aria-label={`Delete run ${run.thread_id}`}
                        title="Delete run"
                      >
                        <Trash weight="regular" className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </aside>

        {/* Main Workspace */}
        <main className="flex-1 min-w-0 px-5 sm:px-8 py-6 max-w-7xl w-full mx-auto">
          {activeNav === "console" && (
            <TriageConsole
              runs={runs}
              samples={samples}
              selectedThreadId={selectedThreadId}
              onSelectThread={setSelectedThreadId}
              onRunCreated={handleRunCreated}
              onStateChanged={refreshData}
              onDeleteRun={handleDeleteRun}
            />
          )}
          {activeNav === "escalations" && (
            <EscalationsInbox
              escalations={escalations}
              onResolved={refreshData}
              onOpenRun={handleOpenRun}
            />
          )}
          {activeNav === "memory" && <MemoryExplorer />}
        </main>
      </div>

      <SettingsModal
        open={settingsOpen}
        health={health}
        onClose={() => setSettingsOpen(false)}
        onSaved={refreshData}
      />

      {authRequired && (
        <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <form
            onSubmit={handleUnlock}
            className="w-full max-w-sm rounded-md border border-[#26262C] bg-[#141417] p-5 space-y-3"
          >
            <h2 className="text-sm font-semibold text-[#F5F5F4]">API Key Required</h2>
            <p className="text-xs text-[#8B8B95]">
              This server has <code className="font-mono text-[#FDBA74]">AOS_API_KEY</code> enabled.
              Enter your key to unlock API requests and live streaming (stored in sessionStorage only).
            </p>
            <input
              type="password"
              value={apiKeyInput}
              onChange={(e) => setApiKeyInput(e.target.value)}
              placeholder="Enter AOS_API_KEY"
              className="input-flat w-full px-3 py-2 text-xs font-mono"
              autoFocus
            />
            <button type="submit" className="btn-primary w-full py-2 text-xs">
              Unlock Dashboard
            </button>
          </form>
        </div>
      )}
    </div>
  );
}

export default App;
