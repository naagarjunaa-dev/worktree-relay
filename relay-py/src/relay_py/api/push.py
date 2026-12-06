from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pywebpush
from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid02
from py_vapid.utils import b64urlencode

from relay_py.db.repository import RelayRepository
from relay_py.routing.free_first import build_generic_push_payload

logger = logging.getLogger(__name__)
PushTransport = Callable[[dict[str, Any], str, Vapid02, dict[str, str | int]], None]


@dataclass(frozen=True)
class VapidKeys:
    public_key_b64: str
    vapid: Vapid02
    subject: str


def load_or_create_vapid_keys(data_dir: Path) -> VapidKeys:
    subject = os.environ.get("WORKTREE_RELAY_VAPID_SUBJECT", "mailto:relay@localhost")
    env_priv = os.environ.get("WORKTREE_RELAY_VAPID_PRIVATE_KEY")
    env_pub = os.environ.get("WORKTREE_RELAY_VAPID_PUBLIC_KEY")
    if env_priv and env_pub:
        vapid = Vapid02.from_string(env_priv)
        return VapidKeys(public_key_b64=env_pub, vapid=vapid, subject=subject)

    key_file = data_dir / "vapid.json"
    if key_file.is_file():
        saved = json.loads(key_file.read_text(encoding="utf-8"))
        vapid = Vapid02.from_pem(saved["private_pem"].encode("utf-8"))
        return VapidKeys(
            public_key_b64=str(saved["public_key_b64"]),
            vapid=vapid,
            subject=str(saved.get("subject") or subject),
        )

    vapid = Vapid02()
    vapid.generate_keys()
    raw_pub = vapid.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    pub_b64 = b64urlencode(raw_pub)
    priv_pem = vapid.private_pem().decode("utf-8")

    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_text(
        json.dumps(
            {
                "public_key_b64": pub_b64,
                "private_pem": priv_pem,
                "subject": subject,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    os.chmod(key_file, 0o600)
    return VapidKeys(public_key_b64=pub_b64, vapid=vapid, subject=subject)


def _default_transport(
    subscription_info: dict[str, Any],
    data: str,
    vapid: Vapid02,
    claims: dict[str, str | int],
) -> None:
    pywebpush.webpush(
        subscription_info=subscription_info,
        data=data,
        vapid_private_key=vapid,
        vapid_claims=claims,
    )


class PushService:
    """Dispatches generic privacy-safe Web Push (VAPID) notifications to active paired devices."""

    def __init__(
        self,
        *,
        repo: RelayRepository,
        data_dir: Path,
        transport: PushTransport | None = None,
    ) -> None:
        self.repo = repo
        self.keys = load_or_create_vapid_keys(data_dir)
        self._transport = transport or _default_transport

    @property
    def public_key_b64(self) -> str:
        return self.keys.public_key_b64

    async def notify_job_attention(self, job_id: str) -> int:
        """Sends generic lock-screen notification without repo names, paths, code, or errors."""
        payload = build_generic_push_payload(job_id)
        return await self.dispatch_generic_payload(payload)

    async def dispatch_generic_payload(self, payload: dict[str, str]) -> int:
        # Enforce generic lock-screen privacy rule strictly at the dispatch boundary.
        job_id = str(payload.get("job_id", ""))
        safe_payload = build_generic_push_payload(job_id)
        encoded = json.dumps(safe_payload)

        devices = await self.repo.list_devices()
        sent = 0
        for dev in devices:
            if dev.revoked_at is not None or not dev.push_subscription:
                continue
            try:
                await asyncio.to_thread(
                    self._transport,
                    dev.push_subscription,
                    encoded,
                    self.keys.vapid,
                    {"sub": self.keys.subject},
                )
                sent += 1
            except pywebpush.WebPushException as exc:
                logger.warning("web push failed for device %s: %s", dev.device_id, exc)
                if exc.response is not None and exc.response.status_code in (404, 410):
                    await self.repo.update_device_push_subscription(dev.device_id, None)
            except (OSError, ValueError) as exc:
                logger.warning("push transport error for device %s: %s", dev.device_id, exc)
        return sent
