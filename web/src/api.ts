import type {
  ChatMessageRecord,
  ChatThreadSummary,
  DeviceInfo,
  InboundPairRequestInfo,
  JobRecord,
  OwnershipEvaluation,
  ProjectPolicy,
  ProjectSummary,
  ProvidersResponse,
  ScreenshotItem,
  ThreadDetailResponse,
  WorkflowCollection,
} from "./types";

const TOKEN_STORAGE_KEY = "worktree_relay_device_token";
const PROJECTS_CACHE_KEY = "worktree_relay_cached_projects";
const THREADS_CACHE_PREFIX = "worktree_relay_cached_threads_";
const THREAD_DETAIL_CACHE_PREFIX = "worktree_relay_cached_thread_";

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
  }
}

export function getStoredToken(): string | null {
  return localStorage.getItem(TOKEN_STORAGE_KEY);
}

export function setStoredToken(token: string | null): void {
  if (token) {
    localStorage.setItem(TOKEN_STORAGE_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
  }
}

export function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `idem-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

async function requestJson<T>(
  path: string,
  options: RequestInit = {},
  { idempotent = false }: { idempotent?: boolean } = {},
): Promise<T> {
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }
  const token = getStoredToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (idempotent && !headers.has("Idempotency-Key")) {
    headers.set("Idempotency-Key", newIdempotencyKey());
  }

  const resp = await fetch(path, { ...options, headers });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const payload = (await resp.json()) as { detail?: string };
      if (payload.detail) detail = payload.detail;
    } catch {
      const txt = await resp.text();
      if (txt) detail = txt;
    }
    throw new ApiError(resp.status, detail);
  }
  return (await resp.json()) as T;
}

async function requestText(path: string): Promise<string> {
  const headers = new Headers();
  const token = getStoredToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const resp = await fetch(path, { headers });
  if (!resp.ok) {
    throw new ApiError(resp.status, await resp.text());
  }
  return resp.text();
}

export async function fetchProjects(): Promise<{
  projectsDir: string;
  projects: ProjectSummary[];
  cached: boolean;
}> {
  try {
    const data = await requestJson<{
      projects_dir: string;
      projects: ProjectSummary[];
    }>("/api/projects");
    localStorage.setItem(PROJECTS_CACHE_KEY, JSON.stringify(data));
    return {
      projectsDir: data.projects_dir,
      projects: data.projects,
      cached: false,
    };
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      throw err;
    }
    const raw = localStorage.getItem(PROJECTS_CACHE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as {
        projects_dir: string;
        projects: ProjectSummary[];
      };
      return {
        projectsDir: parsed.projects_dir,
        projects: parsed.projects,
        cached: true,
      };
    }
    throw err;
  }
}

export async function createProject(params: {
  name: string;
  init_git?: boolean;
  policy_profile?: "standard" | "local_only";
  allowed_accounts?: string[];
  check_commands?: string[];
  workflows?: WorkflowCollection;
}): Promise<{ project: ProjectSummary; workflows: WorkflowCollection }> {
  return requestJson("/api/projects", {
    method: "POST",
    body: JSON.stringify(params),
  });
}

export async function fetchProjectWorkflows(slug: string): Promise<WorkflowCollection> {
  return requestJson(`/api/projects/${encodeURIComponent(slug)}/workflows`);
}

export async function saveProjectWorkflows(
  slug: string,
  workflows: WorkflowCollection,
): Promise<WorkflowCollection> {
  return requestJson(`/api/projects/${encodeURIComponent(slug)}/workflows`, {
    method: "PUT",
    body: JSON.stringify(workflows),
  });
}

export async function fetchProjectPolicy(slug: string): Promise<ProjectPolicy> {
  return requestJson(`/api/projects/${encodeURIComponent(slug)}/policy`);
}

export async function updateProjectPolicy(
  slug: string,
  params: Partial<{
    auto_fallback: boolean;
    policy_profile: "standard" | "local_only";
    codeowners_enabled: boolean;
    require_codeowners_signoff: boolean;
    default_owners: string[];
    check_commands: string[];
  }>,
): Promise<ProjectPolicy> {
  return requestJson(`/api/projects/${encodeURIComponent(slug)}/policy`, {
    method: "PATCH",
    body: JSON.stringify(params),
  });
}

export async function signoffJobOwnership(
  jobId: string,
  params: { owner_handle: string; note?: string },
): Promise<{ ownership: OwnershipEvaluation }> {
  return requestJson(
    `/api/jobs/${encodeURIComponent(jobId)}/ownership/signoff`,
    {
      method: "POST",
      body: JSON.stringify(params),
    },
    { idempotent: true },
  );
}

export async function uploadJobScreenshot(
  jobId: string,
  params: {
    phase: "before" | "after";
    label?: string;
    viewport?: string;
    image_base64: string;
  },
): Promise<{ screenshot: ScreenshotItem }> {
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}/screenshots/upload`, {
    method: "POST",
    body: JSON.stringify(params),
  });
}

export async function captureJobScreenshot(
  jobId: string,
  params: {
    phase: "before" | "after";
    url: string;
    label?: string;
    viewport?: string;
  },
): Promise<{ screenshot: ScreenshotItem }> {
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}/screenshots/capture`, {
    method: "POST",
    body: JSON.stringify(params),
  });
}

export async function fetchAuthenticatedImageBlobUrl(imageUrl: string): Promise<string> {
  const headers = new Headers();
  const token = getStoredToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const resp = await fetch(imageUrl, { headers });
  if (!resp.ok) {
    throw new ApiError(resp.status, `Failed to load image: HTTP ${resp.status}`);
  }
  const blob = await resp.blob();
  return URL.createObjectURL(blob);
}

export async function fetchProjectThreads(slug: string): Promise<{
  threads: ChatThreadSummary[];
  cached: boolean;
}> {
  try {
    const data = await requestJson<{ threads: ChatThreadSummary[] }>(
      `/api/projects/${encodeURIComponent(slug)}/threads`,
    );
    localStorage.setItem(
      `${THREADS_CACHE_PREFIX}${slug}`,
      JSON.stringify(data.threads),
    );
    return { threads: data.threads, cached: false };
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      throw err;
    }
    const raw = localStorage.getItem(`${THREADS_CACHE_PREFIX}${slug}`);
    if (raw) {
      return { threads: JSON.parse(raw) as ChatThreadSummary[], cached: true };
    }
    throw err;
  }
}

export async function createProjectThread(
  slug: string,
  params: {
    title: string;
    workflow_name: string | null;
    preferred_runtime?: string | null;
    preferred_model?: string | null;
    preferred_account?: string | null;
  },
): Promise<{ thread: ChatThreadSummary; job: JobRecord }> {
  return requestJson(`/api/projects/${encodeURIComponent(slug)}/threads`, {
    method: "POST",
    body: JSON.stringify(params),
  });
}

export async function fetchThreadDetail(threadId: string): Promise<{
  data: ThreadDetailResponse;
  cached: boolean;
}> {
  try {
    const data = await requestJson<ThreadDetailResponse>(
      `/api/threads/${encodeURIComponent(threadId)}`,
    );
    localStorage.setItem(
      `${THREAD_DETAIL_CACHE_PREFIX}${threadId}`,
      JSON.stringify(data),
    );
    return { data, cached: false };
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      throw err;
    }
    const raw = localStorage.getItem(`${THREAD_DETAIL_CACHE_PREFIX}${threadId}`);
    if (raw) {
      return { data: JSON.parse(raw) as ThreadDetailResponse, cached: true };
    }
    throw err;
  }
}

export async function updateThreadSettings(
  threadId: string,
  params: {
    workflow_name?: string | null;
    clear_workflow?: boolean;
    preferred_runtime?: string | null;
    preferred_model?: string | null;
    preferred_account?: string | null;
  },
): Promise<ChatThreadSummary> {
  const res = await requestJson<{ thread: ChatThreadSummary }>(
    `/api/threads/${encodeURIComponent(threadId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(params),
    },
  );
  return res.thread;
}

export async function sendThreadMessage(
  threadId: string,
  params: {
    prompt: string;
    expected_state_version: number;
    runtime_override?: string | null;
    model_override?: string | null;
    account_override?: string | null;
  },
): Promise<{
  thread: ChatThreadSummary;
  job: JobRecord;
  messages: ChatMessageRecord[];
  suggest_bugfix_workflow: boolean;
}> {
  return requestJson(
    `/api/threads/${encodeURIComponent(threadId)}/messages`,
    {
      method: "POST",
      body: JSON.stringify(params),
    },
    { idempotent: true },
  );
}

export async function continueThreadWorkflow(
  threadId: string,
  params: {
    expected_state_version: number;
    approve_active_plan?: boolean;
  },
): Promise<{
  thread: ChatThreadSummary;
  job: JobRecord;
  messages: ChatMessageRecord[];
}> {
  return requestJson(
    `/api/threads/${encodeURIComponent(threadId)}/continue`,
    {
      method: "POST",
      body: JSON.stringify(params),
    },
    { idempotent: true },
  );
}

export async function mergeThread(
  threadId: string,
  params: {
    target_branch?: string;
    commit_message?: string;
    allow_without_checks?: boolean;
    archive_worktree?: boolean;
  },
): Promise<{
  job: JobRecord;
  merge: { target_branch: string; worktree_branch: string; merged_commit: string };
}> {
  return requestJson(
    `/api/threads/${encodeURIComponent(threadId)}/merge`,
    {
      method: "POST",
      body: JSON.stringify(params),
    },
    { idempotent: true },
  );
}

export async function approveJobPlan(
  jobId: string,
  revisionId: string,
  expectedStateVersion: number,
): Promise<JobRecord> {
  const res = await requestJson<{ job: JobRecord }>(
    `/api/jobs/${jobId}/approve`,
    {
      method: "POST",
      body: JSON.stringify({
        revision_id: revisionId,
        expected_state_version: expectedStateVersion,
      }),
    },
    { idempotent: true },
  );
  return res.job;
}

export async function runJobChecks(
  jobId: string,
  expectedStateVersion: number,
): Promise<JobRecord> {
  const res = await requestJson<{ job: JobRecord }>(
    `/api/jobs/${jobId}/checks`,
    {
      method: "POST",
      body: JSON.stringify({ expected_state_version: expectedStateVersion }),
    },
    { idempotent: true },
  );
  return res.job;
}

export async function stopJob(
  jobId: string,
  expectedStateVersion: number,
): Promise<JobRecord> {
  const res = await requestJson<{ job: JobRecord }>(
    `/api/jobs/${jobId}/stop`,
    {
      method: "POST",
      body: JSON.stringify({ expected_state_version: expectedStateVersion }),
    },
    { idempotent: true },
  );
  return res.job;
}

export async function fetchJobDiff(jobId: string): Promise<{
  job_id: string;
  base_commit: string;
  current_snapshot_sha: string | null;
  diff: string;
}> {
  return requestJson(`/api/jobs/${jobId}/diff`);
}

export async function fetchHandoff(jobId: string): Promise<string> {
  return requestText(`/api/jobs/${jobId}/handoff`);
}

export async function fetchEvidence(jobId: string): Promise<string> {
  return requestText(`/api/jobs/${jobId}/evidence`);
}

export async function fetchProviders(repoPath?: string): Promise<ProvidersResponse> {
  const query = repoPath ? `?repo_path=${encodeURIComponent(repoPath)}` : "";
  return requestJson(`/api/providers${query}`);
}

export async function fetchDevices(): Promise<DeviceInfo[]> {
  const res = await requestJson<{ devices: DeviceInfo[] }>("/api/devices");
  return res.devices;
}

export async function startPairing(params: {
  name: string;
  wireguard_ip?: string;
  permissions: string[];
}): Promise<{ pair_code: string; expires_at: string; wireguard_ip: string }> {
  return requestJson("/api/devices/pair/start", {
    method: "POST",
    body: JSON.stringify({
      ...params,
      wireguard_ip: params.wireguard_ip?.trim() || "auto",
    }),
  });
}

export async function requestDevicePairing(name: string): Promise<{
  request_id: string;
  request_secret: string;
  source_ip: string;
  status: string;
  expires_at: string;
}> {
  return requestJson("/api/devices/pair/request", {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

export async function pollDevicePairRequest(
  requestId: string,
  secret: string,
): Promise<{
  request_id: string;
  status: "pending" | "approved" | "rejected";
  device?: DeviceInfo;
  bearer_token?: string;
}> {
  return requestJson(`/api/devices/pair/request/${encodeURIComponent(requestId)}`, {
    headers: { "X-Pair-Secret": secret },
  });
}

export async function fetchPendingPairRequests(): Promise<InboundPairRequestInfo[]> {
  const res = await requestJson<{ requests: InboundPairRequestInfo[] }>(
    "/api/devices/pair/requests",
  );
  return res.requests;
}

export async function approvePairRequest(
  requestId: string,
  bindIp: boolean,
): Promise<{ request_id: string; status: string; device: DeviceInfo }> {
  return requestJson(
    `/api/devices/pair/requests/${encodeURIComponent(requestId)}/approve`,
    {
      method: "POST",
      body: JSON.stringify({ bind_ip: bindIp }),
    },
  );
}

export async function rejectPairRequest(
  requestId: string,
): Promise<{ request_id: string; status: string }> {
  return requestJson(
    `/api/devices/pair/requests/${encodeURIComponent(requestId)}/reject`,
    { method: "POST" },
  );
}

export async function completePairing(
  pairCode: string,
): Promise<{ device: DeviceInfo; bearer_token: string }> {
  return requestJson("/api/devices/pair/complete", {
    method: "POST",
    body: JSON.stringify({ pair_code: pairCode }),
  });
}

export async function revokeDevice(deviceId: string): Promise<DeviceInfo> {
  const res = await requestJson<{ device: DeviceInfo }>(
    `/api/devices/${deviceId}/revoke`,
    { method: "POST" },
    { idempotent: true },
  );
  return res.device;
}

export async function fetchVapidPublicKey(): Promise<string> {
  const res = await requestJson<{ public_key: string }>("/api/devices/vapid-public-key");
  return res.public_key;
}

export async function savePushSubscription(
  subscription: PushSubscriptionJSON,
): Promise<DeviceInfo> {
  const res = await requestJson<{ device: DeviceInfo }>("/api/devices/push-subscribe", {
    method: "POST",
    body: JSON.stringify({ subscription }),
  });
  return res.device;
}
