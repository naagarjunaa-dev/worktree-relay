import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ChatCircleText,
  CheckCircle,
  FolderOpen,
  GearSix,
  GitBranch,
  GitDiff,
  Graph,
  LockKey,
  Moon,
  Plus,
  Sparkle,
  Sun,
  UserCheck,
  WifiHigh,
  WifiSlash,
  X,
} from "@phosphor-icons/react";
import {
  ApiError,
  approvePairRequest,
  completePairing,
  createProjectThread,
  fetchPendingPairRequests,
  fetchProjectThreads,
  fetchProjectWorkflows,
  fetchProjects,
  fetchProviders,
  pollDevicePairRequest,
  rejectPairRequest,
  requestDevicePairing,
  saveProjectWorkflows,
  setStoredToken,
} from "./api";
import { NewProjectModal } from "./components/NewProjectModal";
import { StatusBadge } from "./components/StatusBadge";
import { WorkflowEditor } from "./components/WorkflowEditor";
import { ChatWorkspace } from "./pages/ChatWorkspace";
import { DiffViewPage } from "./pages/DiffView";
import { Settings } from "./pages/Settings";
import type {
  ChatThreadSummary,
  InboundPairRequestInfo,
  ProjectSummary,
  ProviderEntry,
  ThreadDetailResponse,
  WorkflowCollection,
} from "./types";

type ActiveTab = "projects" | "chat" | "workflow" | "diff" | "settings";

const THEME_STORAGE_KEY = "worktree_relay_theme";

export function App() {
  const [theme, setTheme] = useState<"dark" | "light">(() => {
    const saved =
      typeof localStorage !== "undefined"
        ? localStorage.getItem(THEME_STORAGE_KEY)
        : null;
    return saved === "light" ? "light" : "dark";
  });

  const [projectsDir, setProjectsDir] = useState("/mnt/Data/projects");
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [selectedSlug, setSelectedSlug] = useState<string | null>(null);
  const [threads, setThreads] = useState<ChatThreadSummary[]>([]);
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [workflows, setWorkflows] = useState<WorkflowCollection | null>(null);
  const [providers, setProviders] = useState<ProviderEntry[]>([]);

  const [activeTab, setActiveTab] = useState<ActiveTab>("chat");
  const [diffJobId, setDiffJobId] = useState<string | null>(null);
  const [showNewProject, setShowNewProject] = useState(false);

  const [loadingProjects, setLoadingProjects] = useState(true);
  const [loadingThreads, setLoadingThreads] = useState(false);
  const [creatingThread, setCreatingThread] = useState(false);
  const [cachedData, setCachedData] = useState(false);
  const [browserOffline, setBrowserOffline] = useState(() =>
    typeof navigator !== "undefined" ? !navigator.onLine : false,
  );
  const [authRequired, setAuthRequired] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 1-Click Inbound Pairing State (Phone waiting for Laptop approval)
  const [requestName, setRequestName] = useState("Mobile Phone");
  const [waitingPair, setWaitingPair] = useState<{
    requestId: string;
    secret: string;
    sourceIp: string;
  } | null>(null);
  const [pairStatusMsg, setPairStatusMsg] = useState<string | null>(null);

  // Laptop Inbound Requests Banner
  const [inboundRequests, setInboundRequests] = useState<InboundPairRequestInfo[]>([]);

  const offline = browserOffline || cachedData;

  const selectedProject = useMemo(
    () => projects.find((p) => p.slug === selectedSlug) ?? null,
    [projects, selectedSlug],
  );

  const selectedThread = useMemo(
    () => threads.find((t) => t.thread_id === selectedThreadId) ?? null,
    [threads, selectedThreadId],
  );

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // Ignore storage quota issues.
    }
  }, [theme]);

  const toggleTheme = useCallback(() => {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  }, []);

  useEffect(() => {
    const onOnline = () => setBrowserOffline(false);
    const onOffline = () => setBrowserOffline(true);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, []);

  const loadProjectsList = useCallback(async () => {
    setLoadingProjects(true);
    setError(null);
    try {
      const res = await fetchProjects();
      setProjectsDir(res.projectsDir);
      setProjects(res.projects);
      setCachedData(res.cached);
      setAuthRequired(false);
      setSelectedSlug((prev) => {
        if (prev && res.projects.some((p) => p.slug === prev)) return prev;
        return res.projects[0]?.slug ?? null;
      });
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setAuthRequired(true);
      } else {
        setError(err instanceof Error ? err.message : "Failed to scan projects");
      }
    } finally {
      setLoadingProjects(false);
    }
  }, []);

  // Support 1-click pairing deep-link (`/?pair=wrp_pair_...`) and initial project scan
  useEffect(() => {
    const searchParams = new URLSearchParams(window.location.search);
    const pairFromQuery = searchParams.get("pair");
    if (pairFromQuery) {
      void completePairing(pairFromQuery)
        .then((res) => {
          setStoredToken(res.bearer_token);
          window.history.replaceState({}, "", "/");
          return loadProjectsList();
        })
        .catch((err) => {
          setError(err instanceof Error ? err.message : "Failed to redeem pairing link");
          void loadProjectsList();
        });
      return;
    }
    void loadProjectsList();
  }, [loadProjectsList]);

  // Phone: poll waiting inbound pair request until approved or rejected
  useEffect(() => {
    if (!waitingPair) return;
    let active = true;
    const timer = window.setInterval(() => {
      void pollDevicePairRequest(waitingPair.requestId, waitingPair.secret)
        .then((res) => {
          if (!active) return;
          if (res.status === "approved" && res.bearer_token) {
            setStoredToken(res.bearer_token);
            setWaitingPair(null);
            setPairStatusMsg(null);
            setAuthRequired(false);
            setActiveTab("chat");
            void loadProjectsList();
          } else if (res.status === "rejected") {
            setWaitingPair(null);
            setPairStatusMsg("Pairing request was rejected on the host.");
          }
        })
        .catch(() => {
          // Keep polling until expiry or explicit cancel.
        });
    }, 1500);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [waitingPair, loadProjectsList]);

  // Authenticated Host: lightly poll for pending mobile access requests
  useEffect(() => {
    if (authRequired || offline || loadingProjects) {
      setInboundRequests([]);
      return;
    }
    let active = true;
    const checkRequests = () => {
      void fetchPendingPairRequests()
        .then((reqs) => {
          if (active) setInboundRequests(reqs);
        })
        .catch(() => {
          // Non-control devices won't see inbound requests.
        });
    };
    checkRequests();
    const timer = window.setInterval(checkRequests, 4000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [authRequired, offline, loadingProjects]);

  useEffect(() => {
    if (!selectedProject) {
      setThreads([]);
      setSelectedThreadId(null);
      setWorkflows(null);
      return;
    }

    let cancelled = false;
    setLoadingThreads(true);

    void Promise.all([
      fetchProjectThreads(selectedProject.slug).catch(() => ({
        threads: [] as ChatThreadSummary[],
        cached: cachedData,
      })),
      fetchProjectWorkflows(selectedProject.slug).catch(() => null),
      fetchProviders(selectedProject.path).catch(() => null),
    ]).then(([threadsRes, wfRes, provRes]) => {
      if (cancelled) return;
      setThreads(threadsRes.threads);
      if (threadsRes.cached) setCachedData(true);
      setSelectedThreadId((prev) => {
        if (prev && threadsRes.threads.some((t) => t.thread_id === prev)) {
          return prev;
        }
        return threadsRes.threads[0]?.thread_id ?? null;
      });
      if (wfRes) setWorkflows(wfRes);
      if (provRes) setProviders(provRes.providers);
      setLoadingThreads(false);
    });

    return () => {
      cancelled = true;
    };
  }, [selectedProject, cachedData]);

  async function handleRequestAccess() {
    setError(null);
    setPairStatusMsg(null);
    try {
      const res = await requestDevicePairing(requestName.trim() || "Mobile Device");
      setWaitingPair({
        requestId: res.request_id,
        secret: res.request_secret,
        sourceIp: res.source_ip,
      });
      setPairStatusMsg(
        `Waiting for 1-click approval on your laptop (${res.source_ip})...`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to request access");
    }
  }

  async function handleApproveInbound(requestId: string, bindIp: boolean) {
    try {
      await approvePairRequest(requestId, bindIp);
      setInboundRequests((prev) => prev.filter((r) => r.request_id !== requestId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to approve device");
    }
  }

  async function handleRejectInbound(requestId: string) {
    try {
      await rejectPairRequest(requestId);
      setInboundRequests((prev) => prev.filter((r) => r.request_id !== requestId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reject device");
    }
  }

  async function handleCreateThread(workflowKey?: string | null) {
    if (!selectedProject || offline || creatingThread) return;
    setCreatingThread(true);
    setError(null);
    try {
      const wfName =
        workflowKey === undefined
          ? (workflows?.default_workflow ??
            selectedProject.workflow_names[0] ??
            "feature")
          : workflowKey;
      const title =
        wfName === null
          ? `Quick Fix (${threads.length + 1})`
          : `${wfName.charAt(0).toUpperCase() + wfName.slice(1)} Chat #${threads.length + 1}`;
      const res = await createProjectThread(selectedProject.slug, {
        title,
        workflow_name: wfName,
      });
      setThreads((prev) => [res.thread, ...prev]);
      setSelectedThreadId(res.thread.thread_id);
      setDiffJobId(res.job.job_id);
      setActiveTab("chat");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create thread");
    } finally {
      setCreatingThread(false);
    }
  }

  async function handleSaveWorkflows(updated: WorkflowCollection) {
    if (!selectedProject) return;
    const saved = await saveProjectWorkflows(selectedProject.slug, updated);
    setWorkflows(saved);
    setProjects((prev) =>
      prev.map((p) =>
        p.slug === selectedProject.slug
          ? { ...p, workflow_names: Object.keys(saved.workflows), has_workflows: true }
          : p,
      ),
    );
  }

  const handleThreadUpdated = useCallback((detail: ThreadDetailResponse) => {
    setThreads((prev) =>
      prev.map((t) =>
        t.thread_id === detail.thread.thread_id
          ? {
              ...detail.thread,
              job_status: detail.job.status,
              state_version: detail.job.state_version,
              plan_approved: detail.job.plan_approved,
            }
          : t,
      ),
    );
    setDiffJobId(detail.job.job_id);
  }, []);

  const currentDiffJobId = diffJobId ?? selectedThread?.job_id ?? null;

  function renderSidebarContent(isMobileSheet = false) {
    return (
      <div className="flex h-full flex-col bg-white dark:bg-zinc-950">
        {/* Projects Header */}
        <div className="flex items-center justify-between border-b border-zinc-200 px-3.5 py-2.5 dark:border-zinc-800/80">
          <div className="flex items-center gap-2">
            <FolderOpen
              className="h-4 w-4 text-emerald-500 dark:text-emerald-400"
              weight="duotone"
            />
            <span className="text-xs font-medium uppercase tracking-wider text-zinc-500 dark:text-zinc-400">
              Projects
            </span>
          </div>
          <button
            type="button"
            disabled={offline}
            onClick={() => setShowNewProject(true)}
            className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-zinc-50 px-2 py-1 text-[11px] font-medium text-zinc-800 hover:border-zinc-300 disabled:opacity-40 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:border-zinc-700"
          >
            <Plus className="h-3 w-3 text-emerald-500 dark:text-emerald-400" />
            New
          </button>
        </div>

        {/* Scanned Projects List */}
        <div className="max-h-56 overflow-y-auto border-b border-zinc-200 p-2 dark:border-zinc-800/80">
          {loadingProjects ? (
            <div className="space-y-1.5 p-1">
              <div className="h-9 animate-pulse rounded-lg bg-zinc-200 dark:bg-zinc-900" />
              <div className="h-9 animate-pulse rounded-lg bg-zinc-200 dark:bg-zinc-900" />
            </div>
          ) : projects.length === 0 ? (
            <div className="p-3 text-center text-xs text-zinc-500">
              No projects in <span className="font-mono">{projectsDir}</span>.
              Create one to get started.
            </div>
          ) : (
            <div className="space-y-1">
              {projects.map((p) => {
                const isSelected = p.slug === selectedSlug;
                return (
                  <button
                    key={p.slug}
                    type="button"
                    onClick={() => {
                      setSelectedSlug(p.slug);
                      if (isMobileSheet && activeTab === "projects") {
                        setActiveTab("chat");
                      }
                    }}
                    className={`w-full rounded-lg border px-2.5 py-2 text-left transition-colors ${
                      isSelected
                        ? "border-emerald-500/40 bg-emerald-50/70 text-zinc-900 dark:border-emerald-500/35 dark:bg-zinc-900 dark:text-zinc-100"
                        : "border-transparent text-zinc-600 hover:border-zinc-200 hover:bg-zinc-50 hover:text-zinc-900 dark:text-zinc-400 dark:hover:border-zinc-800 dark:hover:bg-zinc-900/50 dark:hover:text-zinc-200"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-xs font-medium">{p.name}</span>
                      {p.active_thread_count > 0 && (
                        <span className="rounded bg-zinc-200 px-1.5 py-0.5 font-mono text-[10px] text-zinc-700 dark:bg-zinc-800 dark:text-zinc-400">
                          {p.active_thread_count}
                        </span>
                      )}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-1">
                      {p.detected_stack.slice(0, 2).map((st) => (
                        <span
                          key={st}
                          className="rounded border border-zinc-200 bg-white px-1.5 py-0.5 font-mono text-[9px] text-zinc-600 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-400"
                        >
                          {st}
                        </span>
                      ))}
                      {p.current_branch && (
                        <span className="inline-flex items-center gap-0.5 font-mono text-[9px] text-zinc-500">
                          <GitBranch className="h-2.5 w-2.5" />
                          {p.current_branch}
                        </span>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Threads for Selected Project */}
        <div className="flex items-center justify-between border-b border-zinc-200 px-3.5 py-2.5 dark:border-zinc-800/80">
          <div className="flex items-center gap-2">
            <ChatCircleText className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
            <span className="text-xs font-medium uppercase tracking-wider text-zinc-500 dark:text-zinc-400">
              Chats
            </span>
          </div>
          {selectedProject && (
            <button
              type="button"
              disabled={offline || creatingThread}
              onClick={() => void handleCreateThread()}
              className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-zinc-50 px-2 py-1 text-[11px] font-medium text-zinc-800 hover:border-zinc-300 disabled:opacity-40 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:border-zinc-700"
            >
              <Plus className="h-3 w-3 text-emerald-500 dark:text-emerald-400" />
              New Chat
            </button>
          )}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto p-2">
          {loadingThreads ? (
            <div className="space-y-1.5 p-1">
              <div className="h-12 animate-pulse rounded-lg bg-zinc-200 dark:bg-zinc-900" />
              <div className="h-12 animate-pulse rounded-lg bg-zinc-200 dark:bg-zinc-900" />
            </div>
          ) : !selectedProject ? (
            <p className="p-3 text-xs text-zinc-500">Select a project above.</p>
          ) : threads.length === 0 ? (
            <div className="p-3 text-center text-xs text-zinc-500">
              No chats yet in {selectedProject.name}.
            </div>
          ) : (
            <div className="space-y-1">
              {threads.map((t) => {
                const active = t.thread_id === selectedThreadId;
                return (
                  <button
                    key={t.thread_id}
                    type="button"
                    onClick={() => {
                      setSelectedThreadId(t.thread_id);
                      setDiffJobId(t.job_id);
                      setActiveTab("chat");
                    }}
                    className={`w-full rounded-lg border px-2.5 py-2 text-left transition-colors ${
                      active
                        ? "border-zinc-300 bg-zinc-100 text-zinc-900 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
                        : "border-transparent text-zinc-600 hover:border-zinc-200 hover:bg-zinc-50 dark:text-zinc-400 dark:hover:border-zinc-800/80 dark:hover:bg-zinc-900/40"
                    }`}
                  >
                    <div className="truncate text-xs font-medium">{t.title}</div>
                    <div className="mt-1.5 flex items-center justify-between gap-1">
                      <span className="rounded border border-zinc-200 bg-white px-1.5 py-0.5 font-mono text-[9px] text-zinc-600 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-400">
                        {t.workflow_name ?? "direct"}
                      </span>
                      {t.job_status && (
                        <StatusBadge
                          status={t.job_status}
                          planApproved={t.plan_approved}
                        />
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-screen flex-col bg-zinc-50 text-zinc-900 dark:bg-zinc-950 dark:text-zinc-100">
      {/* Top App Bar */}
      <header className="flex h-12 shrink-0 items-center justify-between border-b border-zinc-200 bg-white px-4 dark:border-zinc-800/80 dark:bg-zinc-950">
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-2">
            <span className="flex h-6 w-6 items-center justify-center rounded-md border border-emerald-500/40 bg-emerald-500/15 font-mono text-xs font-bold text-emerald-600 dark:text-emerald-400">
              WR
            </span>
            <span className="text-sm font-medium tracking-tight text-zinc-900 dark:text-zinc-100">
              Worktree Relay
            </span>
          </div>

          {selectedProject && (
            <div className="hidden items-center gap-1.5 border-l border-zinc-200 pl-3 text-xs text-zinc-500 md:flex dark:border-zinc-800 dark:text-zinc-400">
              <span className="font-medium text-zinc-800 dark:text-zinc-200">
                {selectedProject.name}
              </span>
              {selectedProject.current_branch && (
                <span className="inline-flex items-center gap-1 rounded border border-zinc-200 bg-zinc-50 px-1.5 py-0.5 font-mono text-[10px] dark:border-zinc-800 dark:bg-zinc-900">
                  <GitBranch className="h-3 w-3 text-zinc-500" />
                  {selectedProject.current_branch}
                </span>
              )}
            </div>
          )}
        </div>

        {/* Desktop Mode Switcher + Theme + Connection Pill */}
        <div className="flex items-center gap-2">
          <nav className="hidden items-center gap-1 rounded-lg border border-zinc-200 bg-zinc-100/70 p-0.5 md:flex dark:border-zinc-800 dark:bg-zinc-900/60">
            <button
              type="button"
              onClick={() => setActiveTab("chat")}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs transition-colors ${
                activeTab === "chat"
                  ? "bg-white font-medium text-zinc-900 shadow-xs dark:bg-zinc-800 dark:text-zinc-100"
                  : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-200"
              }`}
            >
              <ChatCircleText className="h-3.5 w-3.5" />
              Chat
            </button>
            <button
              type="button"
              onClick={() => setActiveTab("workflow")}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs transition-colors ${
                activeTab === "workflow"
                  ? "bg-white font-medium text-zinc-900 shadow-xs dark:bg-zinc-800 dark:text-zinc-100"
                  : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-200"
              }`}
            >
              <Graph className="h-3.5 w-3.5" />
              Workflow Studio
            </button>
            {currentDiffJobId && (
              <button
                type="button"
                onClick={() => setActiveTab("diff")}
                className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs transition-colors ${
                  activeTab === "diff"
                    ? "bg-white font-medium text-zinc-900 shadow-xs dark:bg-zinc-800 dark:text-zinc-100"
                    : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-200"
                }`}
              >
                <GitDiff className="h-3.5 w-3.5" />
                Diff
              </button>
            )}
            <button
              type="button"
              onClick={() => setActiveTab("settings")}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs transition-colors ${
                activeTab === "settings"
                  ? "bg-white font-medium text-zinc-900 shadow-xs dark:bg-zinc-800 dark:text-zinc-100"
                  : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-200"
              }`}
            >
              <GearSix className="h-3.5 w-3.5" />
              Settings
            </button>
          </nav>

          <button
            type="button"
            onClick={toggleTheme}
            aria-label={
              theme === "dark" ? "Switch to light mode" : "Switch to dark mode"
            }
            title={theme === "dark" ? "Light mode" : "Dark mode"}
            className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-zinc-200 bg-white text-zinc-600 transition-colors hover:bg-zinc-100 hover:text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
          >
            {theme === "dark" ? (
              <Sun className="h-3.5 w-3.5 text-amber-400" />
            ) : (
              <Moon className="h-3.5 w-3.5" />
            )}
          </button>

          <span
            className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] font-medium ${
              offline
                ? "border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300"
                : "border-emerald-300 bg-emerald-50 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300"
            }`}
          >
            {offline ? (
              <WifiSlash className="h-3.5 w-3.5" />
            ) : (
              <WifiHigh className="h-3.5 w-3.5" />
            )}
            {offline ? "Offline Cache" : "Connected"}
          </span>
        </div>
      </header>

      {/* Banners */}
      {offline && (
        <div className="shrink-0 border-b border-amber-300 bg-amber-50 px-4 py-1.5 text-center text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
          Offline or runner unreachable — showing read-only cached workspace state.
        </div>
      )}

      {inboundRequests.length > 0 && (
        <div className="shrink-0 space-y-1.5 border-b border-amber-300 bg-amber-50 px-4 py-2 dark:border-amber-500/40 dark:bg-amber-500/10">
          {inboundRequests.map((req) => (
            <div
              key={req.request_id}
              className="flex flex-wrap items-center justify-between gap-2 text-xs text-amber-900 dark:text-amber-200"
            >
              <div className="flex items-center gap-2">
                <UserCheck className="h-4 w-4 shrink-0" weight="duotone" />
                <span>
                  <strong>{req.device_name}</strong> (
                  <span className="font-mono">{req.source_ip}</span>) wants to pair
                  with this workspace
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void handleApproveInbound(req.request_id, true)}
                  className="inline-flex items-center gap-1 rounded-md bg-emerald-500 px-2.5 py-1 text-[11px] font-medium text-zinc-950 hover:bg-emerald-400"
                >
                  <CheckCircle className="h-3.5 w-3.5" weight="fill" />
                  Approve (Lock IP)
                </button>
                <button
                  type="button"
                  onClick={() => void handleApproveInbound(req.request_id, false)}
                  className="rounded-md border border-zinc-300 bg-white px-2.5 py-1 text-[11px] font-medium text-zinc-800 hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200"
                >
                  Approve (Any IP)
                </button>
                <button
                  type="button"
                  onClick={() => void handleRejectInbound(req.request_id)}
                  aria-label="Reject pairing request"
                  className="rounded p-1 text-rose-600 hover:bg-rose-100 dark:text-rose-400 dark:hover:bg-rose-500/20"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {authRequired && (
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-rose-300 bg-rose-50 px-4 py-2 text-xs text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200">
          <div className="flex items-center gap-2">
            <LockKey className="h-4 w-4 shrink-0" />
            <span>
              Device authentication required. Request 1-click approval from your
              laptop or enter a pairing code.
            </span>
          </div>
          <button
            type="button"
            onClick={() => setActiveTab("settings")}
            className="rounded border border-rose-300 bg-white px-2.5 py-1 text-[11px] font-medium text-rose-800 hover:bg-rose-100 dark:border-rose-400/40 dark:bg-rose-500/20 dark:text-rose-100 dark:hover:bg-rose-500/30"
          >
            Manual Code
          </button>
        </div>
      )}

      {error && (
        <div className="shrink-0 border-b border-rose-300 bg-rose-50 px-4 py-2 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
          {error}
        </div>
      )}

      {/* Workspace Body */}
      <div className="flex min-h-0 flex-1">
        {/* Desktop Sidebar */}
        <aside className="hidden w-72 shrink-0 border-r border-zinc-200 bg-white md:block dark:border-zinc-800/80 dark:bg-zinc-950">
          {renderSidebarContent(false)}
        </aside>

        {/* Main Active Pane */}
        <main className="min-w-0 flex-1 overflow-hidden pb-14 md:pb-0">
          {activeTab === "projects" && (
            <div className="h-full md:hidden">{renderSidebarContent(true)}</div>
          )}

          {(activeTab === "chat" ||
            (activeTab === "projects" &&
              typeof window !== "undefined" &&
              window.innerWidth >= 768)) &&
            (authRequired ? (
              <div className="flex h-full items-center justify-center p-6">
                <div className="w-full max-w-md space-y-4 rounded-xl border border-zinc-200 bg-white p-6 text-center shadow-sm dark:border-zinc-800/80 dark:bg-zinc-900/50">
                  <LockKey
                    className="mx-auto h-7 w-7 text-emerald-500 dark:text-emerald-400"
                    weight="duotone"
                  />
                  <div>
                    <h2 className="text-sm font-medium text-zinc-900 dark:text-zinc-100">
                      Pair This Device
                    </h2>
                    <p className="mt-1 text-xs leading-relaxed text-zinc-500">
                      Request access in one tap — no IP lookup or copy-paste
                      required. Just click Approve on your laptop.
                    </p>
                  </div>

                  {waitingPair ? (
                    <div className="space-y-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3.5 text-xs text-emerald-800 dark:text-emerald-200">
                      <p>{pairStatusMsg}</p>
                      <button
                        type="button"
                        onClick={() => {
                          setWaitingPair(null);
                          setPairStatusMsg(null);
                        }}
                        className="rounded border border-zinc-300 bg-white px-3 py-1 text-[11px] text-zinc-700 hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300"
                      >
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {pairStatusMsg && (
                        <p className="text-xs text-rose-600 dark:text-rose-400">
                          {pairStatusMsg}
                        </p>
                      )}
                      <input
                        type="text"
                        value={requestName}
                        onChange={(e) => setRequestName(e.target.value)}
                        placeholder="Device name (e.g. My Phone)"
                        className="w-full rounded-lg border border-zinc-300 bg-zinc-50 px-3 py-2 text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
                      />
                      <button
                        type="button"
                        onClick={() => void handleRequestAccess()}
                        className="w-full rounded-lg bg-emerald-500 px-4 py-2 text-xs font-medium text-zinc-950 transition-colors hover:bg-emerald-400"
                      >
                        Request Access from Laptop
                      </button>
                      <button
                        type="button"
                        onClick={() => setActiveTab("settings")}
                        className="w-full rounded-lg border border-zinc-200 px-4 py-1.5 text-xs text-zinc-600 hover:text-zinc-900 dark:border-zinc-800 dark:text-zinc-400 dark:hover:text-zinc-200"
                      >
                        Or Paste Pairing Code Manually
                      </button>
                    </div>
                  )}
                </div>
              </div>
            ) : selectedProject && selectedThreadId ? (
              <ChatWorkspace
                project={selectedProject}
                threadId={selectedThreadId}
                providers={providers}
                offline={offline}
                onOpenDiff={(jobId) => {
                  setDiffJobId(jobId);
                  setActiveTab("diff");
                }}
                onOpenWorkflowEditor={() => setActiveTab("workflow")}
                onThreadUpdated={handleThreadUpdated}
              />
            ) : (
              <div className="flex h-full items-center justify-center p-6">
                <div className="max-w-md space-y-3 rounded-xl border border-zinc-200 bg-white p-6 text-center dark:border-zinc-800/80 dark:bg-zinc-900/40">
                  <Sparkle
                    className="mx-auto h-7 w-7 text-emerald-500 dark:text-emerald-400"
                    weight="duotone"
                  />
                  <h2 className="text-sm font-medium text-zinc-900 dark:text-zinc-100">
                    {selectedProject
                      ? `Workspace Ready: ${selectedProject.name}`
                      : "Select or Create a Project"}
                  </h2>
                  <p className="text-xs leading-relaxed text-zinc-500">
                    {selectedProject
                      ? "Create a new chat thread to run a BPMN workflow or open a quick-fix CLI session inside an isolated worktree."
                      : `Projects are scanned automatically from ${projectsDir}.`}
                  </p>
                  <div className="flex flex-wrap justify-center gap-2 pt-1">
                    {selectedProject ? (
                      <>
                        <button
                          type="button"
                          disabled={offline || creatingThread}
                          onClick={() => void handleCreateThread()}
                          className="rounded-lg bg-emerald-500 px-3.5 py-2 text-xs font-medium text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                        >
                          New Workflow Chat
                        </button>
                        <button
                          type="button"
                          disabled={offline || creatingThread}
                          onClick={() => void handleCreateThread(null)}
                          className="rounded-lg border border-zinc-200 bg-zinc-50 px-3.5 py-2 text-xs font-medium text-zinc-800 hover:border-zinc-300 disabled:opacity-40 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:border-zinc-600"
                        >
                          Direct Quick Fix
                        </button>
                        <button
                          type="button"
                          onClick={() => setActiveTab("workflow")}
                          className="rounded-lg border border-zinc-200 px-3.5 py-2 text-xs text-zinc-600 hover:text-zinc-900 dark:border-zinc-800 dark:text-zinc-400 dark:hover:text-zinc-200"
                        >
                          Edit Workflows
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        disabled={offline}
                        onClick={() => setShowNewProject(true)}
                        className="rounded-lg bg-emerald-500 px-3.5 py-2 text-xs font-medium text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                      >
                        Create First Project
                      </button>
                    )}
                  </div>
                </div>
              </div>
            ))}

          {activeTab === "workflow" &&
            (selectedProject && workflows ? (
              <WorkflowEditor
                project={selectedProject}
                workflows={workflows}
                providers={providers}
                offline={offline}
                theme={theme}
                onSave={handleSaveWorkflows}
                onUseWorkflowInChat={(wfKey) => void handleCreateThread(wfKey)}
              />
            ) : (
              <div className="flex h-full items-center justify-center p-6 text-xs text-zinc-500">
                Select a project first to inspect or edit its BPMN workflows.
              </div>
            ))}

          {activeTab === "diff" &&
            (currentDiffJobId ? (
              <DiffViewPage
                jobId={currentDiffJobId}
                offline={offline}
                theme={theme}
                onBack={() => setActiveTab("chat")}
              />
            ) : (
              <div className="flex h-full items-center justify-center p-6 text-xs text-zinc-500">
                Select a chat thread first to view its worktree diff.
              </div>
            ))}

          {activeTab === "settings" && (
            <Settings
              offline={offline}
              projectsDir={projectsDir}
              theme={theme}
              onToggleTheme={toggleTheme}
              onPaired={() => {
                setAuthRequired(false);
                setActiveTab("chat");
                void loadProjectsList();
              }}
            />
          )}
        </main>
      </div>

      {/* Mobile Bottom Navigation */}
      <nav className="fixed inset-x-0 bottom-0 z-30 flex h-14 items-center justify-around border-t border-zinc-200 bg-white/95 px-2 backdrop-blur-sm md:hidden dark:border-zinc-800/90 dark:bg-zinc-950/95">
        <button
          type="button"
          onClick={() => setActiveTab("projects")}
          className={`flex flex-col items-center gap-0.5 px-3 py-1 text-[10px] ${
            activeTab === "projects"
              ? "text-emerald-600 dark:text-emerald-400"
              : "text-zinc-500"
          }`}
        >
          <FolderOpen className="h-4 w-4" />
          Projects
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("chat")}
          className={`flex flex-col items-center gap-0.5 px-3 py-1 text-[10px] ${
            activeTab === "chat"
              ? "text-emerald-600 dark:text-emerald-400"
              : "text-zinc-500"
          }`}
        >
          <ChatCircleText className="h-4 w-4" />
          Chat
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("workflow")}
          className={`flex flex-col items-center gap-0.5 px-3 py-1 text-[10px] ${
            activeTab === "workflow"
              ? "text-emerald-600 dark:text-emerald-400"
              : "text-zinc-500"
          }`}
        >
          <Graph className="h-4 w-4" />
          Workflow
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("diff")}
          className={`flex flex-col items-center gap-0.5 px-3 py-1 text-[10px] ${
            activeTab === "diff"
              ? "text-emerald-600 dark:text-emerald-400"
              : "text-zinc-500"
          }`}
        >
          <GitDiff className="h-4 w-4" />
          Diff
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("settings")}
          className={`flex flex-col items-center gap-0.5 px-3 py-1 text-[10px] ${
            activeTab === "settings"
              ? "text-emerald-600 dark:text-emerald-400"
              : "text-zinc-500"
          }`}
        >
          <GearSix className="h-4 w-4" />
          Settings
        </button>
      </nav>

      <NewProjectModal
        open={showNewProject}
        projectsDir={projectsDir}
        onClose={() => setShowNewProject(false)}
        onCreated={({ project, workflows: createdWfs }) => {
          setProjects((prev) => [project, ...prev]);
          setSelectedSlug(project.slug);
          setWorkflows(createdWfs);
          setThreads([]);
          setSelectedThreadId(null);
        }}
      />
    </div>
  );
}

export default App;
