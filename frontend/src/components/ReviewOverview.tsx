import {
  CaretDown,
  CaretRight,
  Check,
  CheckCircle,
  ClipboardText,
  Clock,
  ShieldWarning,
  Sparkle,
  WarningCircle,
} from "@phosphor-icons/react";
import { useState } from "react";
import type { RunDetail } from "../types";
import { MermaidDiagram } from "./MermaidDiagram";

interface ReviewOverviewProps {
  detail: RunDetail;
  generating?: boolean;
  onGenerate?: () => void;
}

type VerdictTone = "danger" | "amber" | "orange" | "muted";

const TONE_BADGE: Record<VerdictTone, string> = {
  danger: "bg-[#EF4444]/15 text-[#FCA5A5] border border-[#EF4444]/35",
  amber: "bg-[#F59E0B]/15 text-[#FCD34D] border border-[#F59E0B]/35",
  orange: "bg-[#F97316]/15 text-[#FB923C] border border-[#F97316]/35",
  muted: "bg-[#27272A] text-[#E4E4E7] border border-[#3F3F46]",
};

const TONE_BORDER: Record<VerdictTone, string> = {
  danger: "border-[#EF4444]/30",
  amber: "border-[#F59E0B]/30",
  orange: "border-[#F97316]/30",
  muted: "border-[#26262C]",
};

const RISK_STYLE: Record<string, string> = {
  critical: "bg-[#EF4444]/15 text-[#FCA5A5] border border-[#EF4444]/35",
  high: "bg-[#EF4444]/12 text-[#FCA5A5] border border-[#EF4444]/25",
  medium: "bg-[#F59E0B]/15 text-[#FCD34D] border border-[#F59E0B]/35",
  low: "bg-[#F97316]/12 text-[#FDBA74] border border-[#F97316]/25",
  minimal: "bg-[#27272A] text-[#D4D4D8] border border-[#3F3F46]",
};

const EFFORT_LABELS: Record<number, string> = {
  1: "Trivial",
  2: "Easy",
  3: "Moderate",
  4: "Complex",
  5: "Very Complex",
};

function mapAIVerdict(verdict: string): { label: string; tone: VerdictTone } {
  switch (verdict) {
    case "action_required":
      return { label: "Action Required", tone: "danger" };
    case "needs_decision":
      return { label: "Needs Your Decision", tone: "amber" };
    case "suggestions":
      return { label: "Ready with Suggestions", tone: "orange" };
    case "looks_good":
      return { label: "Looks Good", tone: "orange" };
    default:
      return { label: "Walkthrough Ready", tone: "orange" };
  }
}

function getFallbackStatus(detail: RunDetail): {
  label: string;
  tone: VerdictTone;
  headline: string;
  nextStep: string;
} {
  const sec = detail.security_findings;
  const criticalCount = sec.filter((f) => f.severity === "critical").length;
  const highCount = sec.filter((f) => f.severity === "high").length;

  if (detail.status === "failed") {
    return {
      label: "Review Could Not Finish",
      tone: "danger",
      headline: "Something went wrong while analyzing this pull request.",
      nextStep: "Open the Trace tab to inspect where it stopped.",
    };
  }
  if (detail.status === "awaiting_human") {
    return {
      label: "Needs Your Decision",
      tone: "amber",
      headline:
        criticalCount > 0
          ? `Paused after spotting ${criticalCount} critical security concern${criticalCount > 1 ? "s" : ""}.`
          : "Paused waiting for your input before continuing.",
      nextStep: "Approve blocking or override below so the remaining checks can finish.",
    };
  }
  if (detail.status === "queued" || detail.status === "running") {
    return {
      label: "Review In Progress",
      tone: "muted",
      headline: "Reading the diff and running security, code quality, and test checks.",
      nextStep: "The full walkthrough appears here once the review completes.",
    };
  }
  if (criticalCount > 0 || highCount > 0) {
    return {
      label: "Action Required",
      tone: "danger",
      headline: `Flagged ${criticalCount > 0 ? `${criticalCount} critical` : `${highCount} high-severity`} security concern${criticalCount + highCount > 1 ? "s" : ""} in this pull request.`,
      nextStep: "Click Generate Walkthrough for effort rating, merge risk, and per-file summaries.",
    };
  }
  return {
    label: detail.style_findings.length > 0 ? "Ready with Suggestions" : "Looks Good",
    tone: "orange",
    headline: "Completed automated checks. Generate the walkthrough for a per-file summary.",
    nextStep: "Review findings below or click Generate Walkthrough.",
  };
}

export function ReviewOverview({ detail, generating, onGenerate }: ReviewOverviewProps) {
  const [copied, setCopied] = useState(false);
  const [walkthroughOpen, setWalkthroughOpen] = useState(true);
  const [filesOpen, setFilesOpen] = useState(true);
  const [diagramOpen, setDiagramOpen] = useState(true);

  const ai = detail.review_overview ?? null;
  const testLabel = !detail.test_results
    ? "Not run yet"
    : detail.test_results.status === "passed"
      ? "Passed"
      : detail.test_results.status === "failed"
        ? "Failed"
        : detail.test_results.status;

  const badge = ai ? mapAIVerdict(ai.verdict) : getFallbackStatus(detail);
  const headline = ai ? ai.headline : getFallbackStatus(detail).headline;
  const nextStep = ai ? ai.next_step : getFallbackStatus(detail).nextStep;
  const effort = ai?.review_effort ? Math.max(1, Math.min(5, ai.review_effort)) : null;
  const fileSummaries = ai?.file_summaries ?? [];

  function handleCopy() {
    const lines = [
      `PR Walkthrough — ${detail.pr_title}`,
      `Status: ${badge.label}${effort ? ` · Effort: ${effort}/5 (${EFFORT_LABELS[effort]})` : ""}${ai?.merge_risk ? ` · Merge Risk: ${ai.merge_risk.toUpperCase()}` : ""}`,
      "",
      ...(ai ? [`What changed: ${ai.what_changed}`, ""] : []),
      headline,
      ...(fileSummaries.length
        ? ["", "Changed files:", ...fileSummaries.map((f) => `- ${f.path}: ${f.summary}`)]
        : []),
      ...(ai?.key_risks?.length
        ? ["", "Key risks:", ...ai.key_risks.map((r) => `- ${r}`)]
        : []),
      "",
      `Next step: ${nextStep}`,
    ];
    navigator.clipboard.writeText(lines.join("\n")).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    });
  }

  return (
    <div className={`rounded-lg border bg-[#141417] p-4 sm:p-5 ${TONE_BORDER[badge.tone]}`}>
      {/* Header row (click toggle smoothly collapses/expands Walkthrough body) */}
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <button
          type="button"
          onClick={() => setWalkthroughOpen((p) => !p)}
          aria-expanded={walkthroughOpen}
          className="flex items-center gap-2.5 flex-wrap text-left group"
        >
          <CaretRight
            weight="bold"
            className={`w-3.5 h-3.5 text-[#8B8B95] group-hover:text-[#F5F5F4] transition-transform duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] ${
              walkthroughOpen ? "rotate-90" : "rotate-0"
            }`}
          />
          {badge.tone === "danger" ? (
            <ShieldWarning weight="bold" className="w-4 h-4 text-[#FCA5A5] shrink-0" />
          ) : badge.tone === "amber" ? (
            <WarningCircle weight="bold" className="w-4 h-4 text-[#FCD34D] shrink-0" />
          ) : badge.tone === "orange" ? (
            <CheckCircle weight="bold" className="w-4 h-4 text-[#FB923C] shrink-0" />
          ) : (
            <Clock weight="bold" className="w-4 h-4 text-[#A1A1AA] shrink-0" />
          )}
          <span className="text-xs font-semibold uppercase tracking-[0.06em] text-[#F5F5F4] group-hover:text-[#FDBA74] transition-colors">
            Walkthrough
          </span>
          <span
            className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[10px] font-medium uppercase tracking-[0.05em] ${TONE_BADGE[badge.tone]}`}
          >
            {badge.label}
          </span>
          {ai && (
            <span className="inline-flex items-center gap-1 rounded-full border border-[#F97316]/25 bg-[#F97316]/10 px-2 py-0.5 text-[10px] font-mono text-[#FDBA74]">
              <Sparkle weight="fill" className="w-2.5 h-2.5" />
              AI Summary
            </span>
          )}
          {detail.repo_config && (
            <span
              className="inline-flex items-center rounded-full border border-[#2C2C34] bg-[#0C0C0E] px-2 py-0.5 text-[10px] font-mono text-[#8B8B95]"
              title={
                detail.repo_config.skipped_files.length > 0
                  ? `Ignored: ${detail.repo_config.skipped_files.join(", ")}`
                  : "Active .aos.yml review profile"
              }
            >
              profile: {detail.repo_config.profile}
              {detail.repo_config.skipped_files.length > 0
                ? ` · skipped ${detail.repo_config.skipped_files.length}`
                : ""}
            </span>
          )}
        </button>

        <div className="flex items-center gap-2">
          {!ai && detail.status === "completed" && onGenerate && (
            <button
              type="button"
              disabled={generating}
              onClick={onGenerate}
              className="btn-primary inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px]"
            >
              <Sparkle weight="bold" className="w-3 h-3" />
              {generating ? "Generating..." : "Generate Walkthrough"}
            </button>
          )}
          {ai && (!effort || fileSummaries.length === 0) && onGenerate && (
            <button
              type="button"
              disabled={generating}
              onClick={onGenerate}
              className="btn-ghost inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px]"
              title="Refresh walkthrough with Effort rating, Merge Risk, and Changed Files table"
            >
              <Sparkle weight="bold" className="w-3 h-3 text-[#F97316]" />
              {generating ? "Refreshing..." : "Refresh"}
            </button>
          )}
          <button
            type="button"
            onClick={handleCopy}
            className="btn-ghost inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] text-[#D4D4D8]"
            title="Copy walkthrough"
          >
            {copied ? (
              <>
                <Check weight="bold" className="w-3 h-3 text-[#FB923C]" />
                Copied
              </>
            ) : (
              <>
                <ClipboardText weight="regular" className="w-3 h-3" />
                Copy
              </>
            )}
          </button>
          <button
            type="button"
            onClick={() => setWalkthroughOpen((p) => !p)}
            aria-expanded={walkthroughOpen}
            className="btn-ghost px-2.5 py-1 text-[11px] text-[#8B8B95] hover:text-[#F5F5F4]"
          >
            {walkthroughOpen ? "Collapse" : "Expand"}
          </button>
        </div>
      </div>

      {/* Smooth CSS Grid accordion body */}
      <div
        className={`grid transition-[grid-template-rows,opacity] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] ${
          walkthroughOpen ? "grid-rows-[1fr] opacity-100" : "grid-rows-[0fr] opacity-0"
        }`}
      >
        <div className="overflow-hidden">
          <div className="pt-3.5 space-y-3.5">

      {/* CodeRabbit-style Walkthrough Metrics Row */}
      {(effort || ai?.merge_risk) && (
        <div className="flex items-center gap-5 flex-wrap py-2 border-y border-[#26262C] text-xs">
          {effort && (
            <div className="flex items-center gap-2">
              <span className="text-[#8B8B95]">Review effort:</span>
              <div className="flex items-center gap-1">
                {[1, 2, 3, 4, 5].map((level) => (
                  <span
                    key={level}
                    className={`w-3.5 h-1.5 rounded-sm ${
                      level <= effort ? "bg-[#F97316]" : "bg-[#2C2C34]"
                    }`}
                  />
                ))}
              </div>
              <span className="font-mono text-[11px] text-[#F5F5F4]">
                {effort}/5 · {EFFORT_LABELS[effort]}
              </span>
            </div>
          )}

          {ai?.merge_risk && (
            <div className="flex items-center gap-2">
              <span className="text-[#8B8B95]">Merge risk:</span>
              <span
                className={`inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-medium uppercase tracking-[0.05em] ${
                  RISK_STYLE[ai.merge_risk.toLowerCase()] ?? RISK_STYLE.medium
                }`}
              >
                {ai.merge_risk}
              </span>
            </div>
          )}

          <div className="flex items-center gap-4 text-[#8B8B95] ml-auto">
            <span>
              Security: <strong className="text-[#F5F5F4]">{detail.security_findings.length}</strong>
            </span>
            <span>
              Quality: <strong className="text-[#F5F5F4]">{detail.style_findings.length}</strong>
            </span>
            <span>
              Tests:{" "}
              <strong
                className={
                  testLabel === "Passed"
                    ? "text-[#FB923C]"
                    : testLabel === "Failed"
                      ? "text-[#FCA5A5]"
                      : "text-[#D4D4D8]"
                }
              >
                {testLabel}
              </strong>
            </span>
          </div>
        </div>
      )}

      {/* What actually changed */}
      {ai?.what_changed && (
        <p className="text-xs text-[#D4D4D8] bg-[#0C0C0E] border border-[#26262C] rounded-md px-3 py-2 leading-relaxed">
          <span className="text-[#8B8B95] font-medium mr-1.5">What changed:</span>
          {ai.what_changed}
        </p>
      )}

      {/* Headline */}
      <p className="text-sm text-[#F5F5F4] font-medium leading-snug">{headline}</p>

      {/* AI Key Risks */}
      {ai?.key_risks && ai.key_risks.length > 0 && (
        <ul className="space-y-1 text-xs text-[#D4D4D8] list-disc list-inside marker:text-[#F97316]">
          {ai.key_risks.map((risk, idx) => (
            <li key={idx}>{risk}</li>
          ))}
        </ul>
      )}

      {/* Collapsible Changed Files Summary Table */}
      {fileSummaries.length > 0 && (
        <div className="border border-[#26262C] rounded-md overflow-hidden bg-[#0C0C0E]">
          <button
            type="button"
            onClick={() => setFilesOpen((p) => !p)}
            className="w-full px-3 py-2 flex items-center justify-between text-xs font-medium text-[#D4D4D8] hover:bg-[#141417] transition-colors"
          >
            <span className="inline-flex items-center gap-1.5">
              {filesOpen ? (
                <CaretDown weight="bold" className="w-3 h-3 text-[#8B8B95]" />
              ) : (
                <CaretRight weight="bold" className="w-3 h-3 text-[#8B8B95]" />
              )}
              Changed Files ({fileSummaries.length})
            </span>
          </button>
          {filesOpen && (
            <div className="overflow-x-auto border-t border-[#26262C]">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#141417] text-[10px] uppercase tracking-[0.06em] text-[#8B8B95]">
                  <tr>
                    <th className="px-3 py-1.5 font-medium">File</th>
                    <th className="px-3 py-1.5 font-medium">Summary</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#26262C]">
                  {fileSummaries.map((entry, i) => (
                    <tr key={`${entry.path}-${i}`}>
                      <td className="px-3 py-2 font-mono text-[11px] text-[#FDBA74] whitespace-nowrap align-top">
                        {entry.path}
                      </td>
                      <td className="px-3 py-2 text-[#D4D4D8]">{entry.summary}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Collapsible Mermaid Sequence Diagram */}
      {ai?.sequence_diagram && (
        <div className="border border-[#26262C] rounded-md overflow-hidden bg-[#0C0C0E]">
          <button
            type="button"
            onClick={() => setDiagramOpen((p) => !p)}
            className="w-full px-3 py-2 flex items-center justify-between text-xs font-medium text-[#D4D4D8] hover:bg-[#141417] transition-colors"
          >
            <span className="inline-flex items-center gap-1.5">
              {diagramOpen ? (
                <CaretDown weight="bold" className="w-3 h-3 text-[#8B8B95]" />
              ) : (
                <CaretRight weight="bold" className="w-3 h-3 text-[#8B8B95]" />
              )}
              Sequence Diagram
            </span>
          </button>
          {diagramOpen && (
            <div className="border-t border-[#26262C]">
              <MermaidDiagram chart={ai.sequence_diagram} />
            </div>
          )}
        </div>
      )}

      {/* Next step */}
      <div className="pt-2 border-t border-[#26262C] flex items-start gap-2 text-xs">
        <span className="w-20 shrink-0 text-[#FDBA74] font-medium">Next step</span>
        <span className="text-[#D4D4D8]">{nextStep}</span>
      </div>
          </div>
        </div>
      </div>
    </div>
  );
}
