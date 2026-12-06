from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


def default_supervisor_socket() -> Path:
    explicit = os.environ.get("WORKTREE_RELAY_SOCK")
    if explicit:
        return Path(explicit)
    uid = os.getuid()
    run_dir = Path(f"/run/user/{uid}")
    if run_dir.is_dir():
        return run_dir / "worktree-relay.sock"
    return Path(f"/tmp/worktree-relay-{uid}.sock")


@dataclass(frozen=True)
class CgroupStatus:
    attempt_id: str
    cgroup_name: str
    running: bool
    pids: list[int]


@dataclass(frozen=True)
class KillCgroupReceipt:
    attempt_id: str
    cgroup_name: str
    killed: bool
    surviving_pids: list[int]
    method: str


class SupervisorPort(Protocol):
    async def cgroup_status(self, attempt_id: str) -> CgroupStatus: ...

    async def kill_cgroup(self, attempt_id: str, timeout_ms: int = 3000) -> KillCgroupReceipt: ...

    def run_sandboxed_stream(
        self,
        *,
        attempt_id: str,
        worktree_path: Path,
        network_mode: str,
        read_only: bool,
        cmd: list[str],
        env: dict[str, str] | None = None,
        use_pty: bool = False,
        secret_values: list[str] | None = None,
        cli_auth_profile: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]: ...


class SupervisorRpcError(RuntimeError):
    """Raised when supervisor-rs returns a JSON-RPC error or unreachable socket."""


class UnixSupervisorClient:
    """Async JSON-RPC 2.0 client over Unix Domain Socket to supervisor-rs."""

    def __init__(self, socket_path: Path | str | None = None) -> None:
        self.socket_path = Path(socket_path) if socket_path else default_supervisor_socket()
        self._req_id = 0

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._req_id += 1
        req_id = self._req_id
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": params,
            }
        )
        try:
            reader, writer = await asyncio.open_unix_connection(str(self.socket_path))
        except OSError as exc:
            raise SupervisorRpcError(
                f"failed to connect to supervisor socket {self.socket_path}: {exc}"
            ) from exc

        try:
            writer.write(payload.encode("utf-8") + b"\n")
            await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    raise SupervisorRpcError(f"EOF waiting for RPC response to {method}")
                msg = json.loads(line.decode("utf-8"))
                if msg.get("id") == req_id:
                    if msg.get("error") is not None:
                        err = msg["error"]
                        raise SupervisorRpcError(
                            f"supervisor {method} error {err.get('code')}: {err.get('message')}"
                        )
                    return dict(msg["result"])
        finally:
            writer.close()
            await writer.wait_closed()

    async def ping(self) -> dict[str, Any]:
        return await self.call("ping", {})

    async def cgroup_status(self, attempt_id: str) -> CgroupStatus:
        res = await self.call("cgroup_status", {"attempt_id": attempt_id})
        return CgroupStatus(
            attempt_id=res["attempt_id"],
            cgroup_name=res["cgroup_name"],
            running=bool(res["running"]),
            pids=[int(p) for p in res.get("pids", [])],
        )

    async def kill_cgroup(self, attempt_id: str, timeout_ms: int = 3000) -> KillCgroupReceipt:
        res = await self.call(
            "kill_cgroup",
            {"attempt_id": attempt_id, "timeout_ms": timeout_ms},
        )
        return KillCgroupReceipt(
            attempt_id=res["attempt_id"],
            cgroup_name=res["cgroup_name"],
            killed=bool(res["killed"]),
            surviving_pids=[int(p) for p in res.get("surviving_pids", [])],
            method=str(res.get("method", "unknown")),
        )

    async def run_sandboxed_stream(
        self,
        *,
        attempt_id: str,
        worktree_path: Path,
        network_mode: str,
        read_only: bool,
        cmd: list[str],
        env: dict[str, str] | None = None,
        use_pty: bool = False,
        secret_values: list[str] | None = None,
        cli_auth_profile: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        self._req_id += 1
        req_id = self._req_id
        params: dict[str, Any] = {
            "attempt_id": attempt_id,
            "worktree_path": str(worktree_path),
            "network_mode": network_mode,
            "read_only": read_only,
            "cmd": cmd,
            "env": env or {},
            "use_pty": use_pty,
            "secret_values": secret_values or [],
            "stream_output": True,
            "wait": False,
        }
        if cli_auth_profile is not None:
            params["cli_auth_profile"] = cli_auth_profile
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "run_sandboxed",
                "params": params,
            }
        )
        try:
            reader, writer = await asyncio.open_unix_connection(str(self.socket_path))
        except OSError as exc:
            raise SupervisorRpcError(
                f"failed to connect to supervisor socket {self.socket_path}: {exc}"
            ) from exc

        try:
            writer.write(payload.encode("utf-8") + b"\n")
            await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    break
                msg = json.loads(line.decode("utf-8"))
                if msg.get("id") == req_id:
                    if msg.get("error") is not None:
                        err = msg["error"]
                        raise SupervisorRpcError(
                            f"supervisor run_sandboxed error {err.get('code')}: {err.get('message')}"
                        )
                    yield {"type": "started", **dict(msg["result"])}
                    continue
                method = msg.get("method")
                if method == "attempt.output":
                    yield {"type": "output", **dict(msg["params"])}
                elif method == "attempt.exited":
                    yield {"type": "exited", **dict(msg["params"])}
                    break
        finally:
            writer.close()
            await writer.wait_closed()
