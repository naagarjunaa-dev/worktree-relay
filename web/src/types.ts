export type JobStatus =
  | "DRAFT"
  | "PLANNING"
  | "AWAITING_PLAN_APPROVAL"
  | "IMPLEMENTING"
  | "VERIFYING"
  | "REVIEWING"
  | "READY_FOR_PR"
  | "PAUSED_QUOTA"
  | "PAUSED_MANUAL"
  | "BLOCKED_POLICY"
  | "FAILED"
  | "COMPLETED";

export interface JobRecord {
  job_id: string;
  repo_path: string;
  base_commit: string;
  worktree_path: string;
  policy_profile: "standard" | "local_only";
  status: JobStatus;
  active_plan_revision_id: string | null;
  locked_by_attempt_id: string | null;
  state_version: number;
  created_at: string;
  plan_approved?: boolean;
}

export interface PlanRevision {
  revision_id: string;
  job_id: string;
  version_num: number;
  content_md: string;
  approved_by_device_id: string | null;
  approved_at: string | null;
  created_at: string;
}

export interface AttemptRecord {
  attempt_id: string;
  job_id: string;
  stage: string;
  runtime_id: string;
  model_id: string;
  account_id: string;
  billing_mode: string;
  routing_reason: string;
  start_snapshot_sha: string;
  end_snapshot_sha: string | null;
  exit_reason: string | null;
  started_at: string;
  ended_at: string | null;
}

export interface CheckResultRecord {
  check_id: string;
  job_id: string;
  snapshot_sha: string;
  command: string;
  exit_code: number;
  passed: boolean;
  redacted_log_path: string;
  created_at: string;
}

export interface EventRecord {
  event_id?: string;
  job_id: string;
  attempt_id?: string | null;
  event_type: string;
  payload: Record<string, unknown>;
  created_at?: string;
}

export interface ProjectSummary {
  slug: string;
  name: string;
  path: string;
  is_git_repo: boolean;
  current_branch: string | null;
  detected_stack: string[];
  has_relay_config: boolean;
  has_workflows: boolean;
  policy_profile: "standard" | "local_only";
  workflow_names: string[];
  active_thread_count: number;
  auto_fallback?: boolean;
}

export interface MatchedFileOwnership {
  path: string;
  owners: string[];
  require_explicit_signoff: boolean;
  source: string;
}

export interface OwnerSignoffItem {
  signoff_id: string;
  owner_handle: string;
  device_id: string;
  snapshot_sha: string;
  fresh: boolean;
  note: string;
  created_at: string;
}

export interface OwnershipEvaluation {
  snapshot_sha: string | null;
  changed_files: string[];
  matched_files: MatchedFileOwnership[];
  required_owners: string[];
  signed_off_owners: string[];
  missing_owners: string[];
  signoff_required: boolean;
  satisfied: boolean;
  signoffs: OwnerSignoffItem[];
}

export interface ScreenshotItem {
  screenshot_id: string;
  job_id: string;
  phase: "before" | "after";
  label: string;
  snapshot_sha: string;
  viewport: string;
  source: string;
  mime_type: string;
  image_url: string;
  fresh: boolean;
  created_at: string;
}

export interface ProjectPolicy {
  policy_profile: "standard" | "local_only";
  allowed_accounts: string[];
  free_first: boolean;
  metered_allowance_usd: number;
  auto_fallback: boolean;
  check_commands: string[];
  codeowners_enabled: boolean;
  require_codeowners_signoff: boolean;
  default_owners: string[];
  protected_patterns: string[];
}

export type WorkflowNodeType = "start" | "task" | "approval" | "check" | "end";

export interface WorkflowNodeDef {
  id: string;
  type: WorkflowNodeType;
  label: string;
  position: { x: number; y: number };
  config: Record<string, unknown>;
}

export interface WorkflowEdgeDef {
  id: string;
  source: string;
  target: string;
  condition: "always" | "on_pass" | "on_fail";
  label: string;
}

export interface WorkflowDefinition {
  workflow_id: string;
  name: string;
  description: string;
  nodes: WorkflowNodeDef[];
  edges: WorkflowEdgeDef[];
}

export interface WorkflowCollection {
  version: number;
  default_workflow: string;
  workflows: Record<string, WorkflowDefinition>;
}

export interface ChatThreadSummary {
  thread_id: string;
  project_path: string;
  job_id: string;
  title: string;
  workflow_name: string | null;
  preferred_runtime: string | null;
  preferred_model: string | null;
  preferred_account: string | null;
  active_node_id: string | null;
  created_at: string;
  job_status?: JobStatus;
  state_version?: number;
  plan_approved?: boolean;
}

export interface MatchedSkillChip {
  name: string;
  sha256: string;
}

export interface ChatMessageRecord {
  message_id: string;
  thread_id: string;
  role: "user" | "assistant" | "system";
  content_md: string;
  attempt_id: string | null;
  matched_skills: MatchedSkillChip[];
  snapshot_sha: string | null;
  node_id: string | null;
  created_at: string;
}

export interface ThreadDetailResponse {
  thread: ChatThreadSummary;
  job: JobRecord;
  active_plan_revision: PlanRevision | null;
  messages: ChatMessageRecord[];
  attempts: AttemptRecord[];
  check_results: CheckResultRecord[];
  workflows: WorkflowCollection;
  current_snapshot_sha: string | null;
  ownership?: OwnershipEvaluation;
  screenshots?: ScreenshotItem[];
}

export interface DeviceInfo {
  device_id: string;
  name: string;
  wireguard_ip: string;
  permissions: string[];
  has_push_subscription: boolean;
  revoked_at: string | null;
}

export interface InboundPairRequestInfo {
  request_id: string;
  device_name: string;
  source_ip: string;
  status: "pending" | "approved" | "rejected";
  created_at: string;
  expires_at: string;
}

export interface ProviderModel {
  runtime_id: string;
  model_id: string;
  display_name: string;
  can_edit_files: boolean;
  can_run_shell: boolean;
  can_read_only: boolean;
  enabled: boolean;
  disabled_reason: string | null;
}

export interface ProviderEntry {
  runtime_id: string;
  models: ProviderModel[];
}

export interface ProvidersResponse {
  policy_profile: string;
  allowed_accounts: string[];
  free_first: boolean;
  metered_allowance_usd: number;
  providers: ProviderEntry[];
}
