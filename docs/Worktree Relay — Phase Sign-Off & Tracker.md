# Worktree Relay — Phase Sign-Off & Tracker

This document tracks phase completion, automated verification results, manual host sign-off checks, and open notes across the Worktree Relay build sequence defined in [Worktree Relay — Product & Technical Specification (v1.0).md](./Worktree%20Relay%20%E2%80%94%20Product%20%26%20Technical%20Specification%20%28v1.0%29.md).

---

## Phase Summary

| Phase | Scope | Automated Checks | Manual Host Sign-Off | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 0: Integration Spike** | Rust supervisor (`supervisor-rs`), SQLite WAL & state machine (`relay-py`), `GIT_INDEX_FILE` snapshots, `HANDOFF.md`, loopback credential proxy, 6 provider adapters | `cargo clippy` (0 warnings), `cargo test` (5 unit + 3 integration passed), `ruff check` (passed), `pytest` (7 passed) | Pending host `bwrap` + `systemd-run --user` smoke check | **Ready for Host Sign-Off** |
| **Phase 1: Local Harness** | `SKILL.md` discovery & capability gating, check runner, FastAPI control-plane routes, role config wiring, `local_only` end-to-end harness | `ruff check` (passed), `pytest` (10 passed) | Pending host `uvicorn` + `bwrap` check smoke test | **Ready for Host Sign-Off** |
| **Phase 2: Mobile MVP & Workspace Studio** | WireGuard + Caddy HTTPS (`deploy/`), device pairing & revocation, idempotent mobile actions, generic VAPID Web Push, Free-first quota handoff & diff PWA (`web/`), Workspace Project Scanner/Creator, visual BPMN Studio (`@xyflow/react`), Chat-first threads (`feature`/`bugfix`/direct + 1-click merge), deterministic `SKILL.md` auto-picker | `cargo test` (9 passed), `ruff check` (passed), `pytest` (14 passed on host w/ live `bwrap` + `supervisor-rs`), `npm test` (2 passed), `npm run build` (passed) | Pending WireGuard + Caddy mobile approval & lock-screen push check | **Ready for Host Sign-Off** |
| **Phase 3: Team Pilot** | Ownership rules (`CODEOWNERS` + `[ownership]`), snapshot-bound owner sign-offs & merge gate, enriched `PR_EVIDENCE_<job_id>.md`, opt-in automatic Free-first fallback (`GET/PATCH /policy` + `route.auto_fallback_switched`), UI Before/After screenshot upload/headless capture & wipe comparison drawer *(Custom domain HTTPS + Headscale/DERP deferred to future phase)* | `cargo test` (9 passed), `ruff check` (passed), `pytest` (15 passed on host in 47.66s; 14 passed, 1 skipped in sandbox), `npm test` (2 passed), `npm run build` (passed) | Pending live team pilot sign-off & browser screenshot capture walkthrough | **Ready for Sign-Off (Domain/Headscale Deferred)** |

---

## Phase 0 — Integration Spike Sign-Off

**Date Implemented:** 2026-12-05

### Delivered Artifacts
* **Repository Baseline:** `AGENTS.md`, `.worktree-relay.toml`, updated specs in `docs/` supporting **Antigravity**, **Claude**, **Codex**, **Command Code**, **Gemini**, and optional vendor-neutral **Local Models**.
* **Execution Plane (`supervisor-rs/`):**
  * `src/protocol.rs` — JSON-RPC 2.0 request, response, and streaming notification schemas (`ping`, `run_sandboxed`, `kill_cgroup`, `cgroup_status`, `write_pty`).
  * `src/redactor.rs` — `SecretRedactor` and line-buffered `StreamingRedactor` for literal secrets, bearer/API tokens, PEM keys, and `.env` assignments.
  * `src/sandbox.rs` — `bwrap` argument builder and `sanitize_env()` stripping raw provider keys.
  * `src/cgroup.rs` — Cgroup v2 supervision (`systemd-run --user --scope` + `cgroup.kill`, direct cgroup v2 subtree, and `process_group_fallback`) with live PID verification.
  * `src/pty.rs` — Async piped runner and `portable-pty` interactive runner.
  * `src/server.rs`, `src/lib.rs`, `src/main.rs` — Unix Domain Socket server (`/run/user/$UID/worktree-relay.sock`, mode `0600`).
  * `tests/supervisor_rpc.rs` — Unix socket integration tests.
* **Control Plane (`relay-py/`):**
  * `src/relay_py/db/schema.sql`, `src/relay_py/db/repository.py` — SQLite WAL schema and `RelayRepository`.
  * `src/relay_py/engine/worktree.py` — `create_worktree()`, `remove_worktree()`, `diff_summary()`, and isolated `GIT_INDEX_FILE` `compute_snapshot_sha()`.
  * `src/relay_py/engine/supervisor_client.py` — `UnixSupervisorClient` (`ping`, `cgroup_status`, `kill_cgroup`, `run_sandboxed_stream`).
  * `src/relay_py/engine/state_machine.py` — `JobStateMachine` enforcing single-writer locks, plan approval gates, snapshot-bound check gates, device permissions/revocation, and idempotency keys.
  * `src/relay_py/engine/handoff.py` — Deterministic `generate_handoff_md()` and `generate_pr_evidence_md()`.
  * `src/relay_py/routing/policy.py`, `proxy.py`, `free_first.py` — Config precedence, `LoopbackCredentialProxy`, Free-first route selector, 429/quota interception, and generic push payload builder.
  * `src/relay_py/adapters/` — `base.py`, `antigravity.py`, `claude.py`, `codex.py`, `command_code.py`, `gemini.py`, `local.py`, `registry.py`.
  * `tests/test_state_and_snapshot.py`, `tests/test_routing_and_adapters.py` — State invariant, snapshot, proxy, adapter, live IPC, and Phase 0 429 handoff exit-gate tests.

### Automated Verification Ledger
* `cargo clippy --manifest-path /mnt/Data/projects/worktree-relay/supervisor-rs/Cargo.toml --all-targets -- -D warnings` — **Passed** (0 warnings).
* `cargo test --manifest-path /mnt/Data/projects/worktree-relay/supervisor-rs/Cargo.toml` — **Passed** (5 unit tests, 3 integration tests; executed inside container sandbox using `use_bwrap: false` and `process_group_fallback`).
* `uv --project /mnt/Data/projects/worktree-relay/relay-py run ruff check /mnt/Data/projects/worktree-relay/relay-py/src /mnt/Data/projects/worktree-relay/relay-py/tests` — **Passed** (`All checks passed!`).
* `uv --project /mnt/Data/projects/worktree-relay/relay-py run pytest /mnt/Data/projects/worktree-relay/relay-py/tests -v` — **Passed** (7 tests, including live `UnixSupervisorClient` <-> `supervisor-rs` IPC; upstream HTTP/CLI adapters tested via `httpx.MockTransport` and `MockSupervisor`).

### Manual Host-Shell Sign-Off Checklist (Phase 0)
* [ ] Confirm `systemd-run --user --scope --quiet true` succeeds in an active host user session.
* [ ] Confirm `bwrap` namespace isolation succeeds on the host kernel (`--unshare-net --unshare-pid --die-with-parent`).
* [ ] Run `supervisor-rs` on `/run/user/$UID/worktree-relay.sock` and verify `ping` reports `bwrap_available: true`, `cgroup_v2_available: true`, and `systemd_user_available: true`.
* [ ] Verify `run_sandboxed` with `use_bwrap: true` and `kill_cgroup` kills nested child processes with `surviving_pids: []`.
* [ ] (Optional) Smoke-test live credentials/CLIs for at least 2 configured providers (`antigravity`, `claude`, `codex`, `command-code`, `gemini`, or local model).

**Phase 0 Sign-Off:**
* Reviewer: `____________________`
* Date: `____________________`
* Notes: `____________________`

---

## Phase 1 — Local Harness Sign-Off

**Date Implemented:** 2026-12-06

### Delivered Artifacts
* **Runtime Config (`relay-py/src/relay_py/config.py`):** `RelaySettings` (`WORKTREE_RELAY_DATA_DIR`, `WORKTREE_RELAY_SOCK`, `WORKTREE_RELAY_PERSONAL_CONFIG`, `WORKTREE_RELAY_HOST`, `WORKTREE_RELAY_PORT`).
* **`SKILL.md` Discovery & Gating (`relay-py/src/relay_py/engine/skills.py`):** `discover_skills()`, `parse_skill_file()`, SHA-256 hashing, and `evaluate_skills()` (`requires_network`, `min_role_access`, `required_tools`, `SkillPolicyError` -> `BLOCKED_POLICY`).
* **Sandboxed Check Runner (`relay-py/src/relay_py/engine/checks.py`):** `run_job_checks()` running `[checks].commands` inside `supervisor-rs` with `network_mode = policy.policy_profile`, saving redacted logs, and binding `check_results.snapshot_sha` to the post-check `SNAPSHOT_SHA`.
* **Stage Orchestrator & Event Bus (`relay-py/src/relay_py/engine/orchestrator.py`):** `JobOrchestrator` + `EventBus` wiring `resolve_policy()`, `evaluate_skills()`, `select_route()`, `LoopbackCredentialProxy`, `JobStateMachine`, `run_job_checks()`, `HANDOFF.md`, `PR_EVIDENCE_<job_id>.md`, and `stop_job()`.
* **FastAPI Control Plane (`relay-py/src/relay_py/api/`, `main.py`, `__init__.py`):** `create_app()`, `/health`, `/api/providers`, `/api/jobs`, `/plan`, `/approve`, `/run`, `/checks`, `/transition`, `/stop`, `/handoff`, `/evidence`, and `/events` SSE stream with `Idempotency-Key` and `expected_state_version` guards.
* **Tests:** `relay-py/tests/test_skills_and_checks.py`, `relay-py/tests/test_orchestrator_and_api.py`.

### Automated Verification Ledger
* `uv --project /mnt/Data/projects/worktree-relay/relay-py run ruff check /mnt/Data/projects/worktree-relay/relay-py/src /mnt/Data/projects/worktree-relay/relay-py/tests` — **Passed** (`All checks passed!`).
* `uv --project /mnt/Data/projects/worktree-relay/relay-py run pytest /mnt/Data/projects/worktree-relay/relay-py/tests -v` — **Passed** (10 tests; Phase 1 API & check tests exercised `httpx.ASGITransport`, `ApiMockSupervisor`, `CheckTestSupervisor`, and `httpx.MockTransport`).
* `cargo test --manifest-path /mnt/Data/projects/worktree-relay/supervisor-rs/Cargo.toml` — **Passed** (5 unit tests, 3 integration tests).

### Manual Host-Shell Sign-Off Checklist (Phase 1)
* [ ] Start `supervisor-rs` and `uv --project relay-py run relay-py` (`127.0.0.1:8000`) and verify `GET /health` reports `supervisor.reachable: true`.
* [ ] Exercise a live job on a local Git repo over HTTP (`POST /api/jobs` -> `/run` -> `/approve` -> `/checks` -> `/evidence`) with real `bwrap` isolation.
* [ ] Verify `local_only` mode runs checks with `--unshare-net` and blocks network-requiring skills with `422 BLOCKED_POLICY`.
* [ ] Edit a file after passing checks and confirm `POST /api/jobs/{id}/transition` rejects `READY_FOR_PR` with `409 Conflict`.

**Phase 1 Sign-Off:**
* Reviewer: `____________________`
* Date: `____________________`
* Notes: `____________________`

---

## Phase 2 — Mobile MVP Sign-Off

**Date Implemented:** 2026-12-06

### Delivered Artifacts
* **Deployment (`deploy/`):**
  * `deploy/Caddyfile` — Internal TLS reverse proxy bound strictly to `https://10.100.0.1` forwarding to `127.0.0.1:8000` (`flush_interval -1`, `X-Forwarded-For`).
  * `deploy/worktree-supervisor.service` & `deploy/worktree-relay.service` — systemd user units.
* **Mobile Gateway, Auth & Generic Web Push (`relay-py/`):**
  * `src/relay_py/api/push.py` — `PushService` with VAPID key management (`vapid.json`, mode `0600`) and strict generic lock-screen payload enforcement (`Worktree Relay: Job #<id> requires attention`).
  * `src/relay_py/api/routes_devices.py` — One-time pairing flow (`/api/devices/pair/start`, `/pair/complete`), `/api/devices`, `/me`, `/{device_id}/revoke`, `/vapid-public-key`, and `/push-subscribe`.
  * `src/relay_py/api/deps.py` & `routes_jobs.py` — WireGuard source IP verification (`X-Forwarded-For` / remote IP), `switch_account` permission check on role/account overrides, `GET /api/jobs/{job_id}/diff`, and `web/dist` static PWA serving in `main.py`.
  * `tests/test_mobile_gateway_and_push.py` — Pairing, WireGuard IP mismatch, instant revocation, `switch_account` denial, diff endpoint, generic push privacy, and static PWA serving tests.
* **Responsive Workspace PWA (`web/`):**
  * `web/src/App.tsx`, `api.ts`, `types.ts`, `sw.ts`, `index.css` — Zinc hairline IDE shell (3-pane desktop + mobile bottom nav), offline-aware API client with cached read-only fallback, `Idempotency-Key` injection, and Workbox + Web Push service worker (`sw.js`, `manifest.webmanifest`).
  * `web/src/components/NewProjectModal.tsx`, `WorkflowEditor.tsx`, `StatusBadge.tsx` — Project creator under `WORKTREE_RELAY_PROJECTS_DIR`, interactive `@xyflow/react` BPMN studio with per-node CLI runtime/model/access inspector, and live `WorkflowProgressBar`.
  * `web/src/pages/ChatWorkspace.tsx`, `DiffView.tsx`, `Settings.tsx` — Chat-first workspace with workflow selector (`feature`/`bugfix`/custom/`Direct`), inline bugfix suggestion banner, `Approve & Continue` gate, `SKILL.md` matched chips, 1-click Merge to Main, `@git-diff-view/react` unified/split diff viewer, and pairing/push subscription UI.
  * `web/src/test/App.test.tsx` — Vitest + Testing Library tests covering project scanning/creation, BPMN studio tab, chat bugfix suggestion, approval gate, and offline cache read-only fallback.
* **Backend Project Scanner, Workflows & Chat Engine (`relay-py/`):**
  * `src/relay_py/config.py`, `engine/projects.py`, `api/routes_projects.py` — Depth-1 scanner and project creator under `WORKTREE_RELAY_PROJECTS_DIR`, stack detection, starter `feature` and `bugfix` BPMN definitions, and `.worktree-relay/workflows.json` persistence.
  * `src/relay_py/engine/skills.py` — Deterministic zero-cost `SKILL.md` auto-picker matching repository stack + prompt tokens with policy/capability filtering.
  * `src/relay_py/db/`, `engine/worktree.py`, `engine/orchestrator.py`, `api/routes_threads.py` — Persistent `chat_threads`/`chat_messages`, BPMN workflow step runner with check retry loops, direct quick-fix mode in isolated worktree, bug-intent detector, and 1-click `merge_worktree_to_branch()`.
  * `tests/test_projects_workflows_and_threads.py` — End-to-end backend tests covering project scan/creation, skill auto-picking, feature/bugfix/direct execution, check retries, and merge.
  * `tests/test_live_stack_e2e.py` — Full-stack live host E2E test spawning compiled `supervisor-rs` binary over Unix socket with `bwrap`, `systemd-run --user`, `--unshare-net` probe, real Git worktrees, `SKILL.md` auto-pick, WireGuard device pairing/revocation, generic push, merge, and `web/dist/` static cache-control verification.

### Automated Verification Ledger
* `cargo test --manifest-path /mnt/Data/projects/worktree-relay/supervisor-rs/Cargo.toml` — **Passed** (6 unit tests, 3 integration tests).
* `uv --project /mnt/Data/projects/worktree-relay/relay-py run ruff check /mnt/Data/projects/worktree-relay/relay-py/src /mnt/Data/projects/worktree-relay/relay-py/tests` — **Passed** (`All checks passed!`).
* `uv --project /mnt/Data/projects/worktree-relay/relay-py run pytest /mnt/Data/projects/worktree-relay/relay-py/tests -v` — **Passed on host** (`14 passed in 35.20s` with real `bwrap` & `supervisor-rs`; inside container sandbox `13 passed, 1 skipped` due to nested user-namespace restriction).
* `npm --prefix /mnt/Data/projects/worktree-relay/web test && npm --prefix /mnt/Data/projects/worktree-relay/web run build` — **Passed** (2 Vitest tests + `tsc -b && vite build` producing `web/dist/`).

### Manual Host-Shell Sign-Off Checklist (Phase 2)
* [ ] Configure `wg0` (`10.100.0.1`) and start Caddy with `deploy/Caddyfile` (`https://10.100.0.1`).
* [ ] Pair a phone over mobile data / WireGuard, enable Web Push alerts, and approve a plan revision from the phone browser.
* [ ] Revoke the paired phone from desktop Settings and verify the phone is immediately blocked (`403 Forbidden`).
* [ ] Trigger a quota pause mid-edit and verify a generic lock-screen push alert arrives (no repo names, paths, code, or error details) and the stage resumes on another route without losing edits.

**Phase 2 Sign-Off:**
* Reviewer: `____________________`
* Date: `____________________`
* Notes: `____________________`

---

## Phase 3 — Team Pilot Sign-Off & Future Domain / Control Plane

**Date Implemented:** 2026-12-07

### Exit Criteria
* [x] Team ownership rules (`CODEOWNERS` + `.worktree-relay.toml` `[ownership]`) with snapshot-bound `owner_signoffs`, merge gating (`409` until satisfied), automatic post-edit staleness invalidation, and `PR_EVIDENCE_<job_id>.md` end-to-end bundle generation.
* [x] Opt-in automatic Free-first fallback (`GET/PATCH /api/projects/{slug}/policy`, Workflow Studio policy toggle bar, mid-stage `429` interception emitting `route.auto_fallback_switched` and failing over strictly within eligible non-metered routes).
* [x] UI before/after screenshot review workflow (snapshot-bound PNG/JPEG/WebP upload & headless browser capture, authenticated image serving, interactive Before/After wipe comparison drawer, and `PR_EVIDENCE_<job_id>.md` screenshot embedding).
* [ ] **Future Phase (Deferred):** Custom domain HTTPS + self-hosted Headscale/DERP control plane (`vpn.yourdomain.com` with automated Let's Encrypt TLS certificates, replacing internal CA / plain WireGuard hub when ready).

### Delivered Artifacts
* **Backend Team Pilot Engine (`relay-py/`):**
  * `src/relay_py/engine/ownership.py` & `src/relay_py/routing/policy.py` — Last-match-wins `CODEOWNERS` parser, TOML `[[ownership.rules]]` evaluation against worktree changed files, and snapshot-bound freshness verification.
  * `src/relay_py/engine/screenshots.py` & `src/relay_py/config.py` — MIME/signature validation for `PNG`/`JPEG`/`WebP` uploads, base64 upload persistence under `screenshots_dir`, and Chromium/Playwright headless URL capture.
  * `src/relay_py/db/schema.sql`, `src/relay_py/db/repository.py`, `src/relay_py/db/__init__.py` — `owner_signoffs` and `screenshots` SQLite WAL tables and repository CRUD (`OwnerSignoffRecord`, `ScreenshotRecord`).
  * `src/relay_py/engine/projects.py`, `src/relay_py/api/routes_projects.py`, `src/relay_py/api/routes_jobs.py`, `src/relay_py/api/routes_threads.py`, `src/relay_py/engine/orchestrator.py`, `src/relay_py/engine/handoff.py`, `src/relay_py/engine/state_machine.py` — `GET/PATCH /api/projects/{slug}/policy`, `/api/jobs/{job_id}/ownership*`, `/api/jobs/{job_id}/screenshots*`, merge ownership gate (`409`), `route.auto_fallback_switched` audit event, `READY_FOR_PR -> VERIFYING` transition, and enriched `PR_EVIDENCE_<job_id>.md` sections.
  * `tests/test_phase3_team_pilot.py` — End-to-end Phase 3 test covering `CODEOWNERS` + `[[ownership.rules]]`, `PATCH /policy` (`auto_fallback=True` preserving `[fallbacks]`), mid-stage `429` auto-fallback switch, Before/After screenshot upload & image serving, `409` blocked merge -> `@design-lead` signoff -> post-edit staleness -> re-check -> `READY_FOR_PR` -> enriched `PR_EVIDENCE` -> merge.
* **Web PWA (`web/`):**
  * `src/types.ts`, `src/api.ts`, `src/components/Phase3Panels.tsx` — `ScreenshotsReviewPanel` (authenticated blob image loader, Before/After cards, interactive comparison range slider, upload & headless capture), `OwnershipSignoffPanel`, and `ProjectPolicyToggleBar`.
  * `src/components/WorkflowEditor.tsx`, `src/pages/ChatWorkspace.tsx` — Policy toggle bar in Workflow Studio (`Opt-in Auto Free-First Fallback` and `Require CODEOWNERS Sign-Off on Merge`) plus `Screenshots (...)` and `Ownership` inspector drawers in Chat Workspace.
  * `src/test/setup.ts`, `src/test/App.test.tsx` — Added `URL.createObjectURL` / `URL.revokeObjectURL` test shims and Vitest assertions covering policy toggling, ownership sign-off, and interactive Before/After wipe comparison.

### Automated Verification Ledger
* `cargo test --manifest-path /mnt/Data/projects/worktree-relay/supervisor-rs/Cargo.toml` — **Passed** (6 unit tests, 3 integration tests).
* `uv --project /mnt/Data/projects/worktree-relay/relay-py run ruff check /mnt/Data/projects/worktree-relay/relay-py/src /mnt/Data/projects/worktree-relay/relay-py/tests` — **Passed** (`All checks passed!`).
* `uv --project /mnt/Data/projects/worktree-relay/relay-py run pytest /mnt/Data/projects/worktree-relay/relay-py/tests -v` — **Passed on host** (`15 passed in 47.66s` with live `supervisor-rs` + `bwrap`; inside container sandbox `14 passed, 1 skipped` due to nested user-namespace restriction).
* `npm --prefix /mnt/Data/projects/worktree-relay/web test && npm --prefix /mnt/Data/projects/worktree-relay/web run build` — **Passed** (2 Vitest tests + `tsc -b && vite build` producing `web/dist/` and `dist/sw.js`).

### Manual Host-Shell Sign-Off Checklist (Phase 3)
* [ ] Edit a file protected by `CODEOWNERS` or `[[ownership.rules]]`, run checks, verify merge is blocked (`409`) until explicit owner sign-off is submitted, then confirm post-signoff edits mark ownership stale and require re-approval.
* [ ] Toggle **Opt-in Auto Free-First Fallback** in Workflow Studio, hit a simulated/real `429` mid-stage, and confirm automatic failover completes on an eligible free/included route and records `route.auto_fallback_switched`.
* [ ] Capture or upload Before & After UI screenshots, inspect the interactive wipe slider in the Chat inspector drawer, and review the generated `PR_EVIDENCE_<job_id>.md` bundle.

**Phase 3 Sign-Off:**
* Reviewer: `____________________`
* Date: `____________________`
* Notes: `____________________`

---

## Future Phases & Improvements Backlog (Post-Phase 3)

1. **Custom Domain HTTPS & Headscale/DERP Control Plane *(Deferred from Phase 2/3)*:** Support `vpn.yourdomain.com` with automated Let's Encrypt TLS certificates and self-hosted Headscale/DERP coordination replacing the plain WireGuard VPS hub + internal CA when domain infrastructure is desired.
2. **Local Model Thermal, System Usage & Kill/Unload Controls:** Surface live GPU/CPU temperature (`/sys/class/thermal`, `nvidia-smi` / `rocm-smi`), RAM/VRAM usage, and active runner load in the UI, with a 1-click switch to unload local model weights or stop the local inference daemon cleanly.
3. **Custom User-Defined Role Workflows & Typed Handoffs:** Extend Workflow Studio and `.worktree-relay.toml` so users can define arbitrary roles, prompts/responsibilities, and directed handoff chains (e.g., **Senior Architect** [spec analysis → architecture & tech-stack handoff] → **Peer Architect Reviewer** → **Senior Developer** [solution check, implementation plan & task breakdown] → **Junior Developer** [task execution, tests & final handoff]).
4. **Human-Friendly Review UX & Open-Source Offline TTS:** Upgrade human-in-the-loop approval/review screens with plain-English change digests, interactive plan reading, and optional offline Text-to-Speech playback powered by open-source local engines ([`rhasspy/piper`](https://github.com/rhasspy/piper) or [`hexgrad/kokoro`](https://github.com/hexgrad/kokoro)).
5. **Spec-Driven Open-Source Ecosystem Integration (`spec-kit` & Peers):** Evaluate importing templates, commands, and spec contracts from open-source repositories:
   * [`github/spec-kit`](https://github.com/github/spec-kit) (`Constitution → Specify → Plan → Tasks → Implement` artifacts: `constitution.md`, `spec.md`, `plan.md`, `tasks.md`).
   * [`Fission-AI/OpenSpec`](https://github.com/Fission-AI/OpenSpec) (brownfield delta specs).
   * [`spec-kitty/spec-kitty`](https://github.com/spec-kitty/spec-kitty) (Git worktree-native `spec → plan → tasks` workflow).
   * [`bmad-code-org/BMAD-METHOD`](https://github.com/bmad-code-org/BMAD-METHOD) (multi-role Agile agent personas such as Architect, PM, Dev, QA).
6. **Plan Node Verification Using Models:** Automated model-backed verification passes across planned workflow nodes before implementation starts.
7. **Optimistic Per-Role Model Suggestions:** Recommend suitable models dynamically for each workflow role based on task complexity and cost/tier.
8. **Token Monitor:** Real-time and per-stage token consumption tracking and reporting across providers and runs.
9. **Google Elephant-Goldfish Model Integration:** Add support/utilization for Google's Elephant-gold fish model in routing and execution adapters.
10. **Monthly Model Availability Checks & DB Sync:** Scheduled monthly verification of provider/model availability and deprecation/expiration, updating the persisted model catalog in SQLite.
11. **Interactive Plan Reader & Review Experience:** Dedicated interactive UI for reading, annotating, and reviewing generated implementation plans step-by-step.
12. **Security-Related Configuration:** Expanded security posture settings, policy hardening controls, and environment configuration UI.
