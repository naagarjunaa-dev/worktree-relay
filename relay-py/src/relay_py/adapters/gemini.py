from __future__ import annotations

import asyncio
import os
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from google.antigravity.models import DEFAULT_MODEL as GEMINI_SDK_DEFAULT_MODEL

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

CLI_MODEL_ALIASES = (
    ("auto", "Gemini CLI Auto (Subscription Default)"),
    ("pro", "Gemini CLI Pro"),
    ("flash", "Gemini CLI Flash"),
)


class GeminiAdapter:
    """Adapter for Gemini CLI (Google/Gemini Pro OAuth) and Gemini API via loopback proxy."""

    runtime_id = "gemini"

    def __init__(
        self,
        *,
        supervisor: SupervisorPort,
        mode: str = "auto",
        billing_mode: str = "included",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.supervisor = supervisor
        self.mode = mode
        self.default_billing_mode = billing_mode
        self._http_client = http_client

    async def discover(self) -> list[ModelCapability]:
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        cli_bin = which_binary("gemini")
        has_cli = cli_bin is not None
        has_oauth = (Path.home() / ".gemini").is_dir()
        enabled = bool(api_key or has_cli or has_oauth)
        reason = (
            None
            if enabled
            else "gemini CLI not found and GEMINI_API_KEY / GOOGLE_API_KEY not configured"
        )

        models: list[tuple[str, str]] = []
        if api_key:
            data = await fetch_json_safe(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": api_key},
                http_client=self._http_client,
            )
            if data:
                for item in data.get("models", []):
                    if "generateContent" not in item.get("supportedGenerationMethods", []):
                        continue
                    model_id = str(item.get("name", "")).removeprefix("models/")
                    if model_id:
                        models.append((model_id, str(item.get("displayName") or model_id)))

        if not models and cli_bin:
            cli_models = await self._discover_via_cli(cli_bin)
            models.extend((m, f"Gemini CLI ({m})") for m in cli_models)

        if not models:
            if has_cli or has_oauth:
                models.extend(CLI_MODEL_ALIASES)
            else:
                sdk_def = str(GEMINI_SDK_DEFAULT_MODEL)
                models.append((sdk_def, f"Gemini ({sdk_def})"))

        can_tool = bool(has_cli)
        return [
            ModelCapability(
                runtime_id=self.runtime_id,
                model_id=model_id,
                display_name=label,
                can_edit_files=can_tool,
                can_run_shell=can_tool,
                can_read_only=True,
                supports_native_resume=bool(has_cli),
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
                reason="local_only policy blocks hosted Gemini routes",
            )
        if policy.allowed_accounts and account_id not in policy.allowed_accounts:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason=f"account '{account_id}' not in allowed_accounts",
            )
        has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        has_cli = which_binary("gemini") is not None
        if self.mode == "api" and not has_key:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="missing GEMINI_API_KEY / GOOGLE_API_KEY",
            )
        if self.mode == "cli" and not has_cli:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="gemini CLI not found on PATH",
            )
        if not (has_key or has_cli):
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="neither gemini CLI OAuth nor GEMINI_API_KEY available",
            )
        return EntitlementStatus(
            account_id=account_id,
            authorized=True,
            billing_mode="free" if has_key and not has_cli else self.default_billing_mode,
        )

    async def execute(self, ctx: AttemptContext) -> AsyncIterator[NormalizedEvent]:
        prompt = build_stage_prompt(ctx)
        has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        gemini_bin = which_binary("gemini")
        use_cli = self.mode == "cli" or (
            self.mode == "auto" and gemini_bin is not None and not (has_key and ctx.proxy_url)
        )

        if use_cli:
            exe = gemini_bin or "gemini"
            approval_mode = "plan" if ctx.read_only else "yolo"
            cmd = [exe, "-p", prompt, "--approval-mode", approval_mode]
            if ctx.model_id and ctx.model_id != "auto":
                cmd.extend(["-m", ctx.model_id])
            if ctx.resuming_same_provider and ctx.provider_session_id:
                cmd.extend(["-r", ctx.provider_session_id])

            env = dict(ctx.extra_env)
            if ctx.proxy_url and ctx.proxy_token:
                env["GEMINI_API_BASE_URL"] = ctx.proxy_url
                env["X_RELAY_PROXY_TOKEN"] = ctx.proxy_token

            async for ev in run_cli_in_supervisor(
                supervisor=self.supervisor,
                ctx=ctx,
                cmd=cmd,
                env=env,
                use_pty=False,
                cli_auth_profile="gemini",
            ):
                yield ev
            return

        if not ctx.proxy_url or not ctx.proxy_token:
            raise RuntimeError("GeminiAdapter API execution requires loopback proxy_url and proxy_token")

        yield NormalizedEvent(
            event_type="started",
            message=f"started Gemini generateContent ({ctx.model_id})",
        )
        owns = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=60.0)
        try:
            resp = await client.post(
                f"{ctx.proxy_url.rstrip('/')}/v1beta/models/{ctx.model_id}:generateContent",
                headers={
                    "x-relay-proxy-token": ctx.proxy_token,
                    "content-type": "application/json",
                },
                json={"contents": [{"parts": [{"text": prompt}]}]},
            )
            if resp.status_code >= 400:
                limit_reason = normalize_limit_reason(resp.status_code, resp.text)
                if limit_reason is not None:
                    raise RateLimitError(limit_reason, resp.text, status_code=resp.status_code)
                resp.raise_for_status()
            payload = resp.json()
            candidates = payload.get("candidates", [])
            parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
            text = "".join(p.get("text", "") for p in parts)
            if text:
                yield NormalizedEvent(event_type="output", message=text, data=payload)
            yield NormalizedEvent(event_type="completed", message="Gemini execution completed")
        finally:
            if owns:
                await client.aclose()

    async def cancel(self, attempt_id: str) -> CancelReceipt:
        return await cancel_via_supervisor(self.supervisor, attempt_id)

    @staticmethod
    async def _discover_via_cli(cli_bin: str) -> list[str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                cli_bin,
                "--list-models",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        except (OSError, TimeoutError):
            return []
        if proc.returncode != 0:
            return []
        text = stdout.decode("utf-8", errors="replace")
        found = re.findall(r"\b(gemini-[A-Za-z0-9._-]+|auto|pro|flash)\b", text)
        deduped: list[str] = []
        for item in found:
            if item not in deduped:
                deduped.append(item)
        return deduped
