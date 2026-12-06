from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from relay_py.engine.supervisor_client import SupervisorPort

from relay_py.adapters.base import (
    AttemptContext,
    CancelReceipt,
    EntitlementStatus,
    ModelCapability,
    NormalizedEvent,
    build_stage_prompt,
    cancel_via_supervisor,
    run_cli_in_supervisor,
    which_binary,
)
from relay_py.routing.policy import ResolvedPolicy


class CommandCodeAdapter:
    """Adapter for Command Code CLI (`cmd`), contained strictly inside supervisor-rs bwrap."""

    runtime_id = "command-code"

    def __init__(
        self,
        *,
        supervisor: SupervisorPort,
        binary_name: str | None = None,
        billing_mode: str = "included",
    ) -> None:
        self.supervisor = supervisor
        self.binary_name = binary_name or os.environ.get("COMMANDCODE_BIN", "cmd")
        self.default_billing_mode = billing_mode

    async def discover(self) -> list[ModelCapability]:
        installed = which_binary(self.binary_name) is not None
        reason = None if installed else f"Command Code CLI '{self.binary_name}' not found on PATH"
        return [
            ModelCapability(
                runtime_id=self.runtime_id,
                model_id="default",
                display_name="Command Code CLI",
                can_edit_files=True,
                can_run_shell=True,
                can_read_only=True,
                supports_native_resume=True,
                reports_quota=False,
                enabled=installed,
                disabled_reason=reason,
            )
        ]

    async def check_entitlement(
        self, account_id: str, policy: ResolvedPolicy
    ) -> EntitlementStatus:
        if policy.policy_profile == "local_only":
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="local_only policy blocks hosted Command Code routes",
            )
        if policy.allowed_accounts and account_id not in policy.allowed_accounts:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason=f"account '{account_id}' not in allowed_accounts",
            )
        if which_binary(self.binary_name) is None:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason=f"Command Code CLI '{self.binary_name}' not installed on PATH",
            )
        return EntitlementStatus(
            account_id=account_id,
            authorized=True,
            billing_mode=self.default_billing_mode,
        )

    async def execute(self, ctx: AttemptContext) -> AsyncIterator[NormalizedEvent]:
        prompt = build_stage_prompt(ctx)
        cmd = [self.binary_name, "-p", prompt]
        if not ctx.read_only:
            # Kernel bwrap enforces filesystem containment when --yolo is passed for write stages.
            cmd.append("--yolo")
        if ctx.resuming_same_provider and ctx.provider_session_id:
            cmd.extend(["--session", ctx.provider_session_id])

        env = dict(ctx.extra_env)
        if ctx.proxy_url and ctx.proxy_token:
            env["HTTP_PROXY"] = ctx.proxy_url
            env["X_RELAY_PROXY_TOKEN"] = ctx.proxy_token

        async for ev in run_cli_in_supervisor(
            supervisor=self.supervisor,
            ctx=ctx,
            cmd=cmd,
            env=env,
            use_pty=True,
            cli_auth_profile="command_code",
        ):
            yield ev

    async def cancel(self, attempt_id: str) -> CancelReceipt:
        return await cancel_via_supervisor(self.supervisor, attempt_id)
