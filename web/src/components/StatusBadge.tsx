import type { JobStatus } from "../types";

interface StatusStyle {
  dot: string;
  pill: string;
  label: string;
}

const STATUS_STYLES: Record<JobStatus, StatusStyle> = {
  DRAFT: {
    dot: "bg-zinc-400 dark:bg-zinc-500",
    pill: "border-zinc-300 bg-zinc-100 text-zinc-700 dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-400",
    label: "Draft",
  },
  PLANNING: {
    dot: "bg-sky-500 dark:bg-sky-400",
    pill: "border-sky-200 bg-sky-50 text-sky-800 dark:border-zinc-800 dark:bg-zinc-900/80 dark:text-zinc-200",
    label: "Planning",
  },
  AWAITING_PLAN_APPROVAL: {
    dot: "bg-amber-500 dark:bg-amber-400",
    pill: "border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300",
    label: "Awaiting Approval",
  },
  IMPLEMENTING: {
    dot: "bg-emerald-500 dark:bg-emerald-400 animate-pulse",
    pill: "border-emerald-300 bg-emerald-50 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300",
    label: "Implementing",
  },
  VERIFYING: {
    dot: "bg-sky-500 dark:bg-sky-400 animate-pulse",
    pill: "border-sky-300 bg-sky-50 text-sky-800 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200",
    label: "Verifying",
  },
  REVIEWING: {
    dot: "bg-zinc-500 dark:bg-zinc-300",
    pill: "border-zinc-300 bg-zinc-100 text-zinc-800 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200",
    label: "Reviewing",
  },
  READY_FOR_PR: {
    dot: "bg-emerald-500 dark:bg-emerald-400",
    pill: "border-emerald-300 bg-emerald-50 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300",
    label: "Ready to Merge",
  },
  PAUSED_QUOTA: {
    dot: "bg-amber-500 dark:bg-amber-400",
    pill: "border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300",
    label: "Paused (Quota)",
  },
  PAUSED_MANUAL: {
    dot: "bg-amber-500 dark:bg-amber-400",
    pill: "border-zinc-300 bg-zinc-100 text-zinc-700 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300",
    label: "Paused",
  },
  BLOCKED_POLICY: {
    dot: "bg-rose-500 dark:bg-rose-400",
    pill: "border-rose-300 bg-rose-50 text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300",
    label: "Blocked",
  },
  FAILED: {
    dot: "bg-rose-500 dark:bg-rose-400",
    pill: "border-rose-300 bg-rose-50 text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300",
    label: "Failed",
  },
  COMPLETED: {
    dot: "bg-emerald-500 dark:bg-emerald-400",
    pill: "border-emerald-300 bg-emerald-50 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300",
    label: "Completed",
  },
};

export function StatusBadge({
  status,
  planApproved = false,
}: {
  status: JobStatus;
  planApproved?: boolean;
}) {
  if (status === "AWAITING_PLAN_APPROVAL" && planApproved) {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-md border border-emerald-300 bg-emerald-50 px-2 py-0.5 text-[11px] font-medium tracking-tight text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
        <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 dark:bg-emerald-400" />
        Plan Approved
      </span>
    );
  }
  const style = STATUS_STYLES[status] ?? {
    dot: "bg-zinc-400",
    pill: "border-zinc-300 bg-zinc-100 text-zinc-700 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-300",
    label: status,
  };
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[11px] font-medium tracking-tight ${style.pill}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${style.dot}`} />
      {style.label}
    </span>
  );
}
