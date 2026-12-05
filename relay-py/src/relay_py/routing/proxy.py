from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from relay_py.routing.policy import ResolvedPolicy


@dataclass(frozen=True)
class ProxyGrant:
    proxy_token: str
    job_id: str
    attempt_id: str
    account_id: str
    upstream_base_url: str
    auth_header_name: str
    auth_header_value: str
    policy: ResolvedPolicy


class LoopbackCredentialProxy:
    """Host-side HTTP loopback proxy that validates policy and injects credentials in memory."""

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._grants: dict[str, ProxyGrant] = {}
        self._server: asyncio.AbstractServer | None = None
        self._port: int | None = None
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=60.0)

    @property
    def base_url(self) -> str:
        if self._port is None:
            raise RuntimeError("LoopbackCredentialProxy is not started")
        return f"http://127.0.0.1:{self._port}"

    async def start(self) -> str:
        if self._server is None:
            self._server = await asyncio.start_server(
                self._handle_client,
                host="127.0.0.1",
                port=0,
            )
            sock = self._server.sockets[0]
            self._port = int(sock.getsockname()[1])
        return self.base_url

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
            self._port = None
        if self._owns_client:
            await self._client.aclose()

    def register_grant(
        self,
        *,
        job_id: str,
        attempt_id: str,
        account_id: str,
        upstream_base_url: str,
        auth_header_name: str,
        auth_header_value: str,
        policy: ResolvedPolicy,
    ) -> str:
        token = f"wrp_{secrets.token_urlsafe(24)}"
        self._grants[token] = ProxyGrant(
            proxy_token=token,
            job_id=job_id,
            attempt_id=attempt_id,
            account_id=account_id,
            upstream_base_url=upstream_base_url.rstrip("/"),
            auth_header_name=auth_header_name,
            auth_header_value=auth_header_value,
            policy=policy,
        )
        return token

    def revoke_attempt(self, attempt_id: str) -> None:
        stale = [tok for tok, g in self._grants.items() if g.attempt_id == attempt_id]
        for tok in stale:
            self._grants.pop(tok, None)

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            head_raw = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            writer.close()
            await writer.wait_closed()
            return

        head_text = head_raw.decode("latin-1")
        lines = head_text.split("\r\n")
        if not lines or len(lines[0].split(" ")) < 2:
            await self._send_http_error(writer, 400, "Bad Request")
            return

        method, target, *_ = lines[0].split(" ")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if not line:
                continue
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip()] = v.strip()

        lower_map = {k.lower(): v for k, v in headers.items()}
        content_length = int(lower_map.get("content-length", "0"))
        body = await reader.readexactly(content_length) if content_length > 0 else b""

        token = self._extract_proxy_token(lower_map)
        grant = self._grants.get(token) if token else None
        if grant is None:
            await self._send_http_error(writer, 403, "Forbidden: invalid or revoked proxy grant")
            return

        if grant.policy.policy_profile == "local_only":
            await self._send_http_error(
                writer,
                403,
                "Forbidden: local_only policy blocks upstream egress",
            )
            return

        if (
            grant.policy.allowed_accounts
            and grant.account_id not in grant.policy.allowed_accounts
        ):
            await self._send_http_error(
                writer,
                403,
                f"Forbidden: account {grant.account_id} not allowlisted",
            )
            return

        parsed_upstream = urlsplit(grant.upstream_base_url)
        host = (parsed_upstream.hostname or "").lower()
        if (
            grant.policy.allowed_egress_hosts
            and host not in grant.policy.allowed_egress_hosts
        ):
            await self._send_http_error(
                writer,
                403,
                f"Forbidden: egress host {host} not allowlisted",
            )
            return

        forward_headers = {
            k: v
            for k, v in headers.items()
            if k.lower()
            not in {
                "host",
                "connection",
                "content-length",
                "x-relay-proxy-token",
                "authorization",
                "x-api-key",
                "x-goog-api-key",
            }
        }
        forward_headers[grant.auth_header_name] = grant.auth_header_value
        upstream_url = f"{grant.upstream_base_url}{target}"

        try:
            resp = await self._client.request(
                method=method,
                url=upstream_url,
                headers=forward_headers,
                content=body,
            )
        except httpx.HTTPError as exc:
            await self._send_http_error(writer, 502, f"Bad Gateway: {exc}")
            return

        await self._send_httpx_response(writer, resp)

    @staticmethod
    def _extract_proxy_token(lower_headers: dict[str, str]) -> str | None:
        if "x-relay-proxy-token" in lower_headers:
            return lower_headers["x-relay-proxy-token"]
        if "x-api-key" in lower_headers:
            return lower_headers["x-api-key"]
        if "x-goog-api-key" in lower_headers:
            return lower_headers["x-goog-api-key"]
        auth = lower_headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return None

    @staticmethod
    async def _send_http_error(
        writer: asyncio.StreamWriter, status_code: int, message: str
    ) -> None:
        payload = message.encode("utf-8")
        raw = (
            f"HTTP/1.1 {status_code} Error\r\n"
            f"Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(payload)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("latin-1") + payload
        writer.write(raw)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    @staticmethod
    async def _send_httpx_response(
        writer: asyncio.StreamWriter, resp: httpx.Response
    ) -> None:
        payload = resp.content
        excluded = {"transfer-encoding", "content-encoding", "content-length", "connection"}
        header_lines = [
            f"{k}: {v}" for k, v in resp.headers.items() if k.lower() not in excluded
        ]
        header_lines.append(f"Content-Length: {len(payload)}")
        header_lines.append("Connection: close")
        head = f"HTTP/1.1 {resp.status_code} {resp.reason_phrase or 'OK'}\r\n" + "\r\n".join(
            header_lines
        ) + "\r\n\r\n"
        writer.write(head.encode("latin-1") + payload)
        await writer.drain()
        writer.close()
        await writer.wait_closed()
