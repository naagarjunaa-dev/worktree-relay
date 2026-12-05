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
)
from relay_py.engine.supervisor_client import SupervisorPort
from relay_py.routing.free_first import normalize_limit_reason
from relay_py.routing.policy import ResolvedPolicy

DEFAULT_GEMINI_MODELS = (
    ("gemini-2.5-pro", "Gemini 2.5 Pro"),
    ("gemini-2.5-flash", "Gemini 2.5 Flash"),
)


class GeminiAdapter:
    """Adapter for Gemini API routed through the host loopback credential proxy."""

    runtime_id = "gemini"

    def __init__(
        self,
        *,
        supervisor: SupervisorPort,
        billing_mode: str = "free",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.supervisor = supervisor
        self.default_billing_mode = billing_mode
        self._http_client = http_client

    async def discover(self) -> list[ModelCapability]:
        has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        reason = None if has_key else "GEMINI_API_KEY / GOOGLE_API_KEY not configured"
        return [
            ModelCapability(
                runtime_id=self.runtime_id,
                model_id=model_id,
                display_name=label,
                can_edit_files=False,
                can_run_shell=False,
                can_read_only=True,
                supports_native_resume=False,
                reports_quota=False,
                enabled=has_key,
                disabled_reason=reason,
            )
            for model_id, label in DEFAULT_GEMINI_MODELS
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
        if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode=self.default_billing_mode,
                reason="missing GEMINI_API_KEY / GOOGLE_API_KEY",
            )
        return EntitlementStatus(
            account_id=account_id,
            authorized=True,
            billing_mode=self.default_billing_mode,
        )

    async def execute(self, ctx: AttemptContext) -> AsyncIterator[NormalizedEvent]:
        if not ctx.proxy_url or not ctx.proxy_token:
            raise RuntimeError("GeminiAdapter execution requires loopback proxy_url and proxy_token")

        prompt = build_stage_prompt(ctx)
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
