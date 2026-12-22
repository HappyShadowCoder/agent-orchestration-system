import { Check, ShieldWarning, X } from "@phosphor-icons/react";
import { useState } from "react";
import { api } from "../api";
import type { Escalation } from "../types";
import { StatusBadge } from "./StatusBadge";

interface EscalationsInboxProps {
  escalations: Escalation[];
  onResolved: () => void;
  onOpenRun: (threadId: string) => void;
}

export function EscalationsInbox({
  escalations,
  onResolved,
  onOpenRun,
}: EscalationsInboxProps) {
  const [notes, setNotes] = useState<Record<number, string>>({});
  const [busyId, setBusyId] = useState<number | null>(null);
  const [filter, setFilter] = useState<"all" | "pending" | "resolved">("all");

  const filtered = escalations.filter((e) => {
    if (filter === "pending") return e.status === "pending";
    if (filter === "resolved") return e.status !== "pending";
    return true;
  });

  async function resolve(id: number, decision: "approved" | "rejected") {
    setBusyId(id);
    try {
      await api.resolveEscalation(id, decision, notes[id] ?? "");
      onResolved();
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="space-y-5 animate-enter">
      <div className="flex items-center justify-between flex-wrap gap-3">
        <div>
          <h2 className="text-2xl sm:text-3xl font-semibold tracking-[-0.03em] text-[#F4F4F5]">
            HITL Escalation Queue
          </h2>
          <p className="text-sm text-[#8B8B95] mt-1">
            Review paused LangGraph workflows saved to PostgreSQL checkpoints and approve or override proposed actions.
          </p>
        </div>

        <div className="flex items-center gap-1 rounded-md border border-[#26262C] bg-[#141417] p-1">
          {(["all", "pending", "resolved"] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              onClick={() => setFilter(tab)}
              className={`px-3 py-1 rounded text-xs font-medium capitalize transition-colors ${
                filter === tab
                  ? "bg-[#F97316] text-[#0C0C0E] font-semibold"
                  : "text-[#8B8B95] hover:text-[#F5F5F4]"
              }`}
            >
              {tab}
            </button>
          ))}
        </div>
      </div>

      {filtered.length === 0 ? (
        <div className="card-flat p-12 text-center">
          <ShieldWarning weight="regular" className="w-8 h-8 text-[#F97316]/70 mx-auto mb-3" />
          <p className="text-sm font-medium text-[#F5F5F4]">No escalations in this view</p>
          <p className="text-xs text-[#8B8B95] mt-1">
            Submit the “Critical SQLi + Key” sample diff in Console to trigger an interrupt().
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {filtered.map((esc) => (
            <div key={esc.id} className="card-flat p-5">
              <div className="flex items-start justify-between gap-3 flex-wrap">
                <div>
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="text-sm font-semibold text-[#F5F5F4]">
                      {esc.pr_title ?? esc.thread_id}
                    </span>
                    <StatusBadge value={esc.status} />
                    <StatusBadge value={esc.severity} />
                  </div>
                  <button
                    type="button"
                    onClick={() => onOpenRun(esc.thread_id)}
                    className="mt-1 font-mono text-[11px] text-[#FB923C] hover:text-[#FDBA74] underline underline-offset-2"
                  >
                    Open run {esc.thread_id}
                  </button>
                </div>
                <span className="font-mono text-[11px] text-[#71717A]">
                  #{esc.id} · {new Date(esc.created_at).toLocaleString()}
                </span>
              </div>

              <div className="mt-3 space-y-1.5 text-sm text-[#D4D4D8]">
                <p>
                  <strong className="text-[#F5F5F4]">Reason:</strong> {esc.reason}
                </p>
                <p className="text-xs">
                  <strong className="text-[#F5F5F4]">Proposed Action:</strong>{" "}
                  <span className="text-[#FDBA74]">{esc.proposed_action}</span>
                </p>
              </div>

              {esc.status === "pending" ? (
                <div className="mt-4 pt-4 border-t border-[#26262C] flex flex-col sm:flex-row gap-2">
                  <input
                    type="text"
                    value={notes[esc.id] ?? ""}
                    onChange={(e) => setNotes((prev) => ({ ...prev, [esc.id]: e.target.value }))}
                    placeholder="Feedback passed into Command(resume=...) for Supervisor synthesis"
                    className="flex-1 rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 text-xs text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316]"
                  />
                  <button
                    type="button"
                    disabled={busyId === esc.id}
                    onClick={() => resolve(esc.id, "approved")}
                    className="btn-primary inline-flex items-center justify-center gap-1.5 px-3.5 py-2 text-xs"
                  >
                    <Check weight="bold" className="w-3.5 h-3.5" />
                    Approve
                  </button>
                  <button
                    type="button"
                    disabled={busyId === esc.id}
                    onClick={() => resolve(esc.id, "rejected")}
                    className="btn-ghost inline-flex items-center justify-center gap-1.5 px-3.5 py-2 text-xs font-medium text-[#FCA5A5] hover:border-[#EF4444]"
                  >
                    <X weight="bold" className="w-3.5 h-3.5" />
                    Reject
                  </button>
                </div>
              ) : (
                esc.human_feedback && (
                  <p className="mt-3 pt-3 border-t border-[#26262C] text-xs text-[#8B8B95]">
                    Reviewer note: <span className="text-[#F5F5F4]">{esc.human_feedback}</span>
                  </p>
                )
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
