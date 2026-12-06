import { DiffModeEnum, DiffView } from "@git-diff-view/react";
import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, GitDiff } from "@phosphor-icons/react";
import { fetchJobDiff } from "../api";

interface FilePatch {
  fileName: string;
  fileLang: string;
  patch: string;
}

function inferLang(fileName: string): string {
  const ext = fileName.split(".").pop()?.toLowerCase() ?? "";
  const map: Record<string, string> = {
    ts: "typescript",
    tsx: "typescript",
    js: "javascript",
    jsx: "javascript",
    py: "python",
    rs: "rust",
    md: "markdown",
    json: "json",
    toml: "toml",
    sql: "sql",
    css: "css",
    html: "html",
    sh: "bash",
  };
  return map[ext] ?? "plaintext";
}

function splitGitDiff(rawDiff: string): FilePatch[] {
  if (!rawDiff.trim()) return [];
  const chunks = rawDiff.split(/^diff --git /m).filter((c) => c.trim().length > 0);
  return chunks.map((chunk) => {
    const full = `diff --git ${chunk}`;
    const firstLine = chunk.split("\n")[0] ?? "";
    const match = firstLine.match(/a\/(.+?) b\/(.+)$/);
    const fileName = match ? match[2] : "patch";
    return {
      fileName,
      fileLang: inferLang(fileName),
      patch: full,
    };
  });
}

interface DiffViewPageProps {
  jobId: string;
  offline: boolean;
  theme?: "dark" | "light";
  onBack: () => void;
}

export function DiffViewPage({
  jobId,
  offline,
  theme = "dark",
  onBack,
}: DiffViewPageProps) {
  const [diffText, setDiffText] = useState("");
  const [snapshotSha, setSnapshotSha] = useState<string | null>(null);
  const [mode, setMode] = useState<DiffModeEnum>(() =>
    typeof window !== "undefined" && window.innerWidth < 768
      ? DiffModeEnum.Unified
      : DiffModeEnum.Split,
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (offline) {
      setLoading(false);
      setError("Diff view requires connection to runner.");
      return;
    }
    setLoading(true);
    fetchJobDiff(jobId)
      .then((res) => {
        setDiffText(res.diff);
        setSnapshotSha(res.current_snapshot_sha);
        setError(null);
      })
      .catch((err) => {
        setError(err instanceof Error ? err.message : "Failed to load diff");
      })
      .finally(() => setLoading(false));
  }, [jobId, offline]);

  const files = useMemo(() => splitGitDiff(diffText), [diffText]);

  return (
    <div className="h-full overflow-y-auto bg-zinc-50 p-4 sm:p-6 dark:bg-zinc-950">
      <div className="mx-auto max-w-6xl space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 pb-3 dark:border-zinc-800/80">
          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={onBack}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs text-zinc-700 transition-colors hover:border-zinc-300 hover:text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-300 dark:hover:border-zinc-700 dark:hover:text-zinc-100"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Back to Chat
            </button>
            <div className="flex items-center gap-1.5 text-xs text-zinc-500 dark:text-zinc-400">
              <GitDiff className="h-4 w-4 text-emerald-500 dark:text-emerald-400" />
              <span className="font-mono text-zinc-900 dark:text-zinc-200">{jobId}</span>
            </div>
            {snapshotSha && (
              <span className="rounded border border-zinc-200 bg-white px-1.5 py-0.5 font-mono text-[11px] text-zinc-600 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-400">
                {snapshotSha.slice(0, 12)}
              </span>
            )}
          </div>

          <div className="flex gap-1 rounded-lg border border-zinc-200 bg-white p-0.5 text-xs dark:border-zinc-800 dark:bg-zinc-900/70">
            <button
              type="button"
              onClick={() => setMode(DiffModeEnum.Unified)}
              className={`rounded-md px-2.5 py-1 transition-colors ${
                mode === DiffModeEnum.Unified
                  ? "bg-emerald-500 font-medium text-zinc-950"
                  : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-200"
              }`}
            >
              Unified
            </button>
            <button
              type="button"
              onClick={() => setMode(DiffModeEnum.Split)}
              className={`rounded-md px-2.5 py-1 transition-colors ${
                mode === DiffModeEnum.Split
                  ? "bg-emerald-500 font-medium text-zinc-950"
                  : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-200"
              }`}
            >
              Split
            </button>
          </div>
        </div>

        {error && (
          <div className="rounded-lg border border-rose-300 bg-rose-50 px-3 py-2.5 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
            {error}
          </div>
        )}

        {loading ? (
          <div className="space-y-3">
            <div className="h-10 animate-pulse rounded-lg bg-zinc-200 dark:bg-zinc-900" />
            <div className="h-40 animate-pulse rounded-xl bg-zinc-200 dark:bg-zinc-900" />
          </div>
        ) : files.length === 0 ? (
          <div className="rounded-xl border border-dashed border-zinc-300 p-10 text-center text-xs text-zinc-500 dark:border-zinc-800">
            No uncommitted or worktree changes to diff.
          </div>
        ) : (
          <div className="space-y-4">
            {files.map((file) => (
              <div
                key={file.fileName}
                className="overflow-hidden rounded-xl border border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-900/50"
              >
                <div className="border-b border-zinc-200 bg-zinc-50 px-3.5 py-2 font-mono text-xs text-zinc-700 dark:border-zinc-800 dark:bg-zinc-950/90 dark:text-zinc-300">
                  {file.fileName}
                </div>
                <div className="overflow-x-auto text-xs">
                  <DiffView
                    data={{
                      oldFile: { fileName: file.fileName, fileLang: file.fileLang },
                      newFile: { fileName: file.fileName, fileLang: file.fileLang },
                      hunks: [file.patch],
                    }}
                    diffViewMode={mode}
                    diffViewTheme={theme}
                    diffViewWrap={true}
                    diffViewHighlight={true}
                  />
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
