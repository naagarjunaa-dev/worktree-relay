# **Worktree Relay — Product & Technical Specification (v1.0)**

Status: Finalized for Phase 0 Implementation  
Working Name: Worktree Relay (subject to domain, package, and trademark verification)  
Client Strategy: Single Responsive Progressive Web App (PWA) for Desktop and Mobile

# **1\. Product Overview**

Worktree Relay is a self-hosted coding harness built for developer-selected AI agents, mobile plan approvals, quota-safe provider switching, and recoverable handoffs. It separates control-plane orchestration and state persistence from pluggable execution runtimes, enforcing strict single-writer isolation per Git worktree and snapshot-bound verification gates.

## **Core Principles**

* **Zero Unset-Default Bias:** All stage/role model assignments start unset. Developers explicitly select the runtime, model, authorized account, and fallback chain per role.  
* **State-Bound Integrity:** Plan approvals are bound to a specific plan revision; check results are bound to a deterministic Git worktree tree SHA. Any edit invalidates prior checks; any plan edit invalidates prior approvals.  
* **Single-Writer Concurrency:** Only one active writer process may hold the lock on a worktree at any time. Resuming or switching providers requires verified termination of the previous writer.  
* **Free-First & Zero Unapproved Spend:** Free, included, and local models execute first in the developer's priority order. Paid metered fallback defaults to \$0.00 unless explicitly approved or pre-authorized.  
* **Credential & Policy Containment:** Provider credentials remain strictly on the host runner. Repository allowlists and local\_only boundaries are enforced before any code or prompt leaves the machine.

# **2\. Workflow Stages & State Machine**

## **2.1 Default Workflow Template**

Plan \-\> Approve \-\> Implement \-\> Verify \-\> Review \-\> Ready for PR

Developers may assign the same model across multiple roles, assign distinct providers per role, or take over any stage manually.

## **2.2 Job Lifecycle States**

* **Active Stages:** DRAFT, PLANNING, AWAITING\_PLAN\_APPROVAL, IMPLEMENTING, VERIFYING, REVIEWING, READY\_FOR\_PR  
* **Interruption / Terminal States:** PAUSED\_QUOTA, PAUSED\_MANUAL, BLOCKED\_POLICY, FAILED, COMPLETED

## **2.3 Hard State Invariants**

* **Worktree Lock Invariant:** An attempt cannot transition a job into an active stage unless `jobs.locked_by_attempt_id IS NULL` and the OS supervisor confirms 0 live PIDs in the previous attempt's cgroup.  
* **Plan Approval Gate:** Modifying PlanRevision increments `version_num`, clears `approved_at`, and forces `jobs.status = AWAITING_PLAN_APPROVAL`. Execution cannot enter IMPLEMENTING without a valid `approved_by_device_id` and `approved_at`.  
* **Snapshot-Bound Check Gate:** Before entering REVIEWING or READY\_FOR\_PR, the runner computes `current_snapshot_sha` using an isolated temporary Git index (`GIT_INDEX_FILE`). If `current_snapshot_sha != latest_passed_check.snapshot_sha`, the check is marked stale and transition is rejected.  
* **Command Idempotency:** All mutating API requests (approve, answer, stop, resume, switch\_worker) require an `Idempotency-Key` header and `expected_state_version`. Duplicate or stale-version requests cannot spawn a second writer.

# **3\. Configuration & Policy Hierarchy**

Settings resolve in strict descending precedence:

1. Per-Run Override (UI selection at job creation or handoff)  
2. Repository Policy (`.worktree-relay.toml` at repository root)  
3. Personal Defaults (`~/.config/worktree-relay/config.toml`)  
4. System Baseline (All model assignments unset; `metered_allowance_usd = 0.0`)

## **Repository Configuration Schema (.worktree-relay.toml)**

```
policy_profile = "standard" # "standard" | "local_only"
allowed_accounts = ["work-claude", "work-gemini", "local-ollama"]
free_first = true
metered_allowance_usd = 0.0
auto_fallback = false

[roles]
# Intentionally unset by default; developers populate locally or per repo
# plan = { runtime = "antigravity", model = "gemini-2.5-pro", account = "work-agy" }
# implement = { runtime = "claude", model = "claude-sonnet-4-6", account = "work-claude" }
# verify = { runtime = "codex", model = "gpt-5-codex", account = "work-codex" }
# review = { runtime = "command-code", model = "default", account = "work-cmd" }
# fallback = { runtime = "local-model", model = "qwen3.5:4b", account = "local-endpoint" }

[checks]
commands = ["pytest -q", "ruff check ."]

[skills]
paths = [".agents/skills", "~/.agents/skills"]
```

# **4\. Provider & Local Model Adapter Contract**

Every runtime adapter implements four core methods:

* `discover() -> list[ModelCapability]`: Enumerates available models and verifies capabilities (`can_edit_files`, `can_run_shell`, `can_read_only`, `supports_native_resume`, `reports_quota`). Models failing a role's required capabilities are surfaced as disabled with a human-readable explanation.  
* `check_entitlement(account_id, repo_policy) -> EntitlementStatus`: Validates active authentication, checks `allowed_accounts`, verifies `local_only` compliance, and reports `billing_mode` (free \| included \| local \| metered). Displays Unknown for quota remaining or reset time when the provider does not expose those signals.  
* `execute(attempt_ctx) -> AsyncIterator[NormalizedEvent]`: Executes the stage inside the kernel sandbox. Uses `provider_session_id` only when resuming on the exact same provider/account; uses generated `HANDOFF.md` \+ git diff when switching providers.  
* `cancel(attempt_id) -> CancelReceipt`: Signals the Rust supervisor to terminate the sandbox cgroup and confirms zero surviving child processes.

## **Supported Pilot Runtimes**

* **Antigravity Adapter (`google-antigravity` SDK / `agy` CLI):** Integrates Antigravity agents (`LocalAgentConfig`, `LocalOpenAIAgentConfig`, `LiteRTAgentConfig`) with `CapabilitiesConfig` role-level tool gating and streaming thought/tool-call telemetry.
* **Claude Adapter:** Supports Claude Agent SDK, Anthropic Messages API, and `claude` CLI inside the sandboxed runtime.
* **Codex Adapter:** Supports Codex App Server, OpenAI API, and `codex` CLI.
* **Command Code Adapter:** Runs Command Code CLI (`cmd`) inside the `supervisor-rs` `bwrap` sandbox (read-only flags for Plan/Review; write mode strictly contained by the kernel worktree mount).
* **Gemini Adapter:** Supports Google GenAI SDK (`google-genai`).
* **Local Model Adapter (Optional / Vendor-Neutral):** Supports local inference via OpenAI-compatible endpoints (`http://127.0.0.1:<port>/v1`, e.g., `llama.cpp`, `vLLM`, `LM Studio`), Ollama (`http://127.0.0.1:11434`) when installed/running, or on-device LiteRT (`LiteRTAgentConfig`). Executes a synthetic 1-turn tool-call probe when an endpoint is active, enforces `local_only` policies across inference, tools, skills, and logs, and marks local routes as unavailable (non-fatal) when no local inference server is running.
* **Owned CLI-in-PTY Adapter:** Runs unmodified CLI agents inside a pseudo-terminal managed by the Rust supervisor for tools lacking headless SDKs. All hosted API traffic routes through the host credential proxy.

# **5\. Free-First Routing, Quotas & Alerting**

* **Routing Order:** Walks the developer's prioritized list of eligible local, free, and included routes matching the repository's allowlist.  
* **Budget Guard:** Skips metered routes unless `metered_allowance_usd > 0` or the user grants explicit approval on desktop or mobile.  
* **Limit Interception:** Normalizes 429 Too Many Requests, quota exhaustion, and auth expiration errors into RATE\_LIMITED / QUOTA\_EXHAUSTED:  
  1. Terminates the active writer cgroup cleanly.  
  2. Captures `end_snapshot_sha` and exports an updated `HANDOFF.md`.  
  3. Records `(route, exit_reason, billing_mode)` in `attempts`.  
  4. If `auto_fallback = true` and an eligible zero-cost fallback exists, transitions automatically; otherwise enters PAUSED\_QUOTA and dispatches a generic Web Push alert.  
* **Generic Lock-Screen Privacy Rule:** Push notifications never include repository names, code snippets, file paths, or error payloads (e.g., "Worktree Relay: Job \#104 requires attention").

# **6\. Durable Storage, Memory & Skills**

## **6.1 SQLite Database Schema (WAL Mode)**

* `jobs`: job\_id, repo\_path, base\_commit, worktree\_path, policy\_profile, status, active\_plan\_revision\_id, locked\_by\_attempt\_id, state\_version, created\_at  
* `plan_revisions`: revision\_id, job\_id, version\_num, content\_md, approved\_by\_device\_id, approved\_at  
* `attempts`: attempt\_id, job\_id, stage, runtime\_id, model\_id, account\_id, billing\_mode, routing\_reason, provider\_session\_id, start\_snapshot\_sha, end\_snapshot\_sha, exit\_reason, started\_at, ended\_at  
* `check_results`: check\_id, job\_id, snapshot\_sha, command, exit\_code, passed, redacted\_log\_path, created\_at  
* `devices`: device\_id, name, token\_hash, wireguard\_ip, permissions\_json, push\_subscription\_json, revoked\_at  
* `events`: event\_id, job\_id, attempt\_id, event\_type, payload\_json, created\_at  
* `idempotency_keys`: key, device\_id, response\_json, created\_at

## **6.2 Deterministic HANDOFF.md & Markdown Knowledge**

* Repository standards (`docs/standards.md`), ADRs (`docs/adr/*.md`), and specs live in versioned Markdown.  
* `HANDOFF.md` is generated deterministically from SQLite state at every pause/switch boundary and includes: job metadata, approved plan revision, base commit, current `SNAPSHOT_SHA`, diff summary, latest check results, active `SKILL.md` versions, and explicit next action.  
* Lasting project memory updates are proposed as diffable Markdown patches for human review rather than silently mutated.

## **6.3 SKILL.md Discovery & Capability Gating**

* Scans configured repository and team skill directories for `SKILL.md` files.  
* Parses YAML frontmatter (`required_tools`, `requires_network`, `min_role_access`) and records content hashes on each attempt.  
* Blocks execution with `BLOCKED_POLICY` if a matched skill requires network access on a `local_only` repo or write access on a read-only reviewer, explaining the mismatch and prompting worker reassignment.

# **7\. Mobile Web Dashboard & PR Evidence Report**

* **Transport & Device Control:** Served as a responsive PWA over WireGuard \+ Caddy HTTPS. Supports per-device pairing, granular action permissions (read, approve, control, switch\_account), and instant revocation. Displays last observed runner status when offline.  
* **Private PR Evidence Bundle (`PR_EVIDENCE_<job_id>.md`):** Generated upon reaching READY\_FOR\_PR, capturing the approved plan text, approver timestamp, base commit, exact reviewed `SNAPSHOT_SHA`, executed `SKILL.md` hashes, passing check logs, and full provider/account audit trail.

# **8\. Build Sequence & MVP Acceptance Gates**

| Phase | Deliverables | Exit Gate |
| :---- | :---- | :---- |
| 0\. Integration Spike | Owned Rust supervisor (bwrap \+ cgroups), SQLite schema, multi-provider adapter contract (Antigravity, Claude, Codex, Command Code, Gemini, optional Local Model probe), process-group kill test. | Complete a sample task across 2 configured runtimes (and an optional local model when available); kill a mid-write worker with 0 stray PIDs; capture a simulated 429\. |
| 1\. Local Harness | Role hierarchy, repo allowlists, local\_only enforcement, isolated worktrees, GIT\_INDEX\_FILE snapshots, SKILL.md gating, HANDOFF.md export. | Swap models/providers per role via settings only; enforce `local_only` isolation (offline checks or local model); confirm post-check file edits invalidate checks. |
| 2\. Mobile MVP | WireGuard \+ Caddy HTTPS, device pairing/revocation, idempotent mobile actions, generic Web Push alerts, Free-first quota handoff. | Approve a plan over mobile data; confirm revoked phone is blocked; simulate quota exhaustion mid-edit and resume on another route without losing edits or spending unapproved funds. |
| 3\. Team Pilot | Ownership rules, PR\_EVIDENCE.md, opt-in automatic Free-first fallback, UI before/after screenshot review workflow. | Approve a UI fix on mobile, implement it, capture before/after screenshots \+ passing checks, and generate PR evidence. |
| Later | Multi-repo delivery, always-on runners, custom stages, visual workflow editor. | Prioritized from pilot telemetry (completion\_rate, handoff\_success, rework\_count, human\_overrides, cost\_per\_task). |

# **Future Enhancements**

* **Local Model Thermal Telemetry & Unload / Shutdown Controls:** Monitor live CPU/GPU temperature (Linux `/sys/class/thermal`, `nvidia-smi` / `rocm-smi`) and RAM/VRAM + CPU/GPU usage whenever a local model runtime (Ollama, `llama.cpp`, vLLM) is active, and expose explicit controls to unload weights (`keep_alive=0` / `/api/generate`) or cleanly stop the local inference server from both desktop and mobile PWA.
* **Custom Role-to-Role Workflows & Task Decomposition:** Let users design custom BPMN/DAG workflows with user-defined roles, per-role instructions, and explicit typed handoff contracts — for example: **Senior Architect** (analyzes specification → produces architecture & tech-stack handoff) → **Architect Reviewer** (audits architecture & ADRs) → **Senior Developer** (validates final design, authors implementation plan, and decomposes work into discrete sub-tasks) → **Junior Developer** (executes each task, runs required tests, and hands off verified snapshots).
* **Human-Friendly Review UX & Open-Source Local TTS Narration:** Make human review gates (`AWAITING_PLAN_APPROVAL`, diff/ownership/PR evidence reviews) clearer and easier to digest with plain-language change summaries, risk/impact callouts, interactive plan reading, and optional offline open-source Text-to-Speech narration using [`rhasspy/piper`](https://github.com/rhasspy/piper) (fast CPU/edge ONNX voices) or [`hexgrad/kokoro`](https://github.com/hexgrad/kokoro) (82M-parameter Apache-2.0 neural TTS) so plans and handoffs can be reviewed hands-free.
* **Open-Source Spec-Driven Development (`spec-kit` & Ecosystem Integrations):** Adopt or bridge proven open-source spec/multi-role frameworks into Worktree Relay's project scaffolding and workflow templates:
  * [`github/spec-kit`](https://github.com/github/spec-kit) — Standardized `Constitution → Specify → Plan → Tasks → Implement` Markdown pipeline (`constitution.md`, `spec.md`, `plan.md`, `tasks.md`) mapping directly to Worktree Relay stages and human approval gates.
  * [`Fission-AI/OpenSpec`](https://github.com/Fission-AI/OpenSpec) — Lightweight delta-spec management suited for iterative brownfield codebases.
  * [`spec-kitty/spec-kitty`](https://github.com/spec-kitty/spec-kitty) — `spec → plan → tasks` patterns explicitly paired with Git worktree isolation.
  * [`bmad-code-org/BMAD-METHOD`](https://github.com/bmad-code-org/BMAD-METHOD) — Structured Agile multi-role persona templates (Analyst, Architect, PM, Scrum Master, Developer, QA) useful for custom workflow role presets.
* **Domain & Mesh Control Plane:** Optional custom domain HTTPS + self-hosted Headscale/DERP control plane (`vpn.yourdomain.com` with automated Let's Encrypt TLS certificates), replacing internal CA / plain WireGuard hub when needed.
* **Verifying plan nodes using models.**
* **Model suggestions for each role in an optimistic way.**
* **Token Monitor.**
* **Utilization of Google's Elephant-gold fish model.**
* **Monthly model availability checks** (verifying if models are expired or not and updating the list in the DB).
* **An interactive feature for users to read and review the plan.**
* **Security related configuration.**