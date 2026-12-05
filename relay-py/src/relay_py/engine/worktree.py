from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path


class WorktreeError(RuntimeError):
    """Raised when a Git worktree or snapshot operation fails."""


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    extra_env: dict[str, str] | None = None,
) -> str:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        msg = proc.stderr.strip() or proc.stdout.strip() or f"git exited with {proc.returncode}"
        raise WorktreeError(f"git {' '.join(args)} failed: {msg}")
    return proc.stdout.strip()


def resolve_head_commit(repo_path: Path | str) -> str:
    return _run_git(["rev-parse", "HEAD"], cwd=Path(repo_path))


def create_worktree(
    repo_path: Path | str,
    worktree_path: Path | str,
    branch_name: str,
    base_commit: str | None = None,
) -> tuple[Path, str]:
    repo = Path(repo_path).resolve()
    wt = Path(worktree_path).resolve()
    commit = base_commit or resolve_head_commit(repo)
    wt.parent.mkdir(parents=True, exist_ok=True)
    _run_git(
        ["worktree", "add", "-B", branch_name, str(wt), commit],
        cwd=repo,
    )
    return wt, commit


def remove_worktree(repo_path: Path | str, worktree_path: Path | str, *, force: bool = True) -> None:
    repo = Path(repo_path).resolve()
    wt = Path(worktree_path).resolve()
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(wt))
    _run_git(args, cwd=repo)


def compute_snapshot_sha(worktree_path: Path | str) -> str:
    """Computes deterministic 40-char Git tree SHA without mutating .git/index."""
    wt = Path(worktree_path).resolve()
    if not wt.is_dir():
        raise WorktreeError(f"worktree does not exist: {wt}")

    fd, tmp_name = tempfile.mkstemp(prefix="wr-idx-")
    os.close(fd)
    tmp_index = Path(tmp_name)
    # Remove the empty 0-byte file so `git read-tree HEAD` initializes a fresh index cleanly.
    tmp_index.unlink(missing_ok=True)
    env = {"GIT_INDEX_FILE": str(tmp_index)}
    try:
        _run_git(["read-tree", "HEAD"], cwd=wt, extra_env=env)
        _run_git(["add", "-A"], cwd=wt, extra_env=env)
        sha = _run_git(["write-tree"], cwd=wt, extra_env=env)
        if len(sha) != 40:
            raise WorktreeError(f"unexpected write-tree SHA: {sha!r}")
        return sha
    finally:
        tmp_index.unlink(missing_ok=True)


def diff_summary(worktree_path: Path | str, base_commit: str) -> str:
    """Returns a deterministic summary of tracked diffs and untracked non-ignored files."""
    wt = Path(worktree_path).resolve()
    stat = _run_git(["diff", "--stat", base_commit], cwd=wt)
    untracked = _run_git(["ls-files", "--others", "--exclude-standard"], cwd=wt)
    sections: list[str] = []
    if stat:
        sections.append(stat)
    if untracked:
        files = "\n".join(f"  + {line}" for line in sorted(untracked.splitlines()))
        sections.append(f"Untracked files:\n{files}")
    return "\n\n".join(sections) if sections else "(no working tree changes)"
