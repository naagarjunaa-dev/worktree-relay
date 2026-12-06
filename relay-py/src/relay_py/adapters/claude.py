from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from relay_py.adapters.base import (
    AttemptContext,
    CancelReceipt,
    EntitlementStatus,
    ModelCapability,
    NormalizedEvent,
    RateLimitError,
    build_stage_prompt,
    cancel_via_supervisor,
    fetch_json_safe,
    run_cli_in_supervisor,
    which_binary,
)
from relay_py.routing.free_first import normalize_limit_reason
from relay_py.routing.policy import ResolvedPolicy

if TYPE_CHECKING:
    from relay_py.engine.supervisor_client import SupervisorPort

CLAUDE_CLI_ALIASES = (
    ("default", "Claude CLI Default (Subscription Active)"),
    ("sonnet", "Claude CLI Sonnet (Latest Alias)"),
    ("opus", "Claude CLI Opus (Latest Alias)"),
    ("haiku", "Claude CLI Haiku (Latest Alias)"),
)


class ClaudeAdapter:
    """Adapter for Claude CLI (OAuth subscription) and Anthropic Messages API via loopback proxy."""

    runtime_id = "claude"

    def __init__(
        self,
        *,
        supervisor: SupervisorPort,
        mode: str = "cli",
        billing_mode: str = "included",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.supervisor = supervisor
        self.mode = mode
        self.default_billing_mode = billing_mode
        self._http_client = http_client

    async def discover(self) -> list[ModelCapability]:
        cli_ready = which_binary("claude") is not None
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        enabled = cli_ready or bool(api_key)
        reason = None if enabled else "claude CLI and ANTHROPIC_API_KEY not found"

        models: list[tuple[str, str]] = []
        if api_key:
            data = await fetch_json_safe(
                "https://api.anthropic.com/v1/models",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                },
                http_client=self._http_client,
            )
            if data:
                for item in data.get("data", []):
                    model_id = str(item.get("id", "")).strip()
                    if model_id:
                        models.append((model_id, str(item.get("display_name") or model_id)))

        if not models:
            configured = self._read_claude_configured_model()
            if configured:
                models.append((configured, f"Claude Configured ({configured})"))
            models.extend(CLAUDE_CLI_ALIASES)

        return [
            ModelCapability(
                runtime_id=self.runtime_id,
                model_id=model_id,
                display_name=label,
                can_edit_files=True,
                can_run_shell=True,
                can_read_only=True,
                supports_native_resume=True,
                reports_quota=False,
                enabled=enabled,
                disabled_reason=reason,
            )
            for model_id, label in models
        ]

    async def check_entitlement(
        self, account_id: str, policy: ResolvedPolicy
    ) -> EntitlementStatus:
        if policy.policy_profile == "local_only":
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="local_only policy blocks hosted Claude routes",
            )
        if policy.allowed_accounts and account_id not in policy.allowed_accounts:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason=f"account '{account_id}' not in allowed_accounts",
            )
        if self.mode == "cli" and which_binary("claude") is None:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="claude CLI not found on PATH",
            )
        if self.mode == "api" and not os.environ.get("ANTHROPIC_API_KEY"):
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="missing ANTHROPIC_API_KEY",
            )
        return EntitlementStatus(
            account_id=account_id,
            authorized=True,
            billing_mode=self.default_billing_mode,
        )

    async def execute(self, ctx: AttemptContext) -> AsyncIterator[NormalizedEvent]:
        prompt = build_stage_prompt(ctx)
        if self.mode == "api":
            async for ev in self._execute_messages_api(ctx, prompt):
                yield ev
            return

        claude_bin = which_binary("claude") or "claude"
        cmd = [claude_bin, "-p", prompt, "--output-format", "text"]
        if ctx.model_id and ctx.model_id != "default":
            cmd.extend(["--model", ctx.model_id])
        if ctx.read_only:
            cmd.extend(["--permission-mode", "plan"])
        if ctx.resuming_same_provider and ctx.provider_session_id:
            cmd.extend(["--resume", ctx.provider_session_id])

        env = dict(ctx.extra_env)
        if ctx.proxy_url and ctx.proxy_token:
            env["ANTHROPIC_BASE_URL"] = ctx.proxy_url
            env["X_RELAY_PROXY_TOKEN"] = ctx.proxy_token

        async for ev in run_cli_in_supervisor(
            supervisor=self.supervisor,
            ctx=ctx,
            cmd=cmd,
            env=env,
            use_pty=False,
            cli_auth_profile="claude",
        ):
            yield ev

    async def _execute_messages_api(
        self, ctx: AttemptContext, prompt: str
    ) -> AsyncIterator[NormalizedEvent]:
        if not ctx.proxy_url or not ctx.proxy_token:
            raise RuntimeError("Claude API execution requires loopback proxy_url and proxy_token")
        yield NormalizedEvent(
            event_type="started",
            message=f"started Claude Messages API ({ctx.model_id})",
        )
        owns = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=60.0)
        try:
            resp = await client.post(
                f"{ctx.proxy_url.rstrip('/')}/v1/messages",
                headers={
                    "x-relay-proxy-token": ctx.proxy_token,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": ctx.model_id,
                    "max_tokens": 2048,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            if resp.status_code >= 400:
                limit_reason = normalize_limit_reason(resp.status_code, resp.text)
                if limit_reason is not None:
                    raise RateLimitError(limit_reason, resp.text, status_code=resp.status_code)
                resp.raise_for_status()
            payload = resp.json()
            text = "".join(
                block.get("text", "")
                for block in payload.get("content", [])
                if block.get("type") == "text"
            )
            if text:
                yield NormalizedEvent(event_type="output", message=text, data=payload)
            yield NormalizedEvent(event_type="completed", message="Claude API completed")
        finally:
            if owns:
                await client.aclose()

    async def cancel(self, attempt_id: str) -> CancelReceipt:
        return await cancel_via_supervisor(self.supervisor, attempt_id)

    @staticmethod
    def _read_claude_configured_model() -> str | None:
        settings_path = Path.home() / ".claude" / "settings.json"
        if not settings_path.is_file():
            return None
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        model = data.get("model") if isinstance(data, dict) else None
        return str(model).strip() if model else None
