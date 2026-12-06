from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from google.antigravity import Agent, BuiltinTools, CapabilitiesConfig, LocalAgentConfig
from google.antigravity.models import DEFAULT_MODEL as AGY_SDK_DEFAULT_MODEL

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

READ_ONLY_TOOLS = [
    BuiltinTools.LIST_DIR,
    BuiltinTools.SEARCH_DIR,
    BuiltinTools.FIND_FILE,
    BuiltinTools.VIEW_FILE,
    BuiltinTools.FINISH,
]

WRITE_TOOLS = [
    *READ_ONLY_TOOLS,
    BuiltinTools.CREATE_FILE,
    BuiltinTools.EDIT_FILE,
    BuiltinTools.RUN_COMMAND,
]


class AntigravityAdapter:
    """Adapter for Antigravity via `google-antigravity` Python SDK or `agy` CLI."""

    runtime_id = "antigravity"

    def __init__(
        self,
        *,
        supervisor: SupervisorPort,
        mode: str = "auto",
        billing_mode: str = "included",
        agent_factory: Callable[[LocalAgentConfig], Any] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.supervisor = supervisor
        self.mode = mode
        self.default_billing_mode = billing_mode
        self._agent_factory = agent_factory or Agent
        self._http_client = http_client

    async def discover(self) -> list[ModelCapability]:
        sdk_ready = self._has_sdk_credentials()
        cli_ready = which_binary("agy") is not None
        session_ready = self._has_agy_session()
        enabled = sdk_ready or cli_ready or session_ready
        reason = None if enabled else "no Antigravity SDK credentials, OAuth session, or agy CLI found"

        discovered_ids: list[tuple[str, str]] = []
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if api_key:
            data = await fetch_json_safe(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": api_key},
                http_client=self._http_client,
            )
            if data:
                for item in data.get("models", []):
                    methods = item.get("supportedGenerationMethods", [])
                    if "generateContent" not in methods:
                        continue
                    raw_name = str(item.get("name", ""))
                    model_id = raw_name.removeprefix("models/")
                    if model_id:
                        label = str(item.get("displayName") or model_id)
                        discovered_ids.append((model_id, label))

        if not discovered_ids:
            sdk_default = str(AGY_SDK_DEFAULT_MODEL)
            discovered_ids.append((sdk_default, f"Antigravity Default ({sdk_default})"))
            if cli_ready or session_ready:
                discovered_ids.append(("default", "Antigravity CLI Active Model"))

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
            for model_id, label in discovered_ids
        ]

    async def check_entitlement(
        self, account_id: str, policy: ResolvedPolicy
    ) -> EntitlementStatus:
        if policy.policy_profile == "local_only":
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="local_only policy blocks hosted Antigravity routes",
            )
        if policy.allowed_accounts and account_id not in policy.allowed_accounts:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason=f"account '{account_id}' not in allowed_accounts",
            )
        cli_ready = which_binary("agy") is not None
        if self.mode == "cli" and not cli_ready:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="agy CLI binary not found on PATH",
            )
        if not (self._has_sdk_credentials() or cli_ready or self._has_agy_session()):
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="missing Antigravity OAuth session, agy CLI, or GEMINI_API_KEY",
            )
        return EntitlementStatus(
            account_id=account_id,
            authorized=True,
            billing_mode=self.default_billing_mode,
        )

    async def execute(self, ctx: AttemptContext) -> AsyncIterator[NormalizedEvent]:
        prompt = build_stage_prompt(ctx)
        use_cli = self.mode == "cli" or (
            self.mode == "auto" and not self._has_sdk_credentials() and which_binary("agy")
        )
        if use_cli:
            agy_bin = which_binary("agy") or "agy"
            cmd = [agy_bin, "--prompt", prompt]
            if ctx.model_id and ctx.model_id != "default":
                cmd.extend(["--model", ctx.model_id])
            env = dict(ctx.extra_env)
            if ctx.proxy_url and ctx.proxy_token:
                env["GEMINI_API_BASE_URL"] = ctx.proxy_url
                env["X_RELAY_PROXY_TOKEN"] = ctx.proxy_token
            async for ev in run_cli_in_supervisor(
                supervisor=self.supervisor,
                ctx=ctx,
                cmd=cmd,
                env=env,
                use_pty=True,
                cli_auth_profile="antigravity",
            ):
                yield ev
            return

        tools = READ_ONLY_TOOLS if ctx.read_only else WRITE_TOOLS
        cfg = LocalAgentConfig(
            model=ctx.model_id if ctx.model_id != "default" else str(AGY_SDK_DEFAULT_MODEL),
            workspaces=[str(ctx.worktree_path)],
            capabilities=CapabilitiesConfig(enabled_tools=tools),
            conversation_id=ctx.provider_session_id if ctx.resuming_same_provider else None,
        )
        yield NormalizedEvent(
            event_type="started",
            message=f"started Antigravity SDK agent ({ctx.model_id})",
            data={"attempt_id": ctx.attempt_id, "read_only": ctx.read_only},
        )
        try:
            async with self._agent_factory(cfg) as agent:
                response = await agent.chat(prompt)
                async for token in response:
                    yield NormalizedEvent(event_type="output", message=str(token))
        except Exception as exc:
            limit_reason = normalize_limit_reason(
                status_code=getattr(exc, "status_code", None),
                message=str(exc),
            )
            if limit_reason is not None:
                raise RateLimitError(limit_reason, str(exc)) from exc
            raise
        yield NormalizedEvent(event_type="completed", message="Antigravity run completed")

    async def cancel(self, attempt_id: str) -> CancelReceipt:
        return await cancel_via_supervisor(self.supervisor, attempt_id)

    @staticmethod
    def _has_sdk_credentials() -> bool:
        return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))

    @staticmethod
    def _has_agy_session() -> bool:
        home = Path.home()
        return (home / ".gemini" / "antigravity").is_dir() or (
            home / ".gemini" / "antigravity-cli"
        ).is_dir()
