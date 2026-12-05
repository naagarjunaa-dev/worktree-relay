# **Worktree Relay — System Architecture Document (v1.0)**

# **1\. Architectural Overview**

Worktree Relay uses a self-owned hybrid architecture designed for minimal RAM overhead (\< 100 MB idle), strong kernel-level containment, and zero third-party daemon dependencies:

* **Client Layer (Responsive PWA):** A single React \+ TypeScript web application served locally to desktop browsers (`127.0.0.1`) and remotely to mobile browsers (`10.100.0.1`) over a private WireGuard VPN terminated with Caddy HTTPS.  
* **Control Plane (`relay-py` — Python 3.12 \+ FastAPI):** Owns the SQLite WAL datastore, job/attempt state machine, single-writer worktree lock manager, Free-first router, local credential proxy, `HANDOFF.md` generator, and pluggable AI provider/CLI adapters (Antigravity, Claude, Codex, Command Code, Gemini, and Local Models).  
* **Execution Plane (`supervisor-rs` — Owned Rust Binary):** A lightweight (\~10 MB RAM) Rust daemon communicating with `relay-py` over a local Unix Domain Socket (JSON-RPC). It manages bubblewrap (`bwrap`) namespaces, Linux Cgroups v2 lifecycles, PTYs (`portable-pty`), and real-time secret redaction.

# **2\. Client Architecture Decision: Single Responsive PWA**

Worktree Relay standardizes on a single Responsive Progressive Web App (PWA) served directly by the runner rather than separate native mobile or Electron desktop apps:

* **Private WireGuard Routing:** Mobile Chrome and Safari connect directly to `https://10.100.0.1` over WireGuard without public internet exposure or App Store review blockers.  
* **Lock-Screen Alerts:** Standard Web Push (VAPID) delivers background lock-screen notifications without third-party relay backends.  
* **Zero Extra RAM:** Uses the browser already running on the host machine, keeping host RAM free for builds, tests, or optional local models.  
* **Single Codebase:** Desktop and mobile views share one React \+ TypeScript bundle packaged inside the runner release.

# **3\. System Topology**

| Tier | Component | Responsibilities & Protocol Boundary |
| :---- | :---- | :---- |
| **Client Layer** | Desktop (`127.0.0.1:8000`)Mobile (`https://10.100.0.1`) | REST \+ SSE over WireGuard \+ Caddy HTTPS |
| **Control Plane** | `relay-py` (Python 3.12, FastAPI, SQLite WAL) | \* Mobile & Auth Gateway: Device pairing/revocation, idempotency & state guard, Web Push VAPID.\* State & Concurrency: Plan \-\> Approve \-\> Implement \-\> Verify \-\> Review state machine, single-writer lock per worktree, isolated `GIT_INDEX_FILE` snapshots.\* Policy Routing & Security: Free-first policy router, repo allowlist gate, \$0 metered budget guard, 429/quota interceptor, local loopback credential proxy.\* Integrations: Provider SDK & CLI adapters (Antigravity, Claude, Codex, Command Code, Gemini, optional Local Model), markdown evidence generator (`HANDOFF.md`, `PR_EVIDENCE.md`). |
| **IPC Boundary** | Local Unix Domain Socket | Bidirectional JSON-RPC stream |
| **Execution Plane** | `supervisor-rs` (Rust Daemon, \~10 MB RAM) | \* Sandboxing: Spawns unprivileged `bwrap` namespaces and binds Linux Cgroups v2 units.\* Process Control: PTY management (`portable-pty`) and atomic tree termination via `cgroup.kill`.\* Stream Scrubbing: Real-time regex redaction on stdout/stderr before writing to disk. |
| **Sandbox Boundary** | Kernel Isolation (`bwrap` per Attempt) | \* Read-only root system mounts (`/usr`, `/bin`, `/lib`, `/etc/ssl`).\* Scoped read-write directory restricted strictly to `/mnt/Data/worktrees/<job_id>`.\* Ephemeral tmpfs `$HOME` hiding sensitive host configs (`~/.ssh`, `~/.aws`, `~/.gnupg`).\* Network isolation: `--unshare-net` (local-only) or controlled runner egress proxy. |

# **4\. Five-Layer Security & Terminal Containment Architecture**

Because coding agents execute arbitrary shell commands and test suites, security is enforced at the Linux kernel boundary rather than via prompt rules:

## **Layer 1: Kernel Filesystem & Namespace Isolation (bubblewrap)**

Every attempt runs inside an unprivileged `bwrap` sandbox:

* **Read-Only System Mounts:** `--ro-bind /usr /usr`, `--ro-bind /bin /bin`, `--ro-bind /lib /lib`, `--ro-bind /etc/ssl /etc/ssl`.  
* **Scoped Worktree Mount:** `--bind /mnt/Data/worktrees/<job_id> /worktree` (sole read-write directory).  
* **Credential Directory Masking:** `--tmpfs /home/sandbox` and `--tmpfs /tmp` ensure `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh`, and sibling Git repositories do not exist inside the sandbox filesystem.  
* **PID & IPC Isolation:** `--unshare-pid` and `--die-with-parent` prevent sandboxed processes from inspecting or signaling host daemons.

## **Layer 2: Atomic Cgroup v2 Process Supervision**

`supervisor-rs` places each spawned sandbox into a dedicated systemd/cgroup v2 unit (`worktree-relay-attempt-<id>.scope`). When an attempt finishes, hits a rate limit, or is canceled from mobile, supervisor-rs writes 1 to `cgroup.kill` and verifies `cgroup.procs` is empty before returning control to `relay-py`. This eliminates orphaned background servers or test workers.

## **Layer 3: Zero-Secret Environment & Loopback Credential Proxy**

* Child processes receive a minimal sanitized environment (`PATH`, `HOME=/home/sandbox`, `TERM=xterm-256color`). No `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, or `OPENAI_API_KEY` variables are ever injected.  
* Hosted SDKs and CLI agents inside the sandbox point their base URLs to a runner-managed loopback proxy (`127.0.0.1:<ephemeral_port>`). Before forwarding a request upstream, the proxy verifies that `(job_id, account_id)` passes the repository's `allowed_accounts` policy and injects the real `Authorization` header in memory.

## **Layer 4: Network Namespace & Egress Enforcement**

* **`local_only` Policy:** `bwrap` runs with `--unshare-net` and optional local Unix-socket/loopback forwarders connected to configured local inference endpoints (e.g., Ollama on `127.0.0.1:11434`, an OpenAI-compatible local server, or on-device LiteRT). Outbound internet access is physically impossible.  
* **`standard` Policy:** Traffic exits through a domain-allowlisted HTTP/SOCKS egress proxy managed by the runner, blocking raw IP connections and unauthorized exfiltration hosts.  
* **Read-Only Roles (Plan, Review):** Mounted with `--ro-bind /mnt/Data/worktrees/<job_id> /worktree` so reviewers cannot mutate code.

## **Layer 5: Real-Time Secret Redaction**

`supervisor-rs` passes all stdout and stderr byte streams through a compiled regex scrubber that masks known environment secrets, `.env` values, bearer tokens, and high-entropy API key patterns before writing logs to disk or assembling `HANDOFF.md`.

# **5\. Deterministic Worktree Snapshot Mechanism**

To verify check freshness and capture partial progress on quota limits without mutating the repository's working `.git/index` or copying multi-gigabyte build folders:

```
TMP_INDEX=$(mktemp /tmp/wr-idx.XXXXXX)
trap 'rm -f "$TMP_INDEX"' EXIT
GIT_INDEX_FILE="$TMP_INDEX" git read-tree HEAD
GIT_INDEX_FILE="$TMP_INDEX" git add -A
SNAPSHOT_SHA=$(GIT_INDEX_FILE="$TMP_INDEX" git write-tree)
```

* Captures tracked modifications, deletions, and non-ignored untracked files while automatically honoring `.gitignore`.  
* Produces a 40-character Git tree SHA in \~20–50 ms.  
* Stored on `attempts.start_snapshot_sha`, `attempts.end_snapshot_sha`, and `check_results.snapshot_sha`.

# **6\. Mobile Connectivity & Alerting Architecture**

1. **WireGuard Kernel Tunnel (ChaCha20-Poly1305 UDP):** Traverses mobile CGNAT and home broadband NAT between the phone and Ubuntu host (`wg0: 10.100.0.1`).  
2. **Caddy Reverse Proxy:** Binds strictly to `10.100.0.1:443` with internal TLS, making the runner invisible to both the public internet and the local home LAN.  
3. **FastAPI Control Plane:** Validates the device bearer token, WireGuard source IP, and `Idempotency-Key` before mutating job state.  
4. **Generic Web Push (VAPID):** Sends lock-screen alerts without exposing repository names, code, or error details; when offline, the PWA renders the last synced status with mutating actions disabled.

