from __future__ import annotations

import json
import os
import tomllib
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


class CodexAdapter:
    """Adapter for Codex CLI (ChatGPT OAuth) and OpenAI API via loopback proxy."""

    runtime_id = "codex"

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
        cli_ready = which_binary("codex") is not None
        api_key = os.environ.get("OPENAI_API_KEY")
        enabled = cli_ready or bool(api_key)
        reason = None if enabled else "codex CLI and OPENAI_API_KEY not found"

        models: list[tuple[str, str]] = []
        if api_key:
            data = await fetch_json_safe(
                "https://api.openai.com/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
                http_client=self._http_client,
            )
            if data:
                for item in data.get("data", []):
                    model_id = str(item.get("id", "")).strip()
                    if model_id and (
                        "codex" in model_id or model_id.startswith(("gpt-", "o1", "o3", "o4"))
                    ):
                        models.append((model_id, model_id))

        if not models:
            models.extend(self._read_codex_local_models())

        if not models:
            models.append(("default", "Codex CLI Default (Account Active)"))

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
                reason="local_only policy blocks hosted Codex routes",
            )
        if policy.allowed_accounts and account_id not in policy.allowed_accounts:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason=f"account '{account_id}' not in allowed_accounts",
            )
        if self.mode == "cli" and which_binary("codex") is None:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="codex CLI not found on PATH",
            )
        if self.mode == "api" and not os.environ.get("OPENAI_API_KEY"):
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="missing OPENAI_API_KEY",
            )
        return EntitlementStatus(
            account_id=account_id,
            authorized=True,
            billing_mode=self.default_billing_mode,
        )

    async def execute(self, ctx: AttemptContext) -> AsyncIterator[NormalizedEvent]:
        prompt = build_stage_prompt(ctx)
        if self.mode == "api":
            async for ev in self._execute_openai_api(ctx, prompt):
                yield ev
            return

        codex_bin = which_binary("codex") or "codex"
        sandbox_flag = "read-only" if ctx.read_only else "workspace-write"
        cmd = [codex_bin, "exec", "-s", sandbox_flag]
        if ctx.model_id and ctx.model_id != "default":
            cmd.extend(["--model", ctx.model_id])
        cmd.append(prompt)

        env = dict(ctx.extra_env)
        if ctx.proxy_url and ctx.proxy_token:
            env["OPENAI_BASE_URL"] = f"{ctx.proxy_url.rstrip('/')}/v1"
            env["X_RELAY_PROXY_TOKEN"] = ctx.proxy_token

        async for ev in run_cli_in_supervisor(
            supervisor=self.supervisor,
            ctx=ctx,
            cmd=cmd,
            env=env,
            use_pty=False,
            cli_auth_profile="codex",
        ):
            yield ev

    async def _execute_openai_api(
        self, ctx: AttemptContext, prompt: str
    ) -> AsyncIterator[NormalizedEvent]:
        if not ctx.proxy_url or not ctx.proxy_token:
            raise RuntimeError("Codex API execution requires loopback proxy_url and proxy_token")
        yield NormalizedEvent(
            event_type="started",
            message=f"started Codex Responses API ({ctx.model_id})",
        )
        owns = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=60.0)
        try:
            resp = await client.post(
                f"{ctx.proxy_url.rstrip('/')}/v1/chat/completions",
                headers={
                    "x-relay-proxy-token": ctx.proxy_token,
                    "content-type": "application/json",
                },
                json={
                    "model": ctx.model_id,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            if resp.status_code >= 400:
                limit_reason = normalize_limit_reason(resp.status_code, resp.text)
                if limit_reason is not None:
                    raise RateLimitError(limit_reason, resp.text, status_code=resp.status_code)
                resp.raise_for_status()
            payload = resp.json()
            text = (
                payload.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
            )
            if text:
                yield NormalizedEvent(event_type="output", message=text, data=payload)
            yield NormalizedEvent(event_type="completed", message="Codex API completed")
        finally:
            if owns:
                await client.aclose()

    async def cancel(self, attempt_id: str) -> CancelReceipt:
        return await cancel_via_supervisor(self.supervisor, attempt_id)

    @staticmethod
    def _read_codex_local_models() -> list[tuple[str, str]]:
        codex_dir = Path.home() / ".codex"
        results: list[tuple[str, str]] = []
        seen: set[str] = set()

        cfg_path = codex_dir / "config.toml"
        if cfg_path.is_file():
            try:
                cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
                cfg_model = cfg.get("model")
                if isinstance(cfg_model, str) and cfg_model.strip():
                    slug = cfg_model.strip()
                    seen.add(slug)
                    results.append((slug, f"Codex Configured ({slug})"))
            except (OSError, tomllib.TOMLDecodeError):
                pass

        cache_path = codex_dir / "models_cache.json"
        if cache_path.is_file():
            try:
                data = json.loads(cache_path.read_text(encoding="utf-8"))
                raw_models = data.get("models", []) if isinstance(data, dict) else []
                for item in raw_models:
                    if not isinstance(item, dict):
                        continue
                    if item.get("visibility") == "hide":
                        continue
                    slug = str(item.get("slug") or item.get("id") or "").strip()
                    if slug and slug not in seen:
                        seen.add(slug)
                        label = str(item.get("display_name") or slug)
                        results.append((slug, label))
            except (OSError, ValueError):
                pass

        return results
