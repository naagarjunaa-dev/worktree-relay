PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    wireguard_ip TEXT NOT NULL,
    permissions_json TEXT NOT NULL,
    push_subscription_json TEXT,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    repo_path TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    worktree_path TEXT NOT NULL,
    policy_profile TEXT NOT NULL CHECK (policy_profile IN ('standard', 'local_only')),
    status TEXT NOT NULL CHECK (
        status IN (
            'DRAFT',
            'PLANNING',
            'AWAITING_PLAN_APPROVAL',
            'IMPLEMENTING',
            'VERIFYING',
            'REVIEWING',
            'READY_FOR_PR',
            'PAUSED_QUOTA',
            'PAUSED_MANUAL',
            'BLOCKED_POLICY',
            'FAILED',
            'COMPLETED'
        )
    ),
    active_plan_revision_id TEXT,
    locked_by_attempt_id TEXT,
    state_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plan_revisions (
    revision_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    version_num INTEGER NOT NULL,
    content_md TEXT NOT NULL,
    approved_by_device_id TEXT REFERENCES devices(device_id),
    approved_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (job_id, version_num)
);

CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    runtime_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    billing_mode TEXT NOT NULL CHECK (billing_mode IN ('free', 'included', 'local', 'metered')),
    routing_reason TEXT NOT NULL,
    provider_session_id TEXT,
    start_snapshot_sha TEXT NOT NULL,
    end_snapshot_sha TEXT,
    exit_reason TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS check_results (
    check_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    snapshot_sha TEXT NOT NULL,
    command TEXT NOT NULL,
    exit_code INTEGER NOT NULL,
    passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
    redacted_log_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    attempt_id TEXT REFERENCES attempts(attempt_id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key TEXT NOT NULL,
    device_id TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (key, device_id)
);

CREATE INDEX IF NOT EXISTS idx_plan_revisions_job_ver ON plan_revisions(job_id, version_num DESC);
CREATE INDEX IF NOT EXISTS idx_attempts_job_started ON attempts(job_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_check_results_job_created ON check_results(job_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_job_created ON events(job_id, created_at ASC);

CREATE TABLE IF NOT EXISTS chat_threads (
    thread_id TEXT PRIMARY KEY,
    project_path TEXT NOT NULL,
    job_id TEXT NOT NULL UNIQUE REFERENCES jobs(job_id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    workflow_name TEXT,
    preferred_runtime TEXT,
    preferred_model TEXT,
    preferred_account TEXT,
    active_node_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES chat_threads(thread_id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content_md TEXT NOT NULL,
    attempt_id TEXT REFERENCES attempts(attempt_id) ON DELETE SET NULL,
    matched_skills_json TEXT NOT NULL DEFAULT '[]',
    snapshot_sha TEXT,
    node_id TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_threads_project ON chat_threads(project_path, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_chat_messages_thread ON chat_messages(thread_id, created_at ASC);

CREATE TABLE IF NOT EXISTS owner_signoffs (
    signoff_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    owner_handle TEXT NOT NULL,
    device_id TEXT NOT NULL REFERENCES devices(device_id),
    snapshot_sha TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS screenshots (
    screenshot_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    phase TEXT NOT NULL CHECK (phase IN ('before', 'after')),
    label TEXT NOT NULL,
    snapshot_sha TEXT NOT NULL,
    viewport TEXT NOT NULL DEFAULT '1280x800',
    source TEXT NOT NULL DEFAULT 'upload',
    mime_type TEXT NOT NULL DEFAULT 'image/png',
    file_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_owner_signoffs_job ON owner_signoffs(job_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_screenshots_job ON screenshots(job_id, created_at ASC);
