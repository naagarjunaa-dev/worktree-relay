import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  Camera,
  CheckCircle,
  Code,
  FileText,
  GitBranch,
  GitDiff,
  GitMerge,
  Lightning,
  PaperPlaneTilt,
  Play,
  ShieldCheck,
  Sparkle,
  StopCircle,
  TerminalWindow,
  UsersThree,
  Warning,
  X,
} from "@phosphor-icons/react";
import {
  continueThreadWorkflow,
  fetchEvidence,
  fetchHandoff,
  fetchThreadDetail,
  mergeThread,
  runJobChecks,
  sendThreadMessage,
  stopJob,
  updateThreadSettings,
} from "../api";
import {
  OwnershipSignoffPanel,
  ScreenshotsReviewPanel,
} from "../components/Phase3Panels";
import { StatusBadge } from "../components/StatusBadge";
import { WorkflowProgressBar } from "../components/WorkflowEditor";
import type {
  ProjectSummary,
  ProviderEntry,
  ThreadDetailResponse,
} from "../types";

type InspectorDrawer =
  | "none"
  | "checks"
  | "attempts"
  | "screenshots"
  | "ownership"
  | "artifacts";

export function ChatWorkspace({
  project,
  threadId,
  providers,
  offline,
  onOpenDiff,
  onOpenWorkflowEditor,
  onThreadUpdated,
}: {
  project: ProjectSummary;
  threadId: string;
  providers: ProviderEntry[];
  offline: boolean;
  onOpenDiff: (jobId: string) => void;
  onOpenWorkflowEditor: () => void;
  onThreadUpdated?: (detail: ThreadDetailResponse) => void;
}) {
  const [detail, setDetail] = useState<ThreadDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [cached, setCached] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [prompt, setPrompt] = useState("");
  const [sending, setSending] = useState(false);
  const [suggestBugfix, setSuggestBugfix] = useState(false);
  const [merging, setMerging] = useState(false);

  const [drawer, setDrawer] = useState<InspectorDrawer>("none");
  const [handoffText, setHandoffText] = useState<string | null>(null);
  const [evidenceText, setEvidenceText] = useState<string | null>(null);
  const [artifactLoading, setArtifactLoading] = useState(false);

  const loadDetail = useCallback(async () => {
    setError(null);
    try {
      const res = await fetchThreadDetail(threadId);
      setDetail(res.data);
      setCached(res.cached);
      onThreadUpdated?.(res.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [threadId, onThreadUpdated]);

  useEffect(() => {
    setLoading(true);
    setHandoffText(null);
    setEvidenceText(null);
    setSuggestBugfix(false);
    setNotice(null);
    void loadDetail();
  }, [loadDetail]);

  const thread = detail?.thread ?? null;
  const job = detail?.job ?? null;
  const workflows = detail?.workflows ?? null;

  const activeWorkflow = useMemo(() => {
    if (!thread?.workflow_name || !workflows) return null;
    return workflows.workflows[thread.workflow_name] ?? null;
  }, [thread?.workflow_name, workflows]);

  const selectedRuntime = thread?.preferred_runtime ?? "";
  const availableModels = useMemo(() => {
    if (!selectedRuntime) return [];
    const entry = providers.find((p) => p.runtime_id === selectedRuntime);
    return entry?.models ?? [];
  }, [providers, selectedRuntime]);

  const attemptById = useMemo(() => {
    const map = new Map<string, ThreadDetailResponse["attempts"][number]>();
    for (const a of detail?.attempts ?? []) {
      map.set(a.attempt_id, a);
    }
    return map;
  }, [detail?.attempts]);

  async function handleWorkflowChange(nextValue: string) {
    if (!thread || offline) return;
    setError(null);
    try {
      const updated =
        nextValue === "__direct__"
          ? await updateThreadSettings(thread.thread_id, { clear_workflow: true })
          : await updateThreadSettings(thread.thread_id, { workflow_name: nextValue });
      setDetail((prev) => (prev ? { ...prev, thread: updated } : prev));
      setSuggestBugfix(false);
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleRuntimeChange(nextRuntime: string) {
    if (!thread || offline) return;
    setError(null);
    try {
      const updated = await updateThreadSettings(thread.thread_id, {
        preferred_runtime: nextRuntime || "",
        preferred_model: "",
      });
      setDetail((prev) => (prev ? { ...prev, thread: updated } : prev));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleModelChange(nextModel: string) {
    if (!thread || offline) return;
    setError(null);
    try {
      const updated = await updateThreadSettings(thread.thread_id, {
        preferred_model: nextModel || "",
      });
      setDetail((prev) => (prev ? { ...prev, thread: updated } : prev));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleSend(e?: FormEvent) {
    if (e) e.preventDefault();
    if (!thread || !job || offline || !prompt.trim() || sending) return;
    setSending(true);
    setError(null);
    setNotice(null);
    try {
      const res = await sendThreadMessage(thread.thread_id, {
        prompt: prompt.trim(),
        expected_state_version: job.state_version,
        runtime_override: thread.preferred_runtime || undefined,
        model_override: thread.preferred_model || undefined,
        account_override: thread.preferred_account || undefined,
      });
      setPrompt("");
      setSuggestBugfix(res.suggest_bugfix_workflow);
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSending(false);
    }
  }

  async function handleApproveAndContinue() {
    if (!thread || !job || offline || sending) return;
    setSending(true);
    setError(null);
    try {
      await continueThreadWorkflow(thread.thread_id, {
        expected_state_version: job.state_version,
        approve_active_plan: true,
      });
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSending(false);
    }
  }

  async function handleRunChecks() {
    if (!job || offline || sending) return;
    setSending(true);
    setError(null);
    try {
      await runJobChecks(job.job_id, job.state_version);
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSending(false);
    }
  }

  async function handleStop() {
    if (!job || offline) return;
    setError(null);
    try {
      await stopJob(job.job_id, job.state_version);
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleMerge(allowWithoutChecks = false) {
    if (!thread || offline || merging) return;
    setMerging(true);
    setError(null);
    setNotice(null);
    try {
      const res = await mergeThread(thread.thread_id, {
        target_branch: project.current_branch ?? "main",
        allow_without_checks: allowWithoutChecks,
      });
      setNotice(
        `Merged ${res.merge.worktree_branch} into ${res.merge.target_branch} (${res.merge.merged_commit.slice(0, 7)})`,
      );
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setMerging(false);
    }
  }

  async function openArtifactsDrawer() {
    if (!job) return;
    setDrawer((prev) => (prev === "artifacts" ? "none" : "artifacts"));
    if (handoffText !== null || evidenceText !== null || offline) return;
    setArtifactLoading(true);
    try {
      const [h, ev] = await Promise.all([
        fetchHandoff(job.job_id).catch(() => "No HANDOFF.md generated yet."),
        fetchEvidence(job.job_id).catch(() => "No PR_EVIDENCE generated yet."),
      ]);
      setHandoffText(h);
      setEvidenceText(ev);
    } finally {
      setArtifactLoading(false);
    }
  }

  if (loading && !detail) {
    return (
      <div className="flex h-full flex-col justify-between bg-zinc-50 p-6 dark:bg-zinc-950">
        <div className="space-y-3">
          <div className="h-6 w-56 animate-pulse rounded bg-zinc-200 dark:bg-zinc-900" />
          <div className="h-9 w-full animate-pulse rounded-lg bg-zinc-200 dark:bg-zinc-900" />
        </div>
        <div className="space-y-3">
          <div className="h-16 w-3/4 animate-pulse rounded-xl bg-zinc-200 dark:bg-zinc-900" />
          <div className="ml-auto h-12 w-2/3 animate-pulse rounded-xl bg-zinc-200 dark:bg-zinc-900" />
        </div>
        <div className="h-24 w-full animate-pulse rounded-xl bg-zinc-200 dark:bg-zinc-900" />
      </div>
    );
  }

  if (!detail || !thread || !job) {
    return (
      <div className="p-6 text-sm text-rose-600 dark:text-rose-400">
        {error ?? "Could not load chat thread."}
      </div>
    );
  }

  const awaitingApproval =
    job.status === "AWAITING_PLAN_APPROVAL" && !job.plan_approved;
  const hasBugfixWorkflow = Boolean(workflows?.workflows?.bugfix);
  const canSuggestBugfix =
    suggestBugfix && thread.workflow_name !== "bugfix" && !offline;

  return (
    <div className="flex h-full min-h-0 flex-col bg-zinc-50 dark:bg-zinc-950">
      {/* Top Thread Header */}
      <header className="shrink-0 space-y-2.5 border-b border-zinc-200 bg-white px-4 py-3 dark:border-zinc-800/80 dark:bg-zinc-950">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2.5">
            <h2 className="truncate text-sm font-medium tracking-tight text-zinc-900 dark:text-zinc-100">
              {thread.title}
            </h2>
            <StatusBadge status={job.status} planApproved={job.plan_approved} />
            {detail.current_snapshot_sha && (
              <span className="hidden rounded border border-zinc-200 bg-zinc-100 px-1.5 py-0.5 font-mono text-[10px] text-zinc-600 sm:inline dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-400">
                {detail.current_snapshot_sha.slice(0, 8)}
              </span>
            )}
            {cached && (
              <span className="rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300">
                Cached Read-Only
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => onOpenDiff(job.job_id)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-zinc-50 px-2.5 py-1 text-xs text-zinc-700 transition-colors hover:border-zinc-300 hover:text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-300 dark:hover:border-zinc-700 dark:hover:text-zinc-100"
            >
              <GitDiff className="h-3.5 w-3.5" />
              Diff
            </button>

            {job.locked_by_attempt_id && (
              <button
                type="button"
                disabled={offline}
                onClick={handleStop}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-300 bg-rose-50 px-2.5 py-1 text-xs text-rose-700 hover:bg-rose-100 disabled:opacity-40 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300 dark:hover:bg-rose-500/20"
              >
                <StopCircle className="h-3.5 w-3.5" />
                Stop
              </button>
            )}

            <button
              type="button"
              disabled={offline || merging || job.status === "COMPLETED"}
              onClick={() => handleMerge(thread.workflow_name === null)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-700 transition-colors hover:bg-emerald-500/20 disabled:opacity-40 dark:text-emerald-300"
            >
              <GitMerge className="h-3.5 w-3.5" />
              {merging
                ? "Merging..."
                : job.status === "COMPLETED"
                  ? "Merged"
                  : `Merge to ${project.current_branch ?? "main"}`}
            </button>
          </div>
        </div>

        {/* Live BPMN Progress Strip */}
        <WorkflowProgressBar
          workflow={activeWorkflow}
          activeNodeId={thread.active_node_id}
          onEditWorkflow={onOpenWorkflowEditor}
        />

        {/* Compact Secondary Inspector Toggles */}
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-500">
          <div className="flex items-center gap-3 font-mono">
            <span className="truncate">{job.worktree_path}</span>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() =>
                setDrawer((d) => (d === "checks" ? "none" : "checks"))
              }
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 transition-colors ${
                drawer === "checks"
                  ? "bg-zinc-200 text-zinc-900 dark:bg-zinc-800 dark:text-zinc-100"
                  : "hover:bg-zinc-100 hover:text-zinc-800 dark:hover:bg-zinc-900 dark:hover:text-zinc-300"
              }`}
            >
              <TerminalWindow className="h-3 w-3" />
              Checks ({detail.check_results.length})
            </button>
            <button
              type="button"
              onClick={() =>
                setDrawer((d) => (d === "attempts" ? "none" : "attempts"))
              }
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 transition-colors ${
                drawer === "attempts"
                  ? "bg-zinc-200 text-zinc-900 dark:bg-zinc-800 dark:text-zinc-100"
                  : "hover:bg-zinc-100 hover:text-zinc-800 dark:hover:bg-zinc-900 dark:hover:text-zinc-300"
              }`}
            >
              <Code className="h-3 w-3" />
              Attempts ({detail.attempts.length})
            </button>
            <button
              type="button"
              onClick={() =>
                setDrawer((d) => (d === "screenshots" ? "none" : "screenshots"))
              }
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 transition-colors ${
                drawer === "screenshots"
                  ? "bg-zinc-200 text-zinc-900 dark:bg-zinc-800 dark:text-zinc-100"
                  : "hover:bg-zinc-100 hover:text-zinc-800 dark:hover:bg-zinc-900 dark:hover:text-zinc-300"
              }`}
            >
              <Camera className="h-3 w-3" />
              Screenshots ({detail.screenshots?.length ?? 0})
            </button>
            <button
              type="button"
              onClick={() =>
                setDrawer((d) => (d === "ownership" ? "none" : "ownership"))
              }
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 transition-colors ${
                drawer === "ownership"
                  ? "bg-zinc-200 text-zinc-900 dark:bg-zinc-800 dark:text-zinc-100"
                  : detail.ownership?.signoff_required && !detail.ownership.satisfied
                    ? "text-amber-600 hover:bg-amber-50 dark:text-amber-400 dark:hover:bg-amber-500/10"
                    : "hover:bg-zinc-100 hover:text-zinc-800 dark:hover:bg-zinc-900 dark:hover:text-zinc-300"
              }`}
            >
              <UsersThree className="h-3 w-3" />
              Ownership
              {detail.ownership?.signoff_required && !detail.ownership.satisfied ? " !" : ""}
            </button>
            <button
              type="button"
              onClick={openArtifactsDrawer}
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 transition-colors ${
                drawer === "artifacts"
                  ? "bg-zinc-200 text-zinc-900 dark:bg-zinc-800 dark:text-zinc-100"
                  : "hover:bg-zinc-100 hover:text-zinc-800 dark:hover:bg-zinc-900 dark:hover:text-zinc-300"
              }`}
            >
              <FileText className="h-3 w-3" />
              Handoff &amp; Evidence
            </button>
          </div>
        </div>
      </header>

      {/* Optional Collapsible Inspector Drawer */}
      {drawer !== "none" && (
        <div className="max-h-96 shrink-0 overflow-y-auto border-b border-zinc-200 bg-zinc-100/70 px-4 py-3 text-xs dark:border-zinc-800/80 dark:bg-zinc-900/40">
          {drawer === "checks" && (
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-medium text-zinc-800 dark:text-zinc-300">
                  Snapshot-Bound Verification Checks
                </span>
                <button
                  type="button"
                  disabled={offline || sending}
                  onClick={handleRunChecks}
                  className="inline-flex items-center gap-1 rounded border border-zinc-300 bg-white px-2 py-0.5 text-[11px] text-zinc-800 hover:border-zinc-400 disabled:opacity-40 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:border-zinc-600"
                >
                  <Play className="h-3 w-3 text-emerald-500 dark:text-emerald-400" />
                  Run Checks
                </button>
              </div>
              {detail.check_results.length === 0 ? (
                <p className="text-zinc-500">No checks executed on this thread yet.</p>
              ) : (
                <div className="space-y-1.5">
                  {detail.check_results.map((chk) => (
                    <div
                      key={chk.check_id}
                      className="flex items-center justify-between rounded border border-zinc-200 bg-white px-2.5 py-1.5 dark:border-zinc-800 dark:bg-zinc-950/80"
                    >
                      <div className="flex items-center gap-2 font-mono text-[11px]">
                        <span
                          className={`h-1.5 w-1.5 rounded-full ${
                            chk.passed ? "bg-emerald-500" : "bg-rose-500"
                          }`}
                        />
                        <span className="text-zinc-800 dark:text-zinc-200">{chk.command}</span>
                      </div>
                      <span className="font-mono text-[10px] text-zinc-500">
                        exit {chk.exit_code} · {chk.snapshot_sha.slice(0, 7)}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {drawer === "attempts" && (
            <div className="space-y-1.5">
              <div className="font-medium text-zinc-800 dark:text-zinc-300">
                CLI Execution Attempts
              </div>
              {detail.attempts.length === 0 ? (
                <p className="text-zinc-500">No CLI attempts yet.</p>
              ) : (
                detail.attempts.map((a) => (
                  <div
                    key={a.attempt_id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded border border-zinc-200 bg-white px-2.5 py-1.5 font-mono text-[11px] dark:border-zinc-800 dark:bg-zinc-950/80"
                  >
                    <div className="flex items-center gap-2">
                      <span className="text-emerald-600 dark:text-emerald-400">{a.stage}</span>
                      <span className="text-zinc-800 dark:text-zinc-300">
                        {a.runtime_id}/{a.model_id}
                      </span>
                      <span className="text-zinc-500">({a.billing_mode})</span>
                    </div>
                    <span className="text-zinc-500">
                      {a.exit_reason ?? "running"} · {a.start_snapshot_sha.slice(0, 7)}
                    </span>
                  </div>
                ))
              )}
            </div>
          )}

          {drawer === "screenshots" && (
            <ScreenshotsReviewPanel
              jobId={job.job_id}
              screenshots={detail.screenshots ?? []}
              offline={offline}
              onUpdated={loadDetail}
            />
          )}

          {drawer === "ownership" && (
            <OwnershipSignoffPanel
              jobId={job.job_id}
              ownership={detail.ownership}
              offline={offline}
              onSignedOff={loadDetail}
            />
          )}

          {drawer === "artifacts" && (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {artifactLoading ? (
                <div className="text-zinc-500">Loading artifacts...</div>
              ) : (
                <>
                  <div>
                    <div className="mb-1 font-medium text-zinc-800 dark:text-zinc-300">
                      HANDOFF.md
                    </div>
                    <pre className="max-h-36 overflow-auto rounded border border-zinc-200 bg-white p-2 font-mono text-[11px] whitespace-pre-wrap text-zinc-700 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-300">
                      {handoffText}
                    </pre>
                  </div>
                  <div>
                    <div className="mb-1 font-medium text-zinc-800 dark:text-zinc-300">
                      PR_EVIDENCE_{job.job_id}.md
                    </div>
                    <pre className="max-h-36 overflow-auto rounded border border-zinc-200 bg-white p-2 font-mono text-[11px] whitespace-pre-wrap text-zinc-700 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-300">
                      {evidenceText}
                    </pre>
                  </div>
                </>
              )}
            </div>
          )}
        </div>
      )}

      {/* Alerts */}
      {(error || notice) && (
        <div className="shrink-0 space-y-1.5 px-4 pt-2.5">
          {error && (
            <div className="flex items-center justify-between gap-2 rounded-lg border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
              <span>{error}</span>
              {error.toLowerCase().includes("check") && (
                <button
                  type="button"
                  onClick={() => handleMerge(true)}
                  className="shrink-0 rounded border border-rose-400/50 px-2 py-0.5 text-[11px] font-medium text-rose-800 hover:bg-rose-100 dark:text-rose-200 dark:hover:bg-rose-500/20"
                >
                  Force Merge Without Checks
                </button>
              )}
            </div>
          )}
          {notice && (
            <div className="flex items-center gap-2 rounded-lg border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
              <CheckCircle className="h-4 w-4 shrink-0" weight="fill" />
              <span>{notice}</span>
            </div>
          )}
        </div>
      )}

      {/* Message Stream */}
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-5">
        <div className="mx-auto max-w-3xl space-y-4">
          {detail.messages.length === 0 ? (
            <div className="rounded-xl border border-zinc-200 bg-white p-6 text-center dark:border-zinc-800/80 dark:bg-zinc-900/30">
              <Sparkle className="mx-auto h-6 w-6 text-emerald-500 dark:text-emerald-400" weight="duotone" />
              <h3 className="mt-2.5 text-sm font-medium text-zinc-900 dark:text-zinc-200">
                Start building in {project.name}
              </h3>
              <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-zinc-500">
                Send a task below. Worktree Relay runs inside an isolated Git
                worktree, auto-selects relevant{" "}
                <code className="text-zinc-700 dark:text-zinc-300">SKILL.md</code> guidelines,
                and executes your selected workflow or Direct CLI mode.
              </p>
            </div>
          ) : (
            detail.messages.map((msg) => {
              const attempt = msg.attempt_id
                ? attemptById.get(msg.attempt_id)
                : undefined;

              if (msg.role === "user") {
                return (
                  <div key={msg.message_id} className="flex justify-end">
                    <div className="max-w-[85%] rounded-xl border border-zinc-200 bg-white px-4 py-2.5 text-sm leading-relaxed text-zinc-900 shadow-xs dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100">
                      <div className="whitespace-pre-wrap">{msg.content_md}</div>
                    </div>
                  </div>
                );
              }

              return (
                <div
                  key={msg.message_id}
                  className={`rounded-xl border px-4 py-3 text-sm leading-relaxed ${
                    msg.role === "system"
                      ? "border-zinc-200 bg-zinc-100/70 text-zinc-700 dark:border-zinc-800/70 dark:bg-zinc-900/30 dark:text-zinc-300"
                      : "border-zinc-200 bg-white text-zinc-800 dark:border-zinc-800/80 dark:bg-zinc-900/60 dark:text-zinc-200"
                  }`}
                >
                  <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-500">
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-zinc-800 dark:text-zinc-300">
                        {msg.role === "system" ? "Workflow Gate" : "Assistant"}
                      </span>
                      {attempt && (
                        <span className="rounded border border-zinc-200 bg-zinc-50 px-1.5 py-0.5 font-mono text-[10px] text-zinc-600 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-400">
                          {attempt.runtime_id}/{attempt.model_id}
                        </span>
                      )}
                      {msg.node_id && (
                        <span className="rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-[10px] text-zinc-600 dark:bg-zinc-800/70 dark:text-zinc-400">
                          {msg.node_id}
                        </span>
                      )}
                    </div>
                    {msg.snapshot_sha && (
                      <span className="font-mono text-[10px] text-zinc-500">
                        snap {msg.snapshot_sha.slice(0, 7)}
                      </span>
                    )}
                  </div>

                  <div className="whitespace-pre-wrap text-[13px] leading-relaxed">
                    {msg.content_md}
                  </div>

                  {msg.matched_skills.length > 0 && (
                    <div className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-zinc-200 pt-2 dark:border-zinc-800/70">
                      <span className="text-[10px] font-medium uppercase tracking-wider text-zinc-500">
                        Skills Applied:
                      </span>
                      {msg.matched_skills.map((skill) => (
                        <span
                          key={`${skill.name}-${skill.sha256}`}
                          title={`SHA-256: ${skill.sha256}`}
                          className="inline-flex items-center gap-1 rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] text-emerald-700 dark:text-emerald-300"
                        >
                          <Lightning className="h-2.5 w-2.5" weight="fill" />
                          {skill.name}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Inline Action Banners + Sticky Composer */}
      <div className="shrink-0 border-t border-zinc-200 bg-white/95 px-4 py-3 dark:border-zinc-800/80 dark:bg-zinc-950/95">
        <div className="mx-auto max-w-3xl space-y-2.5">
          {awaitingApproval && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-2.5 dark:border-amber-500/35 dark:bg-amber-500/10">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5 text-xs font-medium text-amber-800 dark:text-amber-300">
                  <ShieldCheck className="h-4 w-4 shrink-0" weight="duotone" />
                  <span>
                    Plan Revision v{detail.active_plan_revision?.version_num ?? 1}{" "}
                    Awaiting Approval
                  </span>
                </div>
                {detail.active_plan_revision?.content_md && (
                  <p className="mt-0.5 line-clamp-2 text-[11px] text-amber-900/80 dark:text-amber-100/80">
                    {detail.active_plan_revision.content_md}
                  </p>
                )}
              </div>
              <button
                type="button"
                disabled={offline || sending}
                onClick={handleApproveAndContinue}
                className="shrink-0 rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-medium text-zinc-950 transition-colors hover:bg-emerald-400 disabled:opacity-40"
              >
                {sending ? "Continuing..." : "Approve & Continue"}
              </button>
            </div>
          )}

          {canSuggestBugfix && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-zinc-300 bg-zinc-50 px-3 py-2 text-xs dark:border-zinc-700 dark:bg-zinc-900/90">
              <div className="flex items-center gap-2 text-zinc-700 dark:text-zinc-300">
                <Warning className="h-4 w-4 shrink-0 text-amber-500 dark:text-amber-400" />
                <span>
                  This looks like a bug fix. Switch workflows for faster turnaround?
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                {hasBugfixWorkflow && (
                  <button
                    type="button"
                    onClick={() => handleWorkflowChange("bugfix")}
                    className="rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-medium text-emerald-700 hover:bg-emerald-500/25 dark:text-emerald-300"
                  >
                    Use Bugfix Workflow
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => handleWorkflowChange("__direct__")}
                  className="rounded-md border border-zinc-300 bg-white px-2.5 py-1 text-[11px] text-zinc-800 hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700"
                >
                  Direct (No Workflow)
                </button>
                <button
                  type="button"
                  onClick={() => setSuggestBugfix(false)}
                  aria-label="Dismiss suggestion"
                  className="p-1 text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-300"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          )}

          <form
            onSubmit={handleSend}
            className="rounded-xl border border-zinc-200 bg-zinc-50 p-2.5 focus-within:border-zinc-400 dark:border-zinc-800 dark:bg-zinc-900/50 dark:focus-within:border-zinc-700"
          >
            {/* Composer Mode / Runtime Toolbar */}
            <div className="mb-2 flex flex-wrap items-center gap-2 border-b border-zinc-200 pb-2 text-xs dark:border-zinc-800/70">
              <label className="flex items-center gap-1.5 text-[11px] text-zinc-600 dark:text-zinc-400">
                <GitBranch className="h-3.5 w-3.5 text-emerald-500 dark:text-emerald-400" />
                <span>Workflow:</span>
                <select
                  aria-label="Workflow Mode"
                  disabled={offline}
                  value={thread.workflow_name ?? "__direct__"}
                  onChange={(e) => handleWorkflowChange(e.target.value)}
                  className="rounded-md border border-zinc-200 bg-white px-2 py-1 text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-200"
                >
                  <option value="__direct__">Direct (No Workflow)</option>
                  {workflows &&
                    Object.entries(workflows.workflows).map(([key, wf]) => (
                      <option key={key} value={key}>
                        {wf.name || key}
                      </option>
                    ))}
                </select>
              </label>

              <select
                aria-label="CLI Runtime"
                disabled={offline}
                value={thread.preferred_runtime ?? ""}
                onChange={(e) => handleRuntimeChange(e.target.value)}
                className="rounded-md border border-zinc-200 bg-white px-2 py-1 text-xs text-zinc-800 focus:border-emerald-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-300"
              >
                <option value="">CLI: Auto (Workflow/Free)</option>
                {providers.map((p) => (
                  <option key={p.runtime_id} value={p.runtime_id}>
                    {p.runtime_id}
                  </option>
                ))}
              </select>

              {selectedRuntime && (
                <select
                  aria-label="Preferred Model"
                  disabled={offline}
                  value={thread.preferred_model ?? ""}
                  onChange={(e) => handleModelChange(e.target.value)}
                  className="rounded-md border border-zinc-200 bg-white px-2 py-1 text-xs text-zinc-800 focus:border-emerald-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-300"
                >
                  <option value="">Model: Default</option>
                  {availableModels.map((m) => (
                    <option key={m.model_id} value={m.model_id}>
                      {m.display_name}
                    </option>
                  ))}
                </select>
              )}

              <span className="ml-auto hidden items-center gap-1 font-mono text-[10px] text-zinc-500 sm:inline-flex">
                <Lightning className="h-3 w-3 text-emerald-500 dark:text-emerald-400" />
                Auto-skills active
              </span>
            </div>

            <div className="flex items-end gap-2">
              <textarea
                rows={2}
                disabled={offline || sending}
                placeholder={
                  offline
                    ? "Offline: read-only cached view"
                    : thread.workflow_name
                      ? `Describe what to build or fix in ${project.name}...`
                      : "Send a direct fix instruction in isolated worktree..."
                }
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    void handleSend();
                  }
                }}
                className="min-h-[44px] flex-1 resize-none bg-transparent px-1 py-1 text-sm text-zinc-900 placeholder-zinc-400 focus:outline-none disabled:opacity-50 dark:text-zinc-100 dark:placeholder-zinc-600"
              />
              <button
                type="submit"
                disabled={offline || sending || !prompt.trim()}
                aria-label="Send message"
                className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-2 text-xs font-medium text-zinc-950 transition-colors hover:bg-emerald-400 disabled:opacity-40"
              >
                <PaperPlaneTilt className="h-3.5 w-3.5" weight="fill" />
                {sending ? "Running..." : "Send"}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}
