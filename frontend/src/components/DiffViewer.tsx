import {
  ArrowCounterClockwise,
  CaretDown,
  CaretRight,
  Check,
  Copy,
  FileCode,
  ShieldWarning,
  X,
} from "@phosphor-icons/react";
import { Fragment, useMemo, useState } from "react";
import type { DismissedFinding, SecurityFinding, StyleFinding } from "../types";
import { StatusBadge } from "./StatusBadge";

export interface InlineFindingItem {
  kind: "security" | "style";
  fingerprint: string;
  rule_id?: string | null;
  severity: string;
  message: string;
  advice?: string;
  snippet?: string | null;
  suggested_fix?: string | null;
  file_path?: string | null;
  raw_line?: number;
}

export function buildFindingFingerprint(
  kind: "security" | "style",
  message: string,
  snippet?: string | null
): string {
  return `${kind}:${(snippet ?? "").trim().slice(0, 60)}:${message.trim().slice(0, 120)}`;
}

interface ParsedLine {
  type: "hunk" | "add" | "del" | "ctx";
  text: string;
  rawLine: number;
  oldLine: number | null;
  newLine: number | null;
}

interface ParsedFile {
  path: string;
  added: number;
  removed: number;
  lines: ParsedLine[];
}

function parseMultiFileDiff(diffText: string): ParsedFile[] {
  const rawLines = diffText.split("\n");
  const files: ParsedFile[] = [];
  let current: ParsedFile | null = null;
  let oldLine = 0;
  let newLine = 0;

  const ensureFallbackFile = () => {
    if (!current) {
      current = { path: "patch.diff", added: 0, removed: 0, lines: [] };
      files.push(current);
    }
  };

  for (let i = 0; i < rawLines.length; i++) {
    const line = rawLines[i];
    const rawLine = i + 1;

    if (line.startsWith("diff --git ")) {
      const m = line.match(/^diff --git a\/(.+?) b\/(.+)$/);
      current = { path: m ? m[2] : "file", added: 0, removed: 0, lines: [] };
      files.push(current);
      continue;
    }
    if (line.startsWith("+++ ")) {
      const target = line.slice(4).trim();
      const normalized = target === "/dev/null" ? "deleted" : target.replace(/^b\//, "");
      if (!current) {
        current = { path: normalized, added: 0, removed: 0, lines: [] };
        files.push(current);
      } else {
        current.path = normalized;
      }
      continue;
    }
    if (line.startsWith("--- ") || line.startsWith("index ") || line.startsWith("new file mode")) {
      continue;
    }

    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (hunk) {
      ensureFallbackFile();
      oldLine = Number(hunk[1]);
      newLine = Number(hunk[2]);
      current!.lines.push({
        type: "hunk",
        text: line,
        rawLine,
        oldLine: null,
        newLine: null,
      });
      continue;
    }

    ensureFallbackFile();
    if (line.startsWith("+") && !line.startsWith("+++")) {
      current!.added += 1;
      current!.lines.push({
        type: "add",
        text: line.slice(1),
        rawLine,
        oldLine: null,
        newLine: newLine > 0 ? newLine++ : null,
      });
    } else if (line.startsWith("-") && !line.startsWith("---")) {
      current!.removed += 1;
      current!.lines.push({
        type: "del",
        text: line.slice(1),
        rawLine,
        oldLine: oldLine > 0 ? oldLine++ : null,
        newLine: null,
      });
    } else if (line.startsWith(" ")) {
      current!.lines.push({
        type: "ctx",
        text: line.slice(1),
        rawLine,
        oldLine: oldLine > 0 ? oldLine++ : null,
        newLine: newLine > 0 ? newLine++ : null,
      });
    } else if (line.length > 0) {
      current!.lines.push({
        type: "ctx",
        text: line,
        rawLine,
        oldLine: null,
        newLine: null,
      });
    }
  }

  return files;
}

interface DiffViewerProps {
  diffText: string;
  securityFindings: SecurityFinding[];
  styleFindings: StyleFinding[];
  dismissedFindings: DismissedFinding[];
  onDismiss: (item: InlineFindingItem, reason: string) => Promise<void>;
  onUndoDismiss: (dismissId: number) => Promise<void>;
}

export function DiffViewer({
  diffText,
  securityFindings,
  styleFindings,
  dismissedFindings,
  onDismiss,
  onUndoDismiss,
}: DiffViewerProps) {
  const files = useMemo(() => parseMultiFileDiff(diffText), [diffText]);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [selectedFile, setSelectedFile] = useState<string>("all");
  const [copiedPath, setCopiedPath] = useState<string | null>(null);
  const [dismissDraft, setDismissDraft] = useState<Record<string, string>>({});
  const [openDismissFor, setOpenDismissFor] = useState<string | null>(null);
  const [busyFp, setBusyFp] = useState<string | null>(null);

  const dismissedByFp = useMemo(() => {
    const map = new Map<string, DismissedFinding>();
    for (const d of dismissedFindings) map.set(d.fingerprint, d);
    return map;
  }, [dismissedFindings]);

  const inlineMap = useMemo(() => {
    const allItems: InlineFindingItem[] = [
      ...securityFindings.map((f) => ({
        kind: "security" as const,
        fingerprint: buildFindingFingerprint("security", f.message, f.snippet),
        rule_id: f.rule_id,
        severity: f.severity,
        message: f.message,
        advice: f.recommendation,
        snippet: f.snippet,
        suggested_fix: f.suggested_fix,
        file_path: f.file_path,
        raw_line: f.line,
      })),
      ...styleFindings.map((f) => ({
        kind: "style" as const,
        fingerprint: buildFindingFingerprint("style", f.message, f.snippet),
        rule_id: f.category,
        severity: f.severity,
        message: f.message,
        advice: f.suggestion,
        snippet: f.snippet,
        suggested_fix: f.suggested_fix,
        file_path: f.file_path,
      })),
    ];

    const byKey = new Map<string, InlineFindingItem[]>();
    const unmatched: InlineFindingItem[] = [];

    for (const item of allItems) {
      let matchedKey: string | null = null;

      // 1. Match by deterministic raw line index
      if (typeof item.raw_line === "number") {
        for (const f of files) {
          const hit = f.lines.find((l) => l.rawLine === item.raw_line && l.type === "add");
          if (hit) {
            matchedKey = `${f.path}:${hit.rawLine}`;
            break;
          }
        }
      }

      // 2. Match by snippet content inside added lines
      if (!matchedKey && item.snippet) {
        const cleanSnippet = item.snippet.trim();
        for (const f of files) {
          if (
            item.file_path &&
            f.path !== item.file_path &&
            !f.path.endsWith(item.file_path)
          ) {
            continue;
          }
          const hit = f.lines.find(
            (l) =>
              l.type === "add" &&
              (l.text.trim() === cleanSnippet ||
                (cleanSnippet.length >= 12 && l.text.includes(cleanSnippet)))
          );
          if (hit) {
            matchedKey = `${f.path}:${hit.rawLine}`;
            break;
          }
        }
      }

      if (matchedKey) {
        const existing = byKey.get(matchedKey) ?? [];
        existing.push(item);
        byKey.set(matchedKey, existing);
      } else {
        unmatched.push(item);
      }
    }

    return { byKey, unmatched };
  }, [files, securityFindings, styleFindings]);

  const visibleFiles =
    selectedFile === "all" ? files : files.filter((f) => f.path === selectedFile);

  async function confirmDismiss(item: InlineFindingItem) {
    setBusyFp(item.fingerprint);
    try {
      await onDismiss(
        item,
        dismissDraft[item.fingerprint]?.trim() || "Marked as false positive / accepted pattern."
      );
      setOpenDismissFor(null);
      setDismissDraft((p) => {
        const next = { ...p };
        delete next[item.fingerprint];
        return next;
      });
    } finally {
      setBusyFp(null);
    }
  }

  async function undo(dismissId: number, fp: string) {
    setBusyFp(fp);
    try {
      await onUndoDismiss(dismissId);
    } finally {
      setBusyFp(null);
    }
  }

  function copyFileDiff(file: ParsedFile) {
    const text = file.lines
      .map((l) => (l.type === "add" ? `+${l.text}` : l.type === "del" ? `-${l.text}` : l.text))
      .join("\n");
    navigator.clipboard.writeText(text).then(() => {
      setCopiedPath(file.path);
      window.setTimeout(() => setCopiedPath(null), 1600);
    });
  }

  return (
    <div className="space-y-4">
      {/* File Filter Pills (when multiple files exist) */}
      {files.length > 1 && (
        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            onClick={() => setSelectedFile("all")}
            className={`px-3 py-1 rounded-full font-mono text-[11px] border transition-colors ${
              selectedFile === "all"
                ? "bg-[#F97316]/15 border-[#F97316]/45 text-[#FB923C]"
                : "bg-white/[0.03] border-white/[0.08] text-[#8A8A94] hover:text-[#F4F4F5]"
            }`}
          >
            All files ({files.length})
          </button>
          {files.map((file) => {
            const count = file.lines.reduce(
              (acc, l) => acc + (inlineMap.byKey.get(`${file.path}:${l.rawLine}`)?.length ?? 0),
              0
            );
            return (
              <button
                key={file.path}
                type="button"
                onClick={() => setSelectedFile(file.path)}
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full font-mono text-[11px] border transition-colors ${
                  selectedFile === file.path
                    ? "bg-[#F97316]/15 border-[#F97316]/45 text-[#FB923C]"
                    : "bg-white/[0.03] border-white/[0.08] text-[#8A8A94] hover:text-[#F4F4F5]"
                }`}
              >
                <span className="truncate max-w-[180px]">{file.path}</span>
                {count > 0 && (
                  <span className="px-1.5 rounded-full bg-[#F97316]/20 text-[#FDBA74] text-[10px]">
                    {count}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}

      {/* Per-File Flat Diff Sections */}
      {visibleFiles.map((file) => {
        const isCollapsed = !!collapsed[file.path];
        const fileFindingCount = file.lines.reduce(
          (acc, l) => acc + (inlineMap.byKey.get(`${file.path}:${l.rawLine}`)?.length ?? 0),
          0
        );

        return (
          <div key={file.path} className="rounded-lg border border-[#26262C] bg-[#141417] overflow-hidden">
            <div>
              {/* File header */}
              <div className="px-4 py-2.5 border-b border-[#26262C] flex items-center justify-between gap-3 bg-[#1A1A1F]">
                <button
                  type="button"
                  onClick={() =>
                    setCollapsed((p) => ({ ...p, [file.path]: !p[file.path] }))
                  }
                  className="flex items-center gap-2 min-w-0 text-left group"
                >
                  {isCollapsed ? (
                    <CaretRight weight="light" className="w-3.5 h-3.5 text-[#8A8A94] shrink-0" />
                  ) : (
                    <CaretDown weight="light" className="w-3.5 h-3.5 text-[#8A8A94] shrink-0" />
                  )}
                  <FileCode weight="light" className="w-4 h-4 text-[#F97316] shrink-0" />
                  <span className="font-mono text-xs text-[#F4F4F5] truncate group-hover:text-[#FDBA74] transition-colors">
                    {file.path}
                  </span>
                </button>

                <div className="flex items-center gap-3 shrink-0 font-mono text-[11px]">
                  <span className="text-[#FDBA74]">+{file.added}</span>
                  <span className="text-[#FCA5A5]">-{file.removed}</span>
                  {fileFindingCount > 0 && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-[#F97316]/15 border border-[#F97316]/30 px-2 py-0.5 text-[10px] text-[#FB923C]">
                      <ShieldWarning weight="light" className="w-3 h-3" />
                      {fileFindingCount}
                    </span>
                  )}
                  <button
                    type="button"
                    onClick={() => copyFileDiff(file)}
                    className="p-1 text-[#8A8A94] hover:text-[#F4F4F5] transition-colors"
                    title="Copy file diff"
                  >
                    {copiedPath === file.path ? (
                      <Check weight="bold" className="w-3.5 h-3.5 text-[#FB923C]" />
                    ) : (
                      <Copy weight="light" className="w-3.5 h-3.5" />
                    )}
                  </button>
                </div>
              </div>

              {/* Lines */}
              {!isCollapsed && (
                <div className="overflow-x-auto bg-[#0A0A0D]">
                  <table className="w-full border-collapse font-mono text-[11.5px] leading-relaxed">
                    <tbody>
                      {file.lines.map((line) => {
                        if (line.type === "hunk") {
                          return (
                            <tr key={line.rawLine} className="bg-white/[0.025] text-[#FB923C]/90">
                              <td colSpan={3} className="px-4 py-1 border-y border-white/[0.05]">
                                {line.text}
                              </td>
                            </tr>
                          );
                        }

                        const lineFindings = inlineMap.byKey.get(`${file.path}:${line.rawLine}`) ?? [];
                        const rowBg =
                          line.type === "add"
                            ? "bg-[#F97316]/[0.07]"
                            : line.type === "del"
                              ? "bg-[#EF4444]/[0.08]"
                              : "";
                        const textCol =
                          line.type === "add"
                            ? "text-[#FFEDD5]"
                            : line.type === "del"
                              ? "text-[#FCA5A5]"
                              : "text-[#A1A1AA]";
                        const marker =
                          line.type === "add" ? "+" : line.type === "del" ? "-" : " ";

                        return (
                          <Fragment key={line.rawLine}>
                            <tr className={rowBg}>
                              <td className="w-10 select-none text-right pr-2 pl-3 text-[#52525B] border-r border-white/[0.04]">
                                {line.oldLine ?? ""}
                              </td>
                              <td className="w-10 select-none text-right pr-2 pl-2 text-[#52525B] border-r border-white/[0.04]">
                                {line.newLine ?? ""}
                              </td>
                              <td className={`px-3 py-0.5 whitespace-pre ${textCol}`}>
                                <span className="select-none mr-2 opacity-60">{marker}</span>
                                {line.text}
                              </td>
                            </tr>
                            {lineFindings.map((finding) => {
                              const dismissed = dismissedByFp.get(finding.fingerprint);
                              const isOpen = openDismissFor === finding.fingerprint;
                              return (
                                <tr key={`f-${line.rawLine}-${finding.fingerprint}`}>
                                  <td colSpan={3} className="px-4 py-2.5 bg-[#121218] border-y border-white/[0.08]">
                                    <div
                                      className={`rounded-xl border p-3 font-sans ${
                                        dismissed
                                          ? "border-white/[0.06] bg-white/[0.015] opacity-60"
                                          : "border-[#F97316]/30 bg-[#F97316]/[0.04]"
                                      }`}
                                    >
                                      <div className="flex items-start justify-between gap-3 flex-wrap">
                                        <div className="flex items-center gap-2 flex-wrap">
                                          <StatusBadge value={finding.severity} />
                                          <span className="font-mono text-[10px] uppercase tracking-[0.06em] text-[#8A8A94]">
                                            {finding.kind}
                                            {finding.rule_id ? ` · ${finding.rule_id}` : ""}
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
                                            disabled={busyFp === finding.fingerprint}
                                            onClick={() => undo(dismissed.id, finding.fingerprint)}
                                            className="btn-ghost inline-flex items-center gap-1 px-2.5 py-1 text-[10px]"
                                          >
                                            <ArrowCounterClockwise weight="light" className="w-3 h-3" />
                                            Undo
                                          </button>
                                        ) : (
                                          <button
                                            type="button"
                                            onClick={() =>
                                              setOpenDismissFor(isOpen ? null : finding.fingerprint)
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
                                        {finding.message}
                                      </p>
                                      {finding.advice && !dismissed && (
                                        <p className="mt-1 text-[11px] text-[#8A8A94]">
                                          Fix: {finding.advice}
                                        </p>
                                      )}
                                      {finding.suggested_fix && !dismissed && (
                                        <pre className="mt-2 rounded-lg bg-[#08080A] border border-[#F97316]/25 p-2 font-mono text-[11px] text-[#FDBA74] overflow-x-auto">
                                          {finding.suggested_fix}
                                        </pre>
                                      )}
                                      {dismissed?.reason && (
                                        <p className="mt-1 text-[11px] text-[#71717A]">
                                          Saved to memory: {dismissed.reason}
                                        </p>
                                      )}
                                      {isOpen && !dismissed && (
                                        <div className="mt-2.5 flex flex-col sm:flex-row gap-2">
                                          <input
                                            type="text"
                                            value={dismissDraft[finding.fingerprint] ?? ""}
                                            onChange={(e) =>
                                              setDismissDraft((p) => ({
                                                ...p,
                                                [finding.fingerprint]: e.target.value,
                                              }))
                                            }
                                            placeholder="Why ignore this? (saved so future reviews stop flagging it)"
                                            className="flex-1 rounded-full border border-white/[0.1] bg-[#08080A] px-3 py-1.5 text-[11px] text-[#F4F4F5] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316]"
                                          />
                                          <button
                                            type="button"
                                            disabled={busyFp === finding.fingerprint}
                                            onClick={() => confirmDismiss(finding)}
                                            className="btn-primary px-3 py-1.5 text-[11px]"
                                          >
                                            {busyFp === finding.fingerprint ? "Saving..." : "Save & Dismiss"}
                                          </button>
                                        </div>
                                      )}
                                    </div>
                                  </td>
                                </tr>
                              );
                            })}
                          </Fragment>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        );
      })}

      {/* Unmatched file-level findings note */}
      {inlineMap.unmatched.length > 0 && (
        <div className="text-[11px] text-[#8A8A94] px-1">
          {inlineMap.unmatched.length} additional finding
          {inlineMap.unmatched.length > 1 ? "s" : ""} apply to the overall PR rather than a single
          line — view them in the <strong className="text-[#D4D4D8]">Findings</strong> tab.
        </div>
      )}
    </div>
  );
}
