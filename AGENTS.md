# Worktree Relay — Repository Guidelines

## Architecture & Layout
- `supervisor-rs/` — Rust execution supervisor daemon (`bwrap` sandbox, cgroup v2 `cgroup.kill`, `portable-pty`, real-time secret redaction) over Unix Domain Socket JSON-RPC (`/run/user/$UID/worktree-relay.sock`).
- `relay-py/` — Python 3.12 + FastAPI + SQLite (WAL) control plane (`src/relay_py/`): state machine, single-writer worktree lock, `GIT_INDEX_FILE` snapshots, `HANDOFF.md` / `PR_EVIDENCE_<job_id>.md`, `SKILL.md` gating, Free-first router, loopback credential proxy, and provider adapters (Antigravity, Claude, Codex, Command Code, Gemini, optional Local Model).
- `web/` — Single responsive React + TypeScript PWA (`vite`, `tailwindcss`, `@git-diff-view/react`, `vite-plugin-pwa`).
- `deploy/` — `Caddyfile` (bound strictly to `10.100.0.1`) and `worktree-relay.service` systemd user unit.
- `docs/` — Product specification, system architecture, and implementation guide.

## Hard State & Security Invariants
1. **Single-Writer Lock:** Never start an active stage unless `jobs.locked_by_attempt_id IS NULL` and `supervisor-rs` confirms `0` live PIDs in the previous attempt's cgroup.
2. **Plan Approval Gate:** Editing a plan revision increments `version_num`, clears `approved_at`, and forces `AWAITING_PLAN_APPROVAL`. Never enter `IMPLEMENTING` without a valid approval.
3. **Snapshot-Bound Checks:** Compute `SNAPSHOT_SHA` with an isolated temporary `GIT_INDEX_FILE` (`git read-tree HEAD && git add -A && git write-tree`). Never mutate `.git/index`. Reject transitions to `REVIEWING` / `READY_FOR_PR` when `current_snapshot_sha != latest_passed_check.snapshot_sha`.
4. **Command Idempotency:** Mutating endpoints require `Idempotency-Key` and `expected_state_version`.
5. **Zero-Secret Sandbox & Generic Push:** Never inject raw API keys into sandboxed child environments; route hosted traffic through the loopback credential proxy. Never include repo names, file paths, code, or error details in Web Push payloads.
6. **Zero Unset-Default Bias & Free-First:** Keep role model defaults unset unless configured; keep `metered_allowance_usd = 0.0` unless explicitly raised or approved.

## Verification Commands
- Rust supervisor: `cd supervisor-rs && cargo test`
- Python control plane: `cd relay-py && uv run pytest`
- Web PWA: `cd web && npm test && npm run build`
