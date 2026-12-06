from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from relay_py.engine.supervisor_client import SupervisorPort

import httpx

from relay_py.adapters.base import (
    AttemptContext,
    CancelReceipt,
    EntitlementStatus,
    ModelCapability,
    NormalizedEvent,
    build_stage_prompt,
    cancel_via_supervisor,
)
from relay_py.routing.policy import ResolvedPolicy

DEFAULT_LOCAL_OLLAMA_URL = "http://127.0.0.1:11434"


class LocalModelAdapter:
    """Optional vendor-neutral local model adapter (OpenAI-compatible / Ollama / LiteRT)."""

    runtime_id = "local-model"

    def __init__(
        self,
        *,
        supervisor: SupervisorPort,
        openai_base_url: str | None = None,
        ollama_base_url: str | None = None,
        litert_model_path: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.supervisor = supervisor
        self.openai_base_url = openai_base_url or os.environ.get("LOCAL_MODEL_BASE_URL")
        self.ollama_base_url = ollama_base_url or os.environ.get(
            "OLLAMA_BASE_URL", DEFAULT_LOCAL_OLLAMA_URL
        )
        self.litert_model_path = litert_model_path or os.environ.get("LOCAL_LITERT_MODEL_PATH")
        self._http_client = http_client

    async def discover(self) -> list[ModelCapability]:
        caps: list[ModelCapability] = []
        owns = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=3.0)
        try:
            if self.openai_base_url:
                caps.extend(await self._discover_openai_compat(client, self.openai_base_url))
            if self.ollama_base_url:
                caps.extend(await self._discover_ollama(client, self.ollama_base_url))
        finally:
            if owns:
                await client.aclose()

        if self.litert_model_path and Path(self.litert_model_path).exists():
            model_name = Path(self.litert_model_path).name
            caps.append(
                ModelCapability(
                    runtime_id=self.runtime_id,
                    model_id=model_name,
                    display_name=f"LiteRT ({model_name})",
                    can_edit_files=True,
                    can_run_shell=False,
                    can_read_only=True,
                    supports_native_resume=False,
                    reports_quota=False,
                    enabled=True,
                )
            )
        return caps

    async def check_entitlement(
        self, account_id: str, policy: ResolvedPolicy
    ) -> EntitlementStatus:
        if policy.allowed_accounts and account_id not in policy.allowed_accounts:
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode="local",
                reason=f"account '{account_id}' not in allowed_accounts",
            )
        discovered = await self.discover()
        if not any(cap.enabled for cap in discovered):
            return EntitlementStatus(
                account_id=account_id,
                authorized=False,
                billing_mode="local",
                reason="no local inference server or LiteRT model active",
            )
        return EntitlementStatus(
            account_id=account_id,
            authorized=True,
            billing_mode="local",
        )

    async def probe_tool_call(self, endpoint_url: str, model_id: str) -> bool:
        """Runs a synthetic 1-turn JSON tool-call capability probe against an OpenAI-compat endpoint."""
        owns = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=10.0)
        try:
            resp = await client.post(
                f"{endpoint_url.rstrip('/')}/chat/completions",
                json={
                    "model": model_id,
                    "messages": [{"role": "user", "content": "Call echo_probe with ok=true"}],
                    "tools": [
                        {
                            "type": "function",
                            "function": {
                                "name": "echo_probe",
                                "parameters": {
                                    "type": "object",
                                    "properties": {"ok": {"type": "boolean"}},
                                    "required": ["ok"],
                                },
                            },
                        }
                    ],
                },
            )
            if resp.status_code != 200:
                return False
            data = resp.json()
            msg = data.get("choices", [{}])[0].get("message", {})
            return bool(msg.get("tool_calls"))
        except httpx.HTTPError:
            return False
        finally:
            if owns:
                await client.aclose()

    async def execute(self, ctx: AttemptContext) -> AsyncIterator[NormalizedEvent]:
        prompt = build_stage_prompt(ctx)
        endpoint = self.openai_base_url or f"{self.ollama_base_url.rstrip('/')}/v1"
        yield NormalizedEvent(
            event_type="started",
            message=f"started local model ({ctx.model_id}) at {endpoint}",
        )
        owns = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=60.0)
        try:
            resp = await client.post(
                f"{endpoint.rstrip('/')}/chat/completions",
                json={
                    "model": ctx.model_id,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            payload = resp.json()
            text = payload.get("choices", [{}])[0].get("message", {}).get("content", "")
            if text:
                yield NormalizedEvent(event_type="output", message=text, data=payload)
            yield NormalizedEvent(event_type="completed", message="local model execution completed")
        finally:
            if owns:
                await client.aclose()

    async def cancel(self, attempt_id: str) -> CancelReceipt:
        return await cancel_via_supervisor(self.supervisor, attempt_id)

    async def _discover_openai_compat(
        self, client: httpx.AsyncClient, base_url: str
    ) -> list[ModelCapability]:
        try:
            resp = await client.get(f"{base_url.rstrip('/')}/models")
            if resp.status_code != 200:
                return []
            models = resp.json().get("data", [])
            return [
                ModelCapability(
                    runtime_id=self.runtime_id,
                    model_id=str(m["id"]),
                    display_name=f"Local ({m['id']})",
                    can_edit_files=True,
                    can_run_shell=True,
                    can_read_only=True,
                    supports_native_resume=False,
                    reports_quota=False,
                    enabled=True,
                )
                for m in models
                if "id" in m
            ]
        except httpx.HTTPError:
            return []

    async def _discover_ollama(
        self, client: httpx.AsyncClient, base_url: str
    ) -> list[ModelCapability]:
        try:
            resp = await client.get(f"{base_url.rstrip('/')}/api/tags")
            if resp.status_code != 200:
                return []
            models = resp.json().get("models", [])
            return [
                ModelCapability(
                    runtime_id=self.runtime_id,
                    model_id=str(m["name"]),
                    display_name=f"Ollama ({m['name']})",
                    can_edit_files=True,
                    can_run_shell=True,
                    can_read_only=True,
                    supports_native_resume=False,
                    reports_quota=False,
                    enabled=True,
                )
                for m in models
                if "name" in m
            ]
        except httpx.HTTPError:
            return []
