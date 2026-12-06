from __future__ import annotations

import shutil
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import httpx

if TYPE_CHECKING:
    from relay_py.engine.supervisor_client import SupervisorPort
from relay_py.routing.free_first import normalize_limit_reason
from relay_py.routing.policy import ResolvedPolicy


class RateLimitError(RuntimeError):
    """Normalized rate-limit / quota-exhaustion error raised by adapters."""

    def __init__(self, reason: str, message: str, status_code: int | None = 429) -> None:
        super().__init__(message)
        self.reason = reason
        self.status_code = status_code


@dataclass(frozen=True)
class ModelCapability:
    runtime_id: str
    model_id: str
    display_name: str
    can_edit_files: bool
    can_run_shell: bool
    can_read_only: bool
    supports_native_resume: bool
    reports_quota: bool
    enabled: bool = True
    disabled_reason: str | None = None


@dataclass(frozen=True)
class EntitlementStatus:
    account_id: str
    authorized: bool
    billing_mode: str  # "free" | "included" | "local" | "metered"
    quota_remaining: str = "Unknown"
    quota_reset_at: str = "Unknown"
    reason: str | None = None


@dataclass(frozen=True)
class AttemptContext:
    job_id: str
    attempt_id: str
    stage: str
    worktree_path: Path
    prompt: str
    model_id: str
    account_id: str
    policy_profile: str
    read_only: bool
    network_mode: str  # "local_only" | "standard"
    proxy_url: str | None = None
    proxy_token: str | None = None
    provider_session_id: str | None = None
    resuming_same_provider: bool = False
    handoff_md_path: Path | None = None
    cli_auth_profile: str | None = None
    extra_env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class NormalizedEvent:
    event_type: str  # "started" | "thought" | "tool_call" | "output" | "session" | "completed"
    message: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CancelReceipt:
    attempt_id: str
    killed: bool
    surviving_pids: list[int]


class ProviderAdapter(Protocol):
    runtime_id: str

    async def discover(self) -> list[ModelCapability]: ...

    async def check_entitlement(
        self, account_id: str, policy: ResolvedPolicy
    ) -> EntitlementStatus: ...

    def execute(self, ctx: AttemptContext) -> AsyncIterator[NormalizedEvent]: ...

    async def cancel(self, attempt_id: str) -> CancelReceipt: ...


def build_stage_prompt(ctx: AttemptContext) -> str:
    """Uses provider_session_id only when resuming on the exact same provider/account;
    otherwise injects HANDOFF.md context for cross-provider continuity."""
    if ctx.resuming_same_provider and ctx.provider_session_id:
        return ctx.prompt
    if ctx.handoff_md_path and ctx.handoff_md_path.is_file():
        handoff_text = ctx.handoff_md_path.read_text(encoding="utf-8")
        return f"{handoff_text}\n\n## Current Task\n{ctx.prompt}"
    return ctx.prompt


def which_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for candidate_dir in (Path("/usr/local/bin"), Path.home() / ".local" / "bin"):
        candidate = candidate_dir / name
        if candidate.is_file():
            return str(candidate)
    return None


async def fetch_json_safe(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any] | None:
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=5.0)
    try:
        resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None
    except httpx.HTTPError:
        return None
    finally:
        if owns:
            await client.aclose()


async def run_cli_in_supervisor(
    *,
    supervisor: SupervisorPort,
    ctx: AttemptContext,
    cmd: list[str],
    env: dict[str, str],
    use_pty: bool = False,
    cli_auth_profile: str | None = None,
) -> AsyncIterator[NormalizedEvent]:
    """Shared execution path for CLI agents inside supervisor-rs bwrap + cgroup v2."""
    async for raw in supervisor.run_sandboxed_stream(
        attempt_id=ctx.attempt_id,
        worktree_path=ctx.worktree_path,
        network_mode=ctx.network_mode,
        read_only=ctx.read_only,
        cmd=cmd,
        env=env,
        use_pty=use_pty,
        cli_auth_profile=cli_auth_profile or ctx.cli_auth_profile,
    ):
        ev_type = raw["type"]
        if ev_type == "started":
            yield NormalizedEvent(
                event_type="started",
                message=f"started {cmd[0]} in {raw.get('cgroup_name')}",
                data=raw,
            )
        elif ev_type == "output":
            text = str(raw.get("data", ""))
            limit_reason = normalize_limit_reason(message=text)
            if limit_reason is not None:
                raise RateLimitError(limit_reason, text.strip(), status_code=429)
            yield NormalizedEvent(event_type="output", message=text, data=raw)
        elif ev_type == "exited":
            code = raw.get("exit_code")
            if code not in (0, None):
                raise RuntimeError(f"CLI {cmd[0]} exited with code {code}")
            yield NormalizedEvent(
                event_type="completed",
                message=f"completed with exit_code={code}",
                data=raw,
            )


async def cancel_via_supervisor(
    supervisor: SupervisorPort, attempt_id: str
) -> CancelReceipt:
    receipt = await supervisor.kill_cgroup(attempt_id)
    return CancelReceipt(
        attempt_id=receipt.attempt_id,
        killed=receipt.killed,
        surviving_pids=receipt.surviving_pids,
    )
