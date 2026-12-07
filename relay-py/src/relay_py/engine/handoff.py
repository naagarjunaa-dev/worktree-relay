from __future__ import annotations

import asyncio
from pathlib import Path

from relay_py.db.repository import (
    AttemptRecord,
    CheckResultRecord,
    OwnerSignoffRecord,
    PlanRevisionRecord,
    RelayRepository,
    ScreenshotRecord,
)
from relay_py.engine.ownership import OwnershipEvaluation, evaluate_job_ownership
from relay_py.engine.worktree import compute_snapshot_sha, diff_summary


def _format_attempts_table(attempts: list[AttemptRecord]) -> str:
    if not attempts:
        return "_No attempts recorded yet._"
    lines = [
        "| Attempt | Stage | Runtime | Model | Account | Billing | Exit Reason | Start SHA | End SHA |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for att in attempts:
        start_short = att.start_snapshot_sha[:10]
        end_short = att.end_snapshot_sha[:10] if att.end_snapshot_sha else "-"
        exit_reason = att.exit_reason or "running"
        lines.append(
            f"| `{att.attempt_id}` | {att.stage} | {att.runtime_id} | `{att.model_id}` | "
            f"`{att.account_id}` | {att.billing_mode} | {exit_reason} | `{start_short}` | `{end_short}` |"
        )
    return "\n".join(lines)


def _format_checks_section(checks: list[CheckResultRecord], current_sha: str) -> str:
    if not checks:
        return "_No checks executed yet._"
    lines: list[str] = []
    for chk in checks:
        freshness = "FRESH" if chk.snapshot_sha == current_sha else "STALE"
        outcome = "PASS" if chk.passed else f"FAIL (exit {chk.exit_code})"
        lines.append(
            f"- `{chk.check_id}` `{chk.command}` -> **{outcome}** "
            f"(`{chk.snapshot_sha[:10]}`, {freshness}, log: `{chk.redacted_log_path}`)"
        )
    return "\n".join(lines)


def _format_plan_section(plan: PlanRevisionRecord | None) -> str:
    if plan is None:
        return "_No active plan revision._"
    approval = (
        f"Approved by `{plan.approved_by_device_id}` at `{plan.approved_at}`"
        if plan.approved_at and plan.approved_by_device_id
        else "UNAPPROVED"
    )
    return (
        f"- **Revision:** `{plan.revision_id}` (v{plan.version_num})\n"
        f"- **Approval:** {approval}\n\n"
        f"{plan.content_md.strip()}"
    )


async def _load_active_skills(repo: RelayRepository, job_id: str) -> list[str]:
    events = await repo.list_events(job_id)
    skills: dict[str, str] = {}
    for evt in events:
        if evt.event_type == "skills.resolved":
            for item in evt.payload.get("skills", []):
                name = str(item.get("name", "unknown"))
                digest = str(item.get("sha256", "unknown"))
                skills[name] = digest
    return [f"- `{name}` (`sha256:{digest}`)" for name, digest in sorted(skills.items())]


async def generate_handoff_md(
    repo: RelayRepository,
    job_id: str,
    *,
    next_action: str,
    output_path: Path | None = None,
) -> str:
    """Deterministically builds HANDOFF.md from SQLite state and worktree snapshot."""
    job = await repo.get_job(job_id)
    plan = (
        await repo.get_plan_revision(job.active_plan_revision_id)
        if job.active_plan_revision_id
        else None
    )
    attempts = await repo.list_attempts(job_id)
    checks = await repo.list_check_results(job_id)
    skill_lines = await _load_active_skills(repo, job_id)

    wt_path = Path(job.worktree_path)
    snapshot_sha = await asyncio.to_thread(compute_snapshot_sha, wt_path)
    diff_text = await asyncio.to_thread(diff_summary, wt_path, job.base_commit)

    skills_block = "\n".join(skill_lines) if skill_lines else "_No SKILL.md entries recorded._"

    content = (
        f"# Worktree Relay Handoff — `{job.job_id}`\n\n"
        f"## Job Metadata\n"
        f"- **Job ID:** `{job.job_id}`\n"
        f"- **Status:** `{job.status}`\n"
        f"- **Policy Profile:** `{job.policy_profile}`\n"
        f"- **Repository:** `{job.repo_path}`\n"
        f"- **Worktree:** `{job.worktree_path}`\n"
        f"- **Base Commit:** `{job.base_commit}`\n"
        f"- **Current SNAPSHOT_SHA:** `{snapshot_sha}`\n\n"
        f"## Approved Plan Revision\n"
        f"{_format_plan_section(plan)}\n\n"
        f"## Diff Summary\n"
        f"```text\n{diff_text}\n```\n\n"
        f"## Latest Check Results\n"
        f"{_format_checks_section(checks, snapshot_sha)}\n\n"
        f"## Active SKILL.md Versions\n"
        f"{skills_block}\n\n"
        f"## Attempt Audit Trail\n"
        f"{_format_attempts_table(attempts)}\n\n"
        f"## Next Action\n"
        f"{next_action.strip()}\n"
    )

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(content, encoding="utf-8")
    return content


def _format_ownership_section(
    ev: OwnershipEvaluation,
    signoffs: list[OwnerSignoffRecord],
    current_sha: str,
) -> str:
    if not ev.matched_files and not signoffs:
        return "_No CODEOWNERS or repository ownership rules matched changed files._"
    lines: list[str] = [
        f"- **Sign-Off Required:** {'YES' if ev.signoff_required else 'No'}",
        f"- **Status:** {'SATISFIED' if ev.satisfied else 'MISSING_SIGNOFF'}",
    ]
    if ev.required_owners:
        lines.append(f"- **Required Owners:** {', '.join(f'`{o}`' for o in ev.required_owners)}")
    if ev.missing_owners:
        lines.append(f"- **Pending Owners:** {', '.join(f'`{o}`' for o in ev.missing_owners)}")
    if ev.matched_files:
        lines.append("")
        for mf in ev.matched_files:
            gate = "requires sign-off" if mf.require_explicit_signoff else "advisory"
            lines.append(
                f"- `{mf.path}` -> {', '.join(f'`{o}`' for o in mf.owners)} ({mf.source}, {gate})"
            )
    if signoffs:
        lines.extend(["", "**Recorded Owner Sign-Offs:**"])
        for s in signoffs:
            fresh = "FRESH" if s.snapshot_sha == current_sha else "STALE"
            lines.append(
                f"- `{s.owner_handle}` by `{s.device_id}` at `{s.created_at}` "
                f"(`{s.snapshot_sha[:10]}`, {fresh})"
                + (f" — {s.note}" if s.note else "")
            )
    return "\n".join(lines)


def _format_screenshots_section(
    shots: list[ScreenshotRecord],
    current_sha: str,
) -> str:
    if not shots:
        return "_No UI before/after screenshots captured for this job._"
    lines = [
        "| Phase | Label | Viewport | Source | Snapshot SHA | Freshness | File |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for s in shots:
        freshness = "FRESH" if s.snapshot_sha == current_sha else "STALE"
        lines.append(
            f"| {s.phase} | {s.label} | `{s.viewport}` | {s.source} | "
            f"`{s.snapshot_sha[:10]}` | {freshness} | `{s.file_path}` |"
        )
    return "\n".join(lines)


async def generate_pr_evidence_md(
    repo: RelayRepository,
    job_id: str,
    *,
    output_dir: Path | None = None,
    personal_config_path: Path | None = None,
) -> str:
    """Generates PR_EVIDENCE_<job_id>.md capturing approved plan, snapshot SHA, ownership, screenshots, skills, and audit trail."""
    job = await repo.get_job(job_id)
    plan = (
        await repo.get_plan_revision(job.active_plan_revision_id)
        if job.active_plan_revision_id
        else None
    )
    attempts = await repo.list_attempts(job_id)
    checks = await repo.list_check_results(job_id)
    shots = await repo.list_screenshots(job_id)
    ownership_ev, _, signoffs = await evaluate_job_ownership(
        repo=repo,
        job_id=job_id,
        personal_config_path=personal_config_path,
    )
    skill_lines = await _load_active_skills(repo, job_id)
    snapshot_sha = await asyncio.to_thread(compute_snapshot_sha, Path(job.worktree_path))
    diff_text = await asyncio.to_thread(diff_summary, Path(job.worktree_path), job.base_commit)

    passing_checks = [c for c in checks if c.passed and c.snapshot_sha == snapshot_sha]
    skills_block = "\n".join(skill_lines) if skill_lines else "_No SKILL.md entries recorded._"

    content = (
        f"# PR Evidence Bundle — `{job.job_id}`\n\n"
        f"- **Job ID:** `{job.job_id}`\n"
        f"- **Status:** `{job.status}`\n"
        f"- **Base Commit:** `{job.base_commit}`\n"
        f"- **Reviewed SNAPSHOT_SHA:** `{snapshot_sha}`\n"
        f"- **Policy Profile:** `{job.policy_profile}`\n\n"
        f"## Approved Plan\n"
        f"{_format_plan_section(plan)}\n\n"
        f"## Ownership & Sign-Off Verification\n"
        f"{_format_ownership_section(ownership_ev, signoffs, snapshot_sha)}\n\n"
        f"## UI Before / After Screenshots\n"
        f"{_format_screenshots_section(shots, snapshot_sha)}\n\n"
        f"## Passing Snapshot-Bound Checks\n"
        f"{_format_checks_section(passing_checks, snapshot_sha)}\n\n"
        f"## Executed SKILL.md Hashes\n"
        f"{skills_block}\n\n"
        f"## Working Tree Diff Summary\n"
        f"```text\n{diff_text}\n```\n\n"
        f"## Provider & Account Audit Trail\n"
        f"{_format_attempts_table(attempts)}\n"
    )

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / f"PR_EVIDENCE_{job_id}.md").write_text(content, encoding="utf-8")
    return content
