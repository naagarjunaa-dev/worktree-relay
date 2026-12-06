from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class MergeReceipt:
    target_branch: str
    worktree_branch: str
    merged_commit: str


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


def unified_diff(worktree_path: Path | str, base_commit: str) -> str:
    """Returns full unified diff against base_commit including untracked non-ignored files."""
    wt = Path(worktree_path).resolve()
    tracked_diff = _run_git(["diff", "--no-color", base_commit], cwd=wt)
    untracked = _run_git(["ls-files", "--others", "--exclude-standard"], cwd=wt)
    parts: list[str] = []
    if tracked_diff:
        parts.append(tracked_diff)
    if untracked:
        for rel in sorted(untracked.splitlines()):
            file_path = wt / rel
            if not file_path.is_file():
                continue
            try:
                content = file_path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            lines = content.splitlines()
            body = "\n".join(f"+{line}" for line in lines)
            parts.append(
                f"diff --git a/{rel} b/{rel}\n"
                f"new file mode 100644\n"
                f"--- /dev/null\n"
                f"+++ b/{rel}\n"
                f"@@ -0,0 +1,{len(lines)} @@\n"
                f"{body}"
            )
    return "\n".join(parts)


def merge_worktree_to_branch(
    repo_path: Path | str,
    worktree_path: Path | str,
    *,
    target_branch: str | None = None,
    commit_message: str = "Apply Worktree Relay changes",
) -> MergeReceipt:
    """Commits any pending worktree edits and merges the worktree branch cleanly into target_branch."""
    repo = Path(repo_path).resolve()
    wt = Path(worktree_path).resolve()

    wt_branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=wt)
    status_out = _run_git(["status", "--porcelain"], cwd=wt)
    if status_out:
        for cfg_key, fallback_val in (
            ("user.email", "relay@localhost"),
            ("user.name", "Worktree Relay"),
        ):
            chk = subprocess.run(
                ["git", "config", cfg_key],
                cwd=wt,
                capture_output=True,
                text=True,
                check=False,
            )
            if chk.returncode != 0 or not chk.stdout.strip():
                subprocess.run(["git", "config", cfg_key, fallback_val], cwd=wt, check=True)
        _run_git(["add", "-A"], cwd=wt)
        _run_git(["commit", "-m", commit_message], cwd=wt)

    target = target_branch or _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo)
    _run_git(["checkout", target], cwd=repo)
    proc = subprocess.run(
        ["git", "merge", "--no-ff", wt_branch, "-m", f"Merge {wt_branch}: {commit_message}"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        subprocess.run(["git", "merge", "--abort"], cwd=repo, check=False)
        msg = proc.stderr.strip() or proc.stdout.strip() or "merge conflict"
        raise WorktreeError(f"failed to merge {wt_branch} into {target}: {msg}")

    merged_commit = _run_git(["rev-parse", "HEAD"], cwd=repo)
    return MergeReceipt(
        target_branch=target,
        worktree_branch=wt_branch,
        merged_commit=merged_commit,
    )
