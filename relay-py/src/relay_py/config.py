from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DATA_DIR = Path("/mnt/Data/worktree-relay")
DEFAULT_PROJECTS_DIR = Path("/mnt/Data/projects")
DEFAULT_PERSONAL_CONFIG = Path.home() / ".config" / "worktree-relay" / "config.toml"


def _default_supervisor_socket() -> Path:
    explicit = os.environ.get("WORKTREE_RELAY_SOCK")
    if explicit:
        return Path(explicit)
    uid = os.getuid()
    run_dir = Path(f"/run/user/{uid}")
    if run_dir.is_dir():
        return run_dir / "worktree-relay.sock"
    return Path(f"/tmp/worktree-relay-{uid}.sock")


@dataclass(frozen=True)
class RelaySettings:
    """Host runtime paths and server binding settings."""

    data_dir: Path = DEFAULT_DATA_DIR
    projects_dir: Path = DEFAULT_PROJECTS_DIR
    supervisor_socket: Path = field(default_factory=_default_supervisor_socket)
    personal_config_path: Path = DEFAULT_PERSONAL_CONFIG
    bind_host: str = "127.0.0.1"
    bind_port: int = 8000

    @property
    def db_path(self) -> Path:
        return self.data_dir / "db" / "relay.sqlite"

    @property
    def worktrees_dir(self) -> Path:
        return self.data_dir / "worktrees"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def screenshots_dir(self) -> Path:
        return self.data_dir / "screenshots"

    def ensure_dirs(self) -> None:
        for path in (
            self.db_path.parent,
            self.worktrees_dir,
            self.logs_dir,
            self.artifacts_dir,
            self.screenshots_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> RelaySettings:
        data_dir = Path(os.environ.get("WORKTREE_RELAY_DATA_DIR", str(DEFAULT_DATA_DIR)))
        projects_dir = Path(os.environ.get("WORKTREE_RELAY_PROJECTS_DIR", str(DEFAULT_PROJECTS_DIR)))
        sock_env = os.environ.get("WORKTREE_RELAY_SOCK")
        supervisor_socket = Path(sock_env) if sock_env else _default_supervisor_socket()
        personal_env = os.environ.get("WORKTREE_RELAY_PERSONAL_CONFIG")
        personal_config = Path(personal_env) if personal_env else DEFAULT_PERSONAL_CONFIG
        bind_host = os.environ.get("WORKTREE_RELAY_HOST", "127.0.0.1")
        bind_port = int(os.environ.get("WORKTREE_RELAY_PORT", "8000"))
        return cls(
            data_dir=data_dir,
            projects_dir=projects_dir,
            supervisor_socket=supervisor_socket,
            personal_config_path=personal_config,
            bind_host=bind_host,
            bind_port=bind_port,
        )
