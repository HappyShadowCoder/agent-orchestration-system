interface StatusBadgeProps {
  value: string;
}

// Dark-mode semantic badges with orange accent palette (no green)
const STYLES: Record<string, string> = {
  critical: "bg-[#EF4444]/15 text-[#FCA5A5] border border-[#EF4444]/30",
  high: "bg-[#EF4444]/15 text-[#FCA5A5] border border-[#EF4444]/30",
  failed: "bg-[#EF4444]/15 text-[#FCA5A5] border border-[#EF4444]/30",
  rejected: "bg-[#EF4444]/15 text-[#FCA5A5] border border-[#EF4444]/30",
  timeout: "bg-[#EF4444]/15 text-[#FCA5A5] border border-[#EF4444]/30",
  security: "bg-[#EF4444]/15 text-[#FCA5A5] border border-[#EF4444]/30",

  awaiting_human: "bg-[#F59E0B]/15 text-[#FCD34D] border border-[#F59E0B]/35",
  pending: "bg-[#F59E0B]/15 text-[#FCD34D] border border-[#F59E0B]/35",
  medium: "bg-[#F59E0B]/15 text-[#FCD34D] border border-[#F59E0B]/35",
  skipped: "bg-[#27272A] text-[#A1A1AA] border border-[#3F3F46]",

  completed: "bg-[#F97316]/15 text-[#FB923C] border border-[#F97316]/35",
  approved: "bg-[#F97316]/15 text-[#FB923C] border border-[#F97316]/35",
  passed: "bg-[#F97316]/15 text-[#FB923C] border border-[#F97316]/35",
  low: "bg-[#F97316]/12 text-[#FDBA74] border border-[#F97316]/25",

  running: "bg-[#27272A] text-[#F5F5F4] border border-[#3F3F46]",
  queued: "bg-[#27272A] text-[#D4D4D8] border border-[#3F3F46]",
  performance: "bg-[#F97316]/10 text-[#FDBA74] border border-[#F97316]/25",
  style: "bg-[#1A1A1F] text-[#D4D4D8] border border-[#2C2C34]",
};

export function StatusBadge({ value }: StatusBadgeProps) {
  const key = value.toLowerCase();
  const classes =
    STYLES[key] ?? "bg-[#1A1A1F] text-[#8B8B95] border border-[#2C2C34]";
  const label = value.replaceAll("_", " ");
  return (
    <span
      className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[10px] font-medium uppercase tracking-[0.06em] whitespace-nowrap ${classes}`}
    >
      {label}
    </span>
  );
}
