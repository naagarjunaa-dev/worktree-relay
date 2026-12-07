from __future__ import annotations

import asyncio
import fnmatch
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from relay_py.db.repository import OwnerSignoffRecord
    from relay_py.routing.policy import OwnershipRule, ResolvedPolicy


@dataclass(frozen=True)
class MatchedFileOwnership:
    path: str
    owners: tuple[str, ...]
    require_explicit_signoff: bool
    source: str


@dataclass(frozen=True)
class OwnershipEvaluation:
    changed_files: tuple[str, ...]
    matched_files: tuple[MatchedFileOwnership, ...]
    required_owners: tuple[str, ...]
    signed_off_owners: tuple[str, ...]
    missing_owners: tuple[str, ...]
    signoff_required: bool
    satisfied: bool


def _normalize_pattern(pattern: str) -> str:
    clean = pattern.strip().lstrip("/")
    if clean.endswith("/"):
        return f"{clean}**"
    return clean


def _matches_pattern(rel_path: str, raw_pattern: str) -> bool:
    rel = rel_path.lstrip("/")
    pat = _normalize_pattern(raw_pattern)
    if not pat:
        return False
    if pat in {"*", "**", "**/*"}:
        return True
    if "/" not in pat and fnmatch.fnmatch(PurePosixPath(rel).name, pat):
        return True
    if fnmatch.fnmatch(rel, pat):
        return True
    if pat.endswith("/**"):
        prefix = pat[:-3].rstrip("/")
        if rel == prefix or rel.startswith(f"{prefix}/"):
            return True
    return False


def parse_codeowners_file(repo_path: Path) -> list[tuple[str, tuple[str, ...]]]:
    """Reads standard CODEOWNERS from .github/CODEOWNERS, CODEOWNERS, or docs/CODEOWNERS."""
    candidates = (
        repo_path / ".github" / "CODEOWNERS",
        repo_path / "CODEOWNERS",
        repo_path / "docs" / "CODEOWNERS",
    )
    target = next((c for c in candidates if c.is_file()), None)
    if target is None:
        return []

    rules: list[tuple[str, tuple[str, ...]]] = []
    for raw_line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        pattern = parts[0]
        owners = tuple(p.strip() for p in parts[1:] if p.strip())
        if owners:
            rules.append((pattern, owners))
    return rules


def list_changed_files(worktree_path: Path, base_commit: str) -> list[str]:
    """Lists tracked changes relative to base_commit plus untracked non-ignored files."""
    if not worktree_path.is_dir():
        return []

    files: set[str] = set()
    tracked = subprocess.run(
        ["git", "diff", "--name-only", base_commit],
        cwd=worktree_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if tracked.returncode == 0:
        for line in tracked.stdout.splitlines():
            clean = line.strip()
            if clean:
                files.add(clean)

    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=worktree_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if untracked.returncode == 0:
        for line in untracked.stdout.splitlines():
            clean = line.strip()
            if clean:
                files.add(clean)

    return sorted(files)


async def list_changed_files_async(worktree_path: Path, base_commit: str) -> list[str]:
    return await asyncio.to_thread(list_changed_files, worktree_path, base_commit)


def _match_toml_rule(
    rel_path: str, rules: Sequence[OwnershipRule]
) -> OwnershipRule | None:
    matched: OwnershipRule | None = None
    for rule in rules:
        if _matches_pattern(rel_path, rule.pattern):
            matched = rule
    return matched


def evaluate_ownership(
    *,
    repo_path: Path,
    changed_files: Sequence[str],
    policy: ResolvedPolicy,
    signoffs: Sequence[OwnerSignoffRecord] = (),
    current_snapshot_sha: str | None = None,
) -> OwnershipEvaluation:
    """Evaluates team ownership rules & CODEOWNERS against changed files and fresh sign-offs."""
    codeowners = parse_codeowners_file(repo_path) if policy.codeowners_enabled else []
    matched_files: list[MatchedFileOwnership] = []
    required_owners_set: set[str] = set()
    signoff_required = False

    for rel in changed_files:
        toml_rule = _match_toml_rule(rel, policy.ownership_rules)
        if toml_rule is not None:
            matched_files.append(
                MatchedFileOwnership(
                    path=rel,
                    owners=toml_rule.owners,
                    require_explicit_signoff=toml_rule.require_explicit_signoff,
                    source=".worktree-relay.toml",
                )
            )
            if toml_rule.require_explicit_signoff:
                signoff_required = True
                required_owners_set.update(toml_rule.owners)
            continue

        # Standard CODEOWNERS last-match-wins semantics.
        co_match: tuple[str, tuple[str, ...]] | None = None
        for pattern, owners in codeowners:
            if _matches_pattern(rel, pattern):
                co_match = (pattern, owners)
        if co_match is not None:
            is_protected = any(
                _matches_pattern(rel, pat) for pat in policy.protected_ownership_patterns
            )
            matched_files.append(
                MatchedFileOwnership(
                    path=rel,
                    owners=co_match[1],
                    require_explicit_signoff=is_protected or policy.require_codeowners_signoff,
                    source="CODEOWNERS",
                )
            )
            if is_protected or policy.require_codeowners_signoff:
                signoff_required = True
                required_owners_set.update(co_match[1])
        elif policy.default_owners:
            matched_files.append(
                MatchedFileOwnership(
                    path=rel,
                    owners=policy.default_owners,
                    require_explicit_signoff=False,
                    source="default_owners",
                )
            )

    valid_signoffs = {
        s.owner_handle
        for s in signoffs
        if current_snapshot_sha is None or s.snapshot_sha == current_snapshot_sha
    }
    required_owners = tuple(sorted(required_owners_set))
    signed_off = tuple(sorted(valid_signoffs))

    unsatisfied_owners: set[str] = set()
    for mf in matched_files:
        if mf.require_explicit_signoff and not any(
            owner in valid_signoffs for owner in mf.owners
        ):
            unsatisfied_owners.update(mf.owners)

    missing = tuple(sorted(unsatisfied_owners))
    satisfied = (not signoff_required) or (
        len(missing) == 0 if required_owners else len(valid_signoffs) > 0
    )

    return OwnershipEvaluation(
        changed_files=tuple(changed_files),
        matched_files=tuple(matched_files),
        required_owners=required_owners,
        signed_off_owners=signed_off,
        missing_owners=missing,
        signoff_required=signoff_required,
        satisfied=satisfied,
    )


async def evaluate_job_ownership(
    *,
    repo,
    job_id: str,
    personal_config_path: Path | None = None,
) -> tuple[OwnershipEvaluation, str | None, list[OwnerSignoffRecord]]:
    from relay_py.engine.worktree import compute_snapshot_sha
    from relay_py.routing.policy import resolve_policy

    job = await repo.get_job(job_id)
    wt_path = Path(job.worktree_path)
    repo_path = Path(job.repo_path)
    policy = resolve_policy(repo_path=repo_path, personal_config_path=personal_config_path)
    if wt_path.is_dir():
        changed = await list_changed_files_async(wt_path, job.base_commit)
        snap = await asyncio.to_thread(compute_snapshot_sha, wt_path)
    else:
        changed = []
        snap = None
    signoffs = await repo.list_owner_signoffs(job_id)
    ev = evaluate_ownership(
        repo_path=repo_path,
        changed_files=changed,
        policy=policy,
        signoffs=signoffs,
        current_snapshot_sha=snap,
    )
    return ev, snap, signoffs


def serialize_ownership_payload(
    ev: OwnershipEvaluation,
    *,
    snapshot_sha: str | None,
    signoffs: Sequence[OwnerSignoffRecord],
) -> dict[str, object]:
    from dataclasses import asdict

    return {
        "snapshot_sha": snapshot_sha,
        "changed_files": list(ev.changed_files),
        "matched_files": [asdict(m) for m in ev.matched_files],
        "required_owners": list(ev.required_owners),
        "signed_off_owners": list(ev.signed_off_owners),
        "missing_owners": list(ev.missing_owners),
        "signoff_required": ev.signoff_required,
        "satisfied": ev.satisfied,
        "signoffs": [
            {
                "signoff_id": s.signoff_id,
                "owner_handle": s.owner_handle,
                "device_id": s.device_id,
                "snapshot_sha": s.snapshot_sha,
                "fresh": snapshot_sha is not None and s.snapshot_sha == snapshot_sha,
                "note": s.note,
                "created_at": s.created_at,
            }
            for s in signoffs
        ],
    }
