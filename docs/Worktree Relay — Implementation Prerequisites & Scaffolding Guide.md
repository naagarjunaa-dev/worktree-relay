# **Worktree Relay — Implementation Prerequisites & Scaffolding Guide**

# **1\. Host Environment Prerequisites (Ubuntu Linux)**

Target host profile: Ubuntu Linux (16 GB RAM, `/mnt/Data` ext4 storage partition).

## **1.1 System Packages**

```
sudo apt update && sudo apt install -y \
  build-essential \
  pkg-config \
  libssl-dev \
  bubblewrap \
  git \
  sqlite3 \
  wireguard-tools \
  caddy
```

Verify `bubblewrap` is patched against CVE-2026-87766 (ensure the latest Ubuntu security package is installed).

## **1.2 Language Toolchains**

* **Rust (Stable):**

```
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
```

* **Python 3.12 \+ uv:**

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

* **Node.js 22 LTS:** Install via `nvm` or NodeSource to compile the React PWA into static assets served by FastAPI.

## **1.3 Provider Runtimes & Optional Local Inference**

* **Primary Coding & Orchestration Agents:**
  * **Antigravity:** `google-antigravity` Python SDK (bundled in `relay-py`) and/or `agy` CLI when installed.
  * **Claude:** `claude` CLI and/or `anthropic` SDK.
  * **Codex:** `codex` CLI and/or `openai` SDK.
  * **Command Code:** `cmd` CLI (when installed and authenticated via `cmd login`).
  * **Gemini:** `google-genai` SDK.
* **Local Inference (Optional):** Required only if routing stages to local models. Any OpenAI-compatible local server (`llama.cpp`, `vLLM`, `LM Studio`), Ollama (`http://127.0.0.1:11434/api/tags`), or Antigravity LiteRT (`LiteRTAgentConfig`) is supported. If no local runtime is active, local routes simply report unavailable without blocking hosted providers.

# **2\. Monorepo Structure**

```
worktree-relay/
├── docs/
│   ├── Worktree Relay — Product & Technical Specification (v1.0).md
│   ├── Worktree Relay — System Architecture Document (v1.0).md
│   └── Worktree Relay — Implementation Prerequisites & Scaffolding Guide.md
├── supervisor-rs/                  # Owned Rust Execution Supervisor
│   ├── Cargo.toml
│   └── src/
│       ├── main.rs                 # Unix socket JSON-RPC server
│       ├── sandbox.rs              # bwrap command builder & mount policy
│       ├── cgroup.rs               # cgroup v2 scope creation & atomic kill
│       ├── pty.rs                  # portable-pty interactive CLI wrapper
│       └── redactor.rs             # Streaming secret scrubber
├── relay-py/                       # Python Control Plane & Orchestrator
│   ├── pyproject.toml
│   └── src/
│       └── relay_py/
│           ├── __init__.py
│           ├── main.py             # FastAPI entrypoint
│           ├── db/
│           │   ├── schema.sql      # SQLite WAL DDL
│           │   └── repository.py   # Atomic state transitions & idempotency
│           ├── engine/
│           │   ├── state_machine.py # Lifecycle guards & lock checks
│           │   ├── worktree.py     # git worktree & isolated write-tree SHA
│           │   ├── handoff.py      # Deterministic HANDOFF.md & PR_EVIDENCE.md
│           │   └── skills.py       # SKILL.md discovery & capability matcher
│           ├── adapters/
│           │   ├── base.py         # Normalized Adapter Protocol
│           │   ├── antigravity.py  # google-antigravity SDK / agy CLI adapter
│           │   ├── claude.py       # Claude Agent SDK / claude CLI adapter
│           │   ├── codex.py        # Codex App Server / codex CLI adapter
│           │   ├── command_code.py # Command Code (cmd) CLI-in-bwrap adapter
│           │   ├── gemini.py       # Google GenAI SDK adapter
│           │   └── local.py        # Optional local model adapter (OpenAI-compat / Ollama / LiteRT)
│           ├── routing/
│           │   ├── policy.py       # Config precedence & repo allowlist gate
│           │   ├── free_first.py   # Zero-budget router & 429 interceptor
│           │   └── proxy.py        # Loopback credential-injecting proxy
│           └── api/
│               ├── routes_jobs.py  # Approve, stop, resume, switch_worker
│               ├── routes_devices.py # WireGuard device pairing & revocation
│               └── push.py         # Generic VAPID Web Push dispatcher
├── web/                            # Single Responsive React + TS PWA
│   ├── package.json
│   └── src/
│       ├── pages/                  # Dashboard, JobDetail, DiffView, Settings
│       └── sw.ts                   # Service worker for offline cache & push
└── deploy/
    ├── Caddyfile                   # HTTPS reverse proxy bound to WireGuard IP
    └── worktree-relay.service      # systemd user unit
```

## 3. Core Dependencies Manifest

### 3.1 supervisor-rs/Cargo.toml

```toml
[package]
name = "supervisor-rs"
version = "0.1.0"
edition = "2024"

[dependencies]
tokio = { version = "1", features = ["full"] }
serde = { version = "1", features = ["derive"] }
serde_json = "1"
portable-pty = "0.8"
nix = { version = "0.29", features = ["process", "signal"] }
regex = "1"
anyhow = "1"
```

## **3.2 relay-py/pyproject.toml**

```toml
[project]
name = "relay-py"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
    "fastapi>=0.165.1",
    "uvicorn[standard]>=0.55.0",
    "aiosqlite>=0.22.1",
    "pydantic>=2.14.4",
    "httpx>=0.29.0",
    "pywebpush>=2.5.0",
    "pyyaml>=6.0.4",
    "google-antigravity>=0.1.24",
    "google-genai>=3.7.0",
    "anthropic>=2.17.0",
    "openai>=3.63.0",
]
```

## **3.3 web/package.json (Key Packages)**

* `react`, `react-dom`, `typescript`, `vite`, `tailwindcss`  
* `@git-diff-view/react` (mobile-responsive unified/split code diff rendering)  
* `vite-plugin-pwa` (manifest \+ service worker registration)

# **4\. Network & Storage Configuration**

## **4.1 deploy/Caddyfile**

```
# Bind strictly to the WireGuard virtual IP (never 0.0.0.0)
https://10.100.0.1 {
    tls internal
    reverse_proxy 127.0.0.1:8000 {
        flush_interval -1
    }
}
```

## **4.2 Storage Layout on /mnt/Data**

```
mkdir -p /mnt/Data/worktree-relay/{worktrees,logs,db}
```

* **Database:** `/mnt/Data/worktree-relay/db/relay.sqlite`  
* **Worktrees:** `/mnt/Data/worktree-relay/worktrees/<job_id>`  
* **Redacted Check Logs:** `/mnt/Data/worktree-relay/logs/<job_id>/<check_id>.log`

# **5\. Phase 0 Execution Checklist (Build Order)**

* **Step 1 — Rust Supervisor Spine (`supervisor-rs`):**  
  * Listen on `/run/user/$UID/worktree-relay.sock`.  
  * Implement `run_sandboxed(worktree_path, network_mode, read_only, cmd)` wrapping `bwrap` inside a cgroup v2 scope.  
  * Implement `kill_cgroup(attempt_id)` and verify with a test script spawning nested child processes that 0 processes survive cancellation.  
* **Step 2 — Python State & Snapshot Core (`relay-py`):**  
  * Initialize SQLite with `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`.  
  * Implement `create_worktree()` and `compute_snapshot_sha()` using temporary `GIT_INDEX_FILE`.  
  * Implement `generate_handoff_md()` from database records.  
* **Step 3 — Adapter Contract & Probes:**  
  * Implement the normalized `Adapter` protocol and provider discovery/availability checks across Antigravity (`google-antigravity` / `agy`), Claude, Codex, Command Code (`cmd`), Gemini, and Local Models (OpenAI-compatible / Ollama / LiteRT, marking local routes unavailable cleanly if no local server is running).  
  * Route hosted SDK/CLI calls through the local loopback credential proxy.  
* **Step 4 — Phase 0 Exit Gate Verification:**  
  * Run a test job where Plan runs on Runtime A (e.g., Antigravity or Gemini), Implement starts on Runtime B (e.g., Claude, Codex, or Command Code), simulate a 429 mid-edit, verify cgroup cleanup \+ `HANDOFF.md` export, and finish the stage on an alternate eligible route (or local model if available).

