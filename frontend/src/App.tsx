import { Brain, GearSix, GitPullRequest, ShieldWarning } from "@phosphor-icons/react";
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { EscalationsInbox } from "./components/EscalationsInbox";
import { MemoryExplorer } from "./components/MemoryExplorer";
import { SettingsModal } from "./components/SettingsModal";
import { TriageConsole } from "./components/TriageConsole";
import type { Escalation, HealthResponse, RunSummary, SamplePR } from "./types";

type NavTab = "console" | "escalations" | "memory";

export function App() {
  const [activeNav, setActiveNav] = useState<NavTab>("console");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [samples, setSamples] = useState<SamplePR[]>([]);
  const [escalations, setEscalations] = useState<Escalation[]>([]);
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);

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
    refreshData();
    api.getSamplePRs().then(setSamples).catch(() => {});
    const id = window.setInterval(refreshData, 5000);
    return () => window.clearInterval(id);
  }, [refreshData]);

  const pendingCount = escalations.filter((e) => e.status === "pending").length;

  function handleRunCreated(threadId: string) {
    setSelectedThreadId(threadId);
    refreshData();
  }

  function handleOpenRun(threadId: string) {
    setSelectedThreadId(threadId);
    setActiveNav("console");
  }

  return (
    <div className="min-h-screen bg-[#0C0C0E] text-[#D4D4D8]">
      {/* Dark Minimal Top Bar */}
      <header className="sticky top-0 z-20 bg-[#0C0C0E]/90 backdrop-blur-md border-b border-[#26262C]">
        <div className="max-w-7xl mx-auto px-6 h-16 flex items-center justify-between gap-4">
          <div className="flex items-center gap-6 min-w-0">
            <div className="flex items-center gap-2.5 shrink-0">
              <span className="w-2 h-6 rounded-sm bg-[#F97316]" />
              <span className="font-serif text-2xl tracking-tight text-[#F5F5F4]">
                AOS Triage
              </span>
              <span className="hidden sm:inline font-mono text-[11px] text-[#8B8B95]">
                langgraph · celery · hitl
              </span>
            </div>

            <nav className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => setActiveNav("console")}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${
                  activeNav === "console"
                    ? "bg-[#F97316] text-[#0C0C0E] font-semibold"
                    : "text-[#8B8B95] hover:text-[#F5F5F4] hover:bg-[#1A1A1F]"
                }`}
              >
                <GitPullRequest weight="bold" className="w-3.5 h-3.5" />
                Console
              </button>
              <button
                type="button"
                onClick={() => setActiveNav("escalations")}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${
                  activeNav === "escalations"
                    ? "bg-[#F97316] text-[#0C0C0E] font-semibold"
                    : "text-[#8B8B95] hover:text-[#F5F5F4] hover:bg-[#1A1A1F]"
                }`}
              >
                <ShieldWarning weight="bold" className="w-3.5 h-3.5" />
                Escalations
                {pendingCount > 0 && (
                  <span
                    className={`ml-0.5 inline-flex items-center justify-center min-w-[18px] h-[18px] rounded-full text-[10px] font-mono px-1 ${
                      activeNav === "escalations"
                        ? "bg-[#0C0C0E]/20 text-[#0C0C0E]"
                        : "bg-[#F59E0B]/20 text-[#FCD34D]"
                    }`}
                  >
                    {pendingCount}
                  </span>
                )}
              </button>
              <button
                type="button"
                onClick={() => setActiveNav("memory")}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${
                  activeNav === "memory"
                    ? "bg-[#F97316] text-[#0C0C0E] font-semibold"
                    : "text-[#8B8B95] hover:text-[#F5F5F4] hover:bg-[#1A1A1F]"
                }`}
              >
                <Brain weight="bold" className="w-3.5 h-3.5" />
                Memory
              </button>
            </nav>
          </div>

          {/* Service Health Dots + Settings Trigger */}
          <div className="flex items-center gap-3 font-mono text-[11px] text-[#8B8B95]">
            <div className="hidden md:flex items-center gap-3">
              {(
                [
                  ["pg", health?.services.postgres],
                  ["redis", health?.services.redis],
                  ["chroma", health?.services.chromadb],
                ] as const
              ).map(([label, ok]) => (
                <span key={label} className="inline-flex items-center gap-1.5">
                  <span
                    className={`w-1.5 h-1.5 rounded-full ${
                      ok ? "bg-[#F97316]" : ok === false ? "bg-[#EF4444]" : "bg-[#52525B]"
                    }`}
                  />
                  {label}
                </span>
              ))}
              {health && (
                <span className="pl-3 border-l border-[#26262C] text-[#FDBA74]">
                  {health.models.supervisor.split(":")[1]}
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={() => setSettingsOpen(true)}
              className="btn-ghost inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-sans font-medium"
              aria-label="Open Settings"
            >
              <GearSix weight="bold" className="w-3.5 h-3.5 text-[#F97316]" />
              <span className="hidden sm:inline">Settings</span>
            </button>
          </div>
        </div>
      </header>

      {/* Main Content */}
      <main className="max-w-7xl mx-auto px-6 py-8">
        {activeNav === "console" && (
          <TriageConsole
            runs={runs}
            samples={samples}
            selectedThreadId={selectedThreadId}
            onSelectThread={setSelectedThreadId}
            onRunCreated={handleRunCreated}
            onStateChanged={refreshData}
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

      <SettingsModal
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        onSaved={refreshData}
      />
    </div>
  );
}

export default App;
