from __future__ import annotations

import hashlib
import secrets
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from relay_py.api.deps import (
    AppContainer,
    get_acting_device,
    get_container,
    require_idempotency_key,
)
from relay_py.db.repository import DeviceRecord

router = APIRouter(prefix="/api/devices", tags=["devices"])

PAIR_TOKEN_TTL = timedelta(minutes=10)
VALID_PERMISSIONS = frozenset({"read", "approve", "control", "switch_account"})


@dataclass
class PendingPairing:
    pair_code: str
    device_name: str
    wireguard_ip: str
    permissions: list[str]
    expires_at: datetime


class PairStartRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    wireguard_ip: str = Field(min_length=3, max_length=64)
    permissions: list[str] = Field(default_factory=lambda: ["read", "approve", "control"])


class PairCompleteRequest(BaseModel):
    pair_code: str = Field(min_length=8)


class PushSubscribeRequest(BaseModel):
    subscription: dict[str, Any]


def _sanitize_device(dev: DeviceRecord) -> dict[str, Any]:
    return {
        "device_id": dev.device_id,
        "name": dev.name,
        "wireguard_ip": dev.wireguard_ip,
        "permissions": dev.permissions,
        "has_push_subscription": dev.push_subscription is not None,
        "revoked_at": dev.revoked_at,
    }


def _extract_source_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


@router.get("/vapid-public-key")
async def get_vapid_public_key(
    container: Annotated[AppContainer, Depends(get_container)],
) -> dict[str, str]:
    return {"public_key": container.push_service.public_key_b64}


@router.get("")
async def list_devices(
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    devices = await container.repo.list_devices()
    return {"devices": [_sanitize_device(d) for d in devices]}


@router.get("/me")
async def get_current_device(
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    return {"device": _sanitize_device(device)}


@router.post("/pair/start", status_code=status.HTTP_201_CREATED)
async def start_pairing(
    body: PairStartRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission to pair devices",
        )
    invalid = [p for p in body.permissions if p not in VALID_PERMISSIONS]
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported device permissions: {invalid}",
        )

    now = datetime.now(UTC)
    expired = [k for k, v in container.pending_pairings.items() if v.expires_at <= now]
    for k in expired:
        container.pending_pairings.pop(k, None)

    pair_code = f"wrp_pair_{secrets.token_urlsafe(18)}"
    pending = PendingPairing(
        pair_code=pair_code,
        device_name=body.name.strip(),
        wireguard_ip=body.wireguard_ip.strip(),
        permissions=list(dict.fromkeys(body.permissions)),
        expires_at=now + PAIR_TOKEN_TTL,
    )
    container.pending_pairings[pair_code] = pending
    return {
        "pair_code": pair_code,
        "expires_at": pending.expires_at.isoformat(),
        "wireguard_ip": pending.wireguard_ip,
        "permissions": pending.permissions,
    }


@router.post("/pair/complete", status_code=status.HTTP_201_CREATED)
async def complete_pairing(
    body: PairCompleteRequest,
    request: Request,
    container: Annotated[AppContainer, Depends(get_container)],
) -> dict[str, Any]:
    pending = container.pending_pairings.get(body.pair_code)
    if pending is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or already-consumed pairing code",
        )
    if pending.expires_at <= datetime.now(UTC):
        container.pending_pairings.pop(body.pair_code, None)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Pairing code expired",
        )

    source_ip = _extract_source_ip(request)
    if (
        source_ip not in {"127.0.0.1", "::1", "testclient"}
        and source_ip != pending.wireguard_ip
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Source IP {source_ip} does not match expected WireGuard IP {pending.wireguard_ip}",
        )

    container.pending_pairings.pop(body.pair_code, None)
    device_id = f"dev_{secrets.token_hex(6)}"
    raw_token = f"wr_dev_{secrets.token_urlsafe(32)}"
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    record = await container.repo.register_device(
        device_id=device_id,
        name=pending.device_name,
        token_hash=token_hash,
        wireguard_ip=pending.wireguard_ip,
        permissions=pending.permissions,
    )
    return {
        "device": _sanitize_device(record),
        "bearer_token": raw_token,
    }


@router.post("/{device_id}/revoke")
async def revoke_device(
    device_id: str,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )

    async def _action() -> dict[str, Any]:
        revoked = await container.repo.revoke_device(device_id)
        return {"device": _sanitize_device(revoked), "raw": asdict(revoked)}

    result = await container.state_machine.execute_idempotent(
        idempotency_key=idempotency_key,
        device_id=device.device_id,
        action=_action,
    )
    return {"device": result["device"]}


@router.post("/push-subscribe")
async def subscribe_push(
    body: PushSubscribeRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    updated = await container.repo.update_device_push_subscription(
        device.device_id,
        body.subscription,
    )
    return {"device": _sanitize_device(updated)}
