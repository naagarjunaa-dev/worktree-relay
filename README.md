# Worktree Relay

**Worktree Relay** is a self-hosted coding harness for developer-selected AI agents, mobile plan approvals, quota-safe provider switching, and recoverable handoffs. It pairs a Rust execution supervisor (`supervisor-rs`) using Linux `bubblewrap` namespaces and `cgroup v2` isolation with a Python/FastAPI control plane (`relay-py`) and a responsive desktop/mobile PWA (`web/`).

> **Project Status (Early Implementation)**
> - **`supervisor-rs/`**: Implemented core execution daemon (`bwrap` sandbox builder, `cgroup v2` / `systemd-run` / process-group supervision, `portable-pty`, streaming secret redactor, and Unix socket JSON-RPC server) with unit and integration tests.
> - **`relay-py/`**: Initialized Python 3.12+ project (`pyproject.toml` and `uv.lock` with dependencies configured); currently contains a placeholder entrypoint while control-plane modules are built out.
> - **`web/` & `deploy/`**: Directories exist as placeholders; frontend PWA and deployment unit files are not yet added (reference specs live in `docs/`).

---

## Key Features & Invariants

- **Single-Writer Worktree Isolation:** Only one active attempt may hold the lock on a Git worktree at a time; transitions require `jobs.locked_by_attempt_id IS NULL` and verified `0` live PIDs in the prior attempt's cgroup.
- **5-Layer Kernel Containment (`supervisor-rs`):** Executes agent commands inside unprivileged `bubblewrap` (`bwrap`) namespaces with read-only system mounts, scoped `/worktree` bind mounts, ephemeral `tmpfs` `$HOME`/`/tmp`, stripped provider API keys, and real-time regex secret redaction.
- **Atomic Process Cleanup:** Wraps each attempt in a dedicated `cgroup v2` scope (or process-group fallback) and terminates process trees atomically via `cgroup.kill` so no orphaned servers or test workers survive cancellation.
- **Plan Approval Gate:** Editing a plan revision increments `version_num`, clears `approved_at`, and forces `AWAITING_PLAN_APPROVAL` before entering `IMPLEMENTING`.
- **Snapshot-Bound Verification:** Computes `SNAPSHOT_SHA` using an isolated temporary `GIT_INDEX_FILE` (`git read-tree HEAD && git add -A && git write-tree`) without mutating `.git/index`; post-check edits invalidate prior check results.
- **Zero Unset-Default Bias & Free-First Routing:** Role model defaults stay unset until explicitly configured, and `metered_allowance_usd` defaults to `0.0`.
- **Recoverable Handoffs & Mobile Approvals:** Designed for deterministic `HANDOFF.md` / `PR_EVIDENCE_<job_id>.md` generation and remote control over WireGuard + Caddy HTTPS with generic lock-screen Web Push alerts (no repo names, paths, code, or error details in push payloads).

---

## Tech Stack

| Layer | Component | Stack |
| :--- | :--- | :--- |
| **Execution Plane** | `supervisor-rs/` | Rust (Edition 2024), `tokio`, `portable-pty`, `nix`, `regex`, `serde`/`serde_json`, `anyhow`, `bubblewrap` (`bwrap`), Linux `cgroup v2` |
| **Control Plane** | `relay-py/` | Python `>=3.12` (`uv`), FastAPI, Uvicorn, `aiosqlite` (SQLite WAL), Pydantic, `httpx`, `pywebpush`, `pyyaml`, provider SDKs (`google-antigravity`, `google-genai`, `anthropic`, `openai`) |
| **Client Layer** *(planned)* | `web/` | React, TypeScript, Vite, Tailwind CSS, `@git-diff-view/react`, `vite-plugin-pwa` |
| **Transport / Ops** *(planned)* | `deploy/` | WireGuard (`10.100.0.1`), Caddy (internal TLS reverse proxy), `systemd` user service |

---

## Prerequisites

Target host profile from the architecture & scaffolding docs: **Ubuntu Linux** (with cgroup v2 and unprivileged user namespaces enabled).

### 1. System Packages (Ubuntu / Debian)

```bash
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

- Verify `bubblewrap` is up to date with host security patches (see [Implementation Prerequisites & Scaffolding Guide](docs/Worktree%20Relay%20%E2%80%94%20Implementation%20Prerequisites%20%26%20Scaffolding%20Guide.md)).
- Verify `cgroup v2` is mounted on the host (`/sys/fs/cgroup/cgroup.controllers` exists) and `systemd-run --user` is available if using systemd user scopes.

### 2. Language Toolchains

- **Rust (Stable, supporting Rust 2024 edition):**
  ```bash
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
  ```
- **Python 3.12+ & `uv`:**
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- **Node.js 22 LTS & `npm`** *(required once `web/` PWA is scaffolded)*: install via `nvm` or NodeSource.

### 3. Provider Runtimes & Optional Local Inference

Depending on which runtimes you configure in `.worktree-relay.toml`:
- **Hosted SDKs / CLIs:** Antigravity (`google-antigravity` SDK / `agy` CLI), Claude (`anthropic` SDK / `claude` CLI), Codex (`openai` SDK / `codex` CLI), Command Code (`cmd` CLI), Gemini (`google-genai` SDK).
- **Local Inference (Optional):** Ollama (`http://127.0.0.1:11434`), any OpenAI-compatible local server (`llama.cpp`, `vLLM`, `LM Studio`), or Antigravity LiteRT.

---

## Getting Started (Local Setup)

### 1. Clone the Repository

```bash
git clone <your-repo-url> worktree-relay
cd worktree-relay
```

### 2. Prepare Host Storage Directories *(for full host runner layout)*

If following the documented `/mnt/Data` storage layout:

```bash
mkdir -p /mnt/Data/worktree-relay/{worktrees,logs,db}
```

### 3. Build & Run the Rust Execution Supervisor (`supervisor-rs`)

Build and run the test suite first:

```bash
cd supervisor-rs
cargo build
cargo test
```

Start the Unix Domain Socket JSON-RPC daemon:

```bash
cargo run --manifest-path supervisor-rs/Cargo.toml
```

Optionally pass an explicit socket path:

```bash
cargo run --manifest-path supervisor-rs/Cargo.toml -- --socket /tmp/worktree-relay.sock
```

By default, `supervisor-rs` resolves its socket path in this order:
1. `--socket <path>` CLI argument
2. `WORKTREE_RELAY_SOCK` environment variable
3. `$XDG_RUNTIME_DIR/worktree-relay.sock`
4. `/run/user/<uid>/worktree-relay.sock` (if `/run/user/<uid>` exists)
5. `/tmp/worktree-relay-<uid>.sock`

### 4. Set Up the Python Control Plane (`relay-py`)

Install Python dependencies into `relay-py/.venv` using `uv`:

```bash
cd relay-py
uv sync
```

Run the current placeholder entrypoint:

```bash
uv run relay-py
```

### 5. Web PWA (`web/`)

`web/` is currently an empty placeholder directory. Once the React + Vite PWA is scaffolded, install and build from `web/`:

```bash
cd web
npm install
npm test && npm run build
```

---

## Architecture & Project Structure

```text
worktree-relay/
├── .gitignore
├── .worktree-relay.toml             # Repository policy, role defaults (unset), checks & skills
├── AGENTS.md                        # Repository engineering guidelines & hard invariants
├── docs/
│   ├── Worktree Relay — Implementation Prerequisites & Scaffolding Guide.md
│   ├── Worktree Relay — Product & Technical Specification (v1.0).md
│   └── Worktree Relay — System Architecture Document (v1.0).md
├── supervisor-rs/                   # Rust execution supervisor daemon
│   ├── Cargo.toml
│   ├── Cargo.lock
│   ├── src/
│   │   ├── main.rs                  # Socket path resolution & server startup
│   │   ├── lib.rs
│   │   ├── server.rs                # Unix domain socket JSON-RPC 2.0 server
│   │   ├── protocol.rs              # Request/response/notification schemas
│   │   ├── sandbox.rs               # bwrap command builder & env sanitization
│   │   ├── cgroup.rs                # systemd user scope / cgroup v2 / process-group control
│   │   ├── pty.rs                   # portable-pty interactive terminal session wrapper
│   │   └── redactor.rs              # Streaming stdout/stderr secret scrubber
│   └── tests/
│       └── supervisor_rpc.rs        # Socket RPC, redaction, PTY & cgroup kill tests
├── relay-py/                        # Python 3.12+ control plane (scaffolded)
│   ├── .python-version
│   ├── pyproject.toml
│   ├── uv.lock
│   └── src/relay_py/__init__.py
├── web/                             # Responsive React + TS PWA (planned)
└── deploy/                          # Caddyfile & systemd user unit (planned)
```

### Supervisor IPC (`supervisor-rs` JSON-RPC 2.0)

`supervisor-rs` accepts newline-delimited JSON-RPC 2.0 requests over its Unix Domain Socket:

| Method | Purpose |
| :--- | :--- |
| `ping` | Health check and capability/backend inspection |
| `run_sandboxed` | Spawn a command (with optional `bwrap` and `portable-pty`) inside an attempt cgroup |
| `kill_cgroup` | Atomically terminate an attempt's cgroup/process tree and verify `0` live PIDs |
| `cgroup_status` | Query live PID count and status for an `attempt_id` |
| `write_pty` | Write input bytes to an active PTY-backed attempt |

---

## Configuration & Environment

### Policy Precedence

Configuration resolves in strict descending order:
1. Per-run UI/API override
2. Repository policy ([`.worktree-relay.toml`](.worktree-relay.toml))
3. Personal defaults (`~/.config/worktree-relay/config.toml`)
4. System baseline (all role models unset; `metered_allowance_usd = 0.0`)

### Repository Policy (`.worktree-relay.toml`)

```toml
policy_profile = "standard" # "standard" | "local_only"
allowed_accounts = []
free_first = true
metered_allowance_usd = 0.0
auto_fallback = false

[roles]
# Intentionally unset by default; configure per developer or per run
# plan = { runtime = "antigravity", model = "gemini-2.5-pro", account = "work-agy" }
# implement = { runtime = "claude", model = "claude-sonnet-4-6", account = "work-claude" }
# verify = { runtime = "codex", model = "gpt-5-codex", account = "work-codex" }
# review = { runtime = "command-code", model = "default", account = "work-cmd" }
# fallback = { runtime = "local-model", model = "qwen3.5:4b", account = "local-endpoint" }

[checks]
commands = [
  "cargo test --manifest-path supervisor-rs/Cargo.toml",
  "uv --project relay-py run pytest",
]

[skills]
paths = [".agents/skills", "~/.agents/skills"]
```

### Supervisor Environment Variables

| Variable | Description | Default |
| :--- | :--- | :--- |
| `WORKTREE_RELAY_SOCK` | Override Unix Domain Socket path for `supervisor-rs` | `$XDG_RUNTIME_DIR/worktree-relay.sock` or `/run/user/$UID/worktree-relay.sock` |
| `XDG_RUNTIME_DIR` | Standard runtime directory used when `WORKTREE_RELAY_SOCK` is unset | Host environment |
| `WORKTREE_RELAY_CGROUP_ROOT` | Optional direct cgroup v2 directory path (uses `DirectCgroupV2` backend if `<root>/cgroup.procs` exists) | Auto-detect (`systemd --user` scope or process-group fallback) |

**Sandbox Env Isolation:** `supervisor-rs/src/sandbox.rs` sets a minimal sanitized environment (`PATH`, `HOME=/home/sandbox`, `TERM=xterm-256color`, `LANG=C.UTF-8`) and explicitly strips secret variables (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `CODEX_API_KEY`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, `GH_TOKEN`, `GITHUB_TOKEN`) from child environments.

---

## Testing & Verification

Standard repository verification commands (from `AGENTS.md`):

- **Rust Supervisor:**
  ```bash
  cd supervisor-rs && cargo test
  ```
- **Python Control Plane** *(once `pytest` and tests are added to `relay-py/`)*:
  ```bash
  cd relay-py && uv run pytest
  ```
- **Web PWA** *(once `web/` is populated)*:
  ```bash
  cd web && npm test && npm run build
  ```

---

## Deployment

No production deployment manifests are checked into `deploy/` yet. The target deployment model documented in [docs/Worktree Relay — System Architecture Document (v1.0).md](docs/Worktree%20Relay%20%E2%80%94%20System%20Architecture%20Document%20%28v1.0%29.md) binds Caddy strictly to the WireGuard interface IP (`https://10.100.0.1` with `tls internal`, proxying to `127.0.0.1:8000`) and runs the host services under a `systemd` user unit (`worktree-relay.service`).

---

## Troubleshooting

- **`bwrap` fails to create user namespaces on Ubuntu 24.04+:** Ubuntu AppArmor may restrict unprivileged user namespaces for `bwrap`. Verify `bwrap --ro-bind /usr /usr /bin/true` works on your host and configure an AppArmor profile for `/usr/bin/bwrap` if restricted.
- **`systemd-run --user` unavailable (e.g., inside containers or non-systemd shells):** `supervisor-rs` automatically falls back to `ProcessGroupFallback` (or `DirectCgroupV2` when `WORKTREE_RELAY_CGROUP_ROOT` is set and writable).
- **Socket permission / stale socket errors:** Ensure the parent directory (`/run/user/$UID` or `$XDG_RUNTIME_DIR`) exists and is writable by the current user, or pass `--socket /tmp/worktree-relay.sock`.

---

## Documentation Index

- [AGENTS.md](AGENTS.md) — Repository layout, hard invariants, and verification commands
- [Product & Technical Specification (v1.0)](docs/Worktree%20Relay%20%E2%80%94%20Product%20%26%20Technical%20Specification%20%28v1.0%29.md)
- [System Architecture Document (v1.0)](docs/Worktree%20Relay%20%E2%80%94%20System%20Architecture%20Document%20%28v1.0%29.md)
- [Implementation Prerequisites & Scaffolding Guide](docs/Worktree%20Relay%20%E2%80%94%20Implementation%20Prerequisites%20%26%20Scaffolding%20Guide.md)
