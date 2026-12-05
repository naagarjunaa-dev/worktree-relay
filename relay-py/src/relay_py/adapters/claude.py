from __future__ import annotations

import os
from collections.abc import AsyncIterator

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
    run_cli_in_supervisor,
    which_binary,
)
from relay_py.engine.supervisor_client import SupervisorPort
from relay_py.routing.free_first import normalize_limit_reason
from relay_py.routing.policy import ResolvedPolicy

DEFAULT_CLAUDE_MODELS = (
    ("claude-sonnet-4-6", "Claude Sonnet 4.6"),
    ("claude-opus-4-6", "Claude Opus 4.6"),
    ("claude-haiku-4-5", "Claude Haiku 4.5"),
)


class ClaudeAdapter:
    """Adapter for Claude CLI (`claude`) and Anthropic Messages API via loopback proxy."""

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
        api_ready = bool(os.environ.get("ANTHROPIC_API_KEY"))
        enabled = cli_ready or api_ready
        reason = None if enabled else "claude CLI and ANTHROPIC_API_KEY not found"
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
            for model_id, label in DEFAULT_CLAUDE_MODELS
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

        cmd = ["claude", "-p", prompt, "--model", ctx.model_id, "--output-format", "text"]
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
