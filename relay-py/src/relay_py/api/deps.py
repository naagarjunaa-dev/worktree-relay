from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field

from relay_py.adapters.base import ProviderAdapter
from relay_py.config import RelaySettings
from relay_py.db.repository import DeviceRecord, RelayRepository
from relay_py.engine.orchestrator import EventBus, JobOrchestrator
from relay_py.engine.state_machine import JobStateMachine
from relay_py.engine.supervisor_client import SupervisorPort
from relay_py.routing.proxy import LoopbackCredentialProxy

LOCAL_DESKTOP_DEVICE_ID = "local-desktop"


@dataclass
class AppContainer:
    settings: RelaySettings
    repo: RelayRepository
    supervisor: SupervisorPort
    state_machine: JobStateMachine
    proxy: LoopbackCredentialProxy
    adapters: dict[str, ProviderAdapter]
    event_bus: EventBus
    orchestrator: JobOrchestrator


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def require_idempotency_key(
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> str:
    if idempotency_key is None or not idempotency_key.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing or empty Idempotency-Key header",
        )
    return idempotency_key.strip()


async def get_acting_device(
    request: Request,
    container: Annotated[AppContainer, Depends(get_container)],
    authorization: Annotated[str | None, Header()] = None,
) -> DeviceRecord:
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        async with container.repo.conn.execute(
            "SELECT device_id FROM devices WHERE token_hash = ?",
            (token_hash,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid device bearer token",
            )
        device = await container.repo.get_device(row["device_id"])
        if device.revoked_at is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Device {device.device_id} has been revoked",
            )
        return device

    client_host = request.client.host if request.client else ""
    if client_host in {"127.0.0.1", "::1", "testclient"}:
        device = await container.repo.get_device(LOCAL_DESKTOP_DEVICE_ID)
        if device.revoked_at is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Local desktop device is revoked",
            )
        return device

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Device authentication required",
    )


class CreateJobRequest(BaseModel):
    job_id: str | None = Field(default=None, min_length=1, max_length=64)
    repo_path: str
    base_commit: str | None = None
    branch_name: str | None = None
    run_override: dict[str, Any] | None = None


class PlanRevisionRequest(BaseModel):
    content_md: str = Field(min_length=1)
    expected_state_version: int = Field(ge=1)


class ApprovePlanRequest(BaseModel):
    revision_id: str
    expected_state_version: int = Field(ge=1)


class RunStageRequest(BaseModel):
    stage: str
    prompt: str = ""
    expected_state_version: int = Field(ge=1)
    run_override: dict[str, Any] | None = None
    requested_skills: list[str] | None = None
    user_approved_metered: bool = False


class RunChecksRequest(BaseModel):
    expected_state_version: int = Field(ge=1)
    commands: list[str] | None = None
    run_override: dict[str, Any] | None = None


class TransitionJobRequest(BaseModel):
    target_status: str
    expected_state_version: int = Field(ge=1)


class StopJobRequest(BaseModel):
    expected_state_version: int = Field(ge=1)
