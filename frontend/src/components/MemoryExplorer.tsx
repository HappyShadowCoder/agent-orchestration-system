import { MagnifyingGlass, Plus, Trash } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { api } from "../api";
import type { MemoryItem } from "../types";
import { StatusBadge } from "./StatusBadge";

export function MemoryExplorer() {
  const [guidelines, setGuidelines] = useState<MemoryItem[]>([]);
  const [episodic, setEpisodic] = useState<MemoryItem[]>([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<{
    guidelines: MemoryItem[];
    episodic: MemoryItem[];
  } | null>(null);

  const [newRule, setNewRule] = useState("");
  const [newCategory, setNewCategory] = useState<"security" | "performance" | "style" | "testing">("style");
  const [busy, setBusy] = useState(false);

  async function refresh() {
    const [g, e] = await Promise.all([api.listGuidelines(), api.listEpisodic()]);
    setGuidelines(g);
    setEpisodic(e);
  }

  useEffect(() => {
    refresh().catch(() => {});
  }, []);

  async function handleSearch(e: React.FormEvent) {
    e.preventDefault();
    if (!searchQuery.trim()) {
      setSearchResults(null);
      return;
    }
    setBusy(true);
    try {
      const res = await api.searchMemory(searchQuery.trim());
      setSearchResults({ guidelines: res.guidelines, episodic: res.episodic });
    } finally {
      setBusy(false);
    }
  }

  async function handleAddRule(e: React.FormEvent) {
    e.preventDefault();
    if (newRule.trim().length < 10) return;
    setBusy(true);
    try {
      await api.addGuideline(newRule.trim(), newCategory);
      setNewRule("");
      await refresh();
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(id?: string) {
    if (!id) return;
    await api.deleteGuideline(id);
    await refresh();
  }

  return (
    <div className="space-y-6 animate-enter">
      <div>
        <h2 className="text-2xl sm:text-3xl font-semibold tracking-[-0.03em] text-[#F4F4F5]">
          ChromaDB Memory Explorer
        </h2>
        <p className="text-sm text-[#8B8B95] mt-1">
          Manage repository coding guidelines retrieved by the Performance & Style Agent and inspect episodic PR review memory.
        </p>
      </div>

      {/* Semantic Search */}
      <form onSubmit={handleSearch} className="card-flat p-4 flex flex-col sm:flex-row gap-2">
        <div className="relative flex-1">
          <MagnifyingGlass
            weight="regular"
            className="w-4 h-4 text-[#8B8B95] absolute left-3 top-1/2 -translate-y-1/2"
          />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Semantic search across ChromaDB (e.g., SQL f-string or N+1 query)"
            className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] pl-9 pr-3 py-2 text-sm text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316]"
          />
        </div>
        <button type="submit" disabled={busy} className="btn-primary px-4 py-2 text-xs">
          Search Vectors
        </button>
        {searchResults && (
          <button
            type="button"
            onClick={() => {
              setSearchQuery("");
              setSearchResults(null);
            }}
            className="btn-ghost px-3 py-2 text-xs"
          >
            Clear
          </button>
        )}
      </form>

      {searchResults && (
        <div className="card-flat p-5 space-y-3 bg-[#1A1A1F]">
          <h3 className="text-xs font-semibold uppercase tracking-[0.06em] text-[#FB923C]">
            Top Vector Matches
          </h3>
          {searchResults.guidelines.map((item, i) => (
            <div
              key={`sg-${i}`}
              className="rounded-md border border-[#26262C] bg-[#0C0C0E] p-3 text-xs"
            >
              <div className="flex items-center justify-between gap-2 mb-1">
                <StatusBadge value={String(item.metadata?.category ?? "guideline")} />
                {typeof item.distance === "number" && (
                  <span className="font-mono text-[10px] text-[#8B8B95]">
                    distance {item.distance.toFixed(3)}
                  </span>
                )}
              </div>
              <p className="text-[#F5F5F4]">{item.text}</p>
            </div>
          ))}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Coding Guidelines */}
        <section className="card-flat p-6 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-[#F5F5F4]">Coding Guidelines</h3>
            <span className="font-mono text-[11px] text-[#8B8B95]">
              {guidelines.length} rules
            </span>
          </div>

          <form onSubmit={handleAddRule} className="space-y-2 pb-4 border-b border-[#26262C]">
            <textarea
              rows={2}
              value={newRule}
              onChange={(e) => setNewRule(e.target.value)}
              placeholder="Add a custom repo guideline (min 10 chars)..."
              className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 text-xs text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316]"
            />
            <div className="flex items-center gap-2">
              <select
                value={newCategory}
                onChange={(e) =>
                  setNewCategory(
                    e.target.value as "security" | "performance" | "style" | "testing"
                  )
                }
                className="rounded-md border border-[#26262C] bg-[#0C0C0E] px-2.5 py-1.5 text-xs text-[#F5F5F4] focus:outline-none focus:border-[#F97316]"
              >
                <option value="style">style</option>
                <option value="performance">performance</option>
                <option value="security">security</option>
                <option value="testing">testing</option>
              </select>
              <button
                type="submit"
                disabled={busy || newRule.trim().length < 10}
                className="btn-primary inline-flex items-center gap-1.5 px-3 py-1.5 text-xs"
              >
                <Plus weight="bold" className="w-3 h-3" />
                Embed & Save
              </button>
            </div>
          </form>

          <div className="space-y-2.5 max-h-[380px] overflow-y-auto">
            {guidelines.map((g) => (
              <div
                key={g.id}
                className="rounded-md border border-[#26262C] bg-[#1A1A1F] p-3 flex items-start justify-between gap-3"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2 mb-1">
                    <StatusBadge value={String(g.metadata?.category ?? "style")} />
                    <span className="font-mono text-[10px] text-[#71717A]">{g.id}</span>
                  </div>
                  <p className="text-xs text-[#D4D4D8]">{g.text}</p>
                </div>
                <button
                  type="button"
                  onClick={() => handleDelete(g.id)}
                  className="text-[#71717A] hover:text-[#FCA5A5] p-1 shrink-0"
                  title="Delete guideline"
                >
                  <Trash weight="regular" className="w-3.5 h-3.5" />
                </button>
              </div>
            ))}
          </div>
        </section>

        {/* Episodic Memory */}
        <section className="card-flat p-6 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-[#F5F5F4]">Episodic Review Memory</h3>
            <span className="font-mono text-[11px] text-[#8B8B95]">
              {episodic.length} memories
            </span>
          </div>

          {episodic.length === 0 ? (
            <p className="py-10 text-center text-xs text-[#8B8B95]">
              Completed PR triage summaries and human HITL decisions will appear here automatically.
            </p>
          ) : (
            <div className="space-y-2.5 max-h-[460px] overflow-y-auto">
              {episodic.map((m) => (
                <div
                  key={m.id}
                  className="rounded-md border border-[#26262C] bg-[#1A1A1F] p-3"
                >
                  <div className="flex items-center justify-between gap-2 mb-1">
                    <span className="font-mono text-[10px] text-[#FB923C]">
                      {String(m.metadata?.thread_id ?? m.id)}
                    </span>
                    <StatusBadge value={String(m.metadata?.human_decision ?? "auto")} />
                  </div>
                  <p className="text-xs text-[#D4D4D8] whitespace-pre-wrap">{m.text}</p>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
