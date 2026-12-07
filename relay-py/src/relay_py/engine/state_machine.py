from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from relay_py.db.repository import (
    AttemptRecord,
    ConflictError,
    JobRecord,
    PlanRevisionRecord,
    RelayRepository,
)
from relay_py.engine.supervisor_client import SupervisorPort
from relay_py.engine.worktree import compute_snapshot_sha

ACTIVE_STAGES = frozenset({"PLANNING", "IMPLEMENTING", "VERIFYING", "REVIEWING"})
INTERRUPTION_OR_TERMINAL_STATES = frozenset(
    {"PAUSED_QUOTA", "PAUSED_MANUAL", "BLOCKED_POLICY", "FAILED", "COMPLETED"}
)

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "DRAFT": frozenset({"PLANNING", "AWAITING_PLAN_APPROVAL", "FAILED", "PAUSED_MANUAL"}),
    "PLANNING": frozenset(
        {
            "PLANNING",
            "AWAITING_PLAN_APPROVAL",
            "PAUSED_QUOTA",
            "PAUSED_MANUAL",
            "BLOCKED_POLICY",
            "FAILED",
        }
    ),
    "AWAITING_PLAN_APPROVAL": frozenset(
        {"PLANNING", "IMPLEMENTING", "VERIFYING", "PAUSED_MANUAL", "BLOCKED_POLICY", "FAILED"}
    ),
    "IMPLEMENTING": frozenset(
        {"IMPLEMENTING", "VERIFYING", "PAUSED_QUOTA", "PAUSED_MANUAL", "BLOCKED_POLICY", "FAILED"}
    ),
    "VERIFYING": frozenset(
        {
            "VERIFYING",
            "REVIEWING",
            "IMPLEMENTING",
            "PAUSED_QUOTA",
            "PAUSED_MANUAL",
            "BLOCKED_POLICY",
            "FAILED",
        }
    ),
    "REVIEWING": frozenset(
        {
            "PLANNING",
            "REVIEWING",
            "READY_FOR_PR",
            "IMPLEMENTING",
            "PAUSED_QUOTA",
            "PAUSED_MANUAL",
            "BLOCKED_POLICY",
            "FAILED",
        }
    ),
    "READY_FOR_PR": frozenset(
        {"PLANNING", "COMPLETED", "IMPLEMENTING", "VERIFYING", "PAUSED_MANUAL", "FAILED"}
    ),
    "PAUSED_QUOTA": frozenset({"PLANNING", "IMPLEMENTING", "VERIFYING", "REVIEWING", "FAILED"}),
    "PAUSED_MANUAL": frozenset({"PLANNING", "IMPLEMENTING", "VERIFYING", "REVIEWING", "FAILED"}),
    "BLOCKED_POLICY": frozenset(
        {"PLANNING", "AWAITING_PLAN_APPROVAL", "IMPLEMENTING", "VERIFYING", "REVIEWING", "FAILED"}
    ),
    "FAILED": frozenset({"PLANNING", "IMPLEMENTING", "VERIFYING", "REVIEWING"}),
    "COMPLETED": frozenset(),
}


class InvariantViolationError(ConflictError):
    """Raised when a hard workflow or security invariant prevents a state transition."""


class PlanApprovalRequiredError(InvariantViolationError):
    """Raised when entering IMPLEMENTING without an approved active plan revision."""


class StaleCheckError(InvariantViolationError):
    """Raised when current worktree snapshot SHA does not match latest passed check."""


class WorktreeLockedError(InvariantViolationError):
    """Raised when an existing attempt lock or live OS cgroup PIDs still exist."""


class JobStateMachine:
    """Enforces all hard workflow state, lock, approval, snapshot, and idempotency invariants."""

    def __init__(self, repo: RelayRepository, supervisor: SupervisorPort) -> None:
        self.repo = repo
        self.supervisor = supervisor

    async def execute_idempotent(
        self,
        *,
        idempotency_key: str,
        device_id: str,
        action: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        if not idempotency_key.strip():
            raise ValueError("Idempotency-Key must not be empty")
        existing = await self.repo.get_idempotent_response(
            key=idempotency_key,
            device_id=device_id,
        )
        if existing is not None:
            return existing
        result = await action()
        await self.repo.save_idempotent_response(
            key=idempotency_key,
            device_id=device_id,
            response=result,
        )
        return result

    async def submit_plan_revision(
        self,
        *,
        job_id: str,
        content_md: str,
        expected_state_version: int,
    ) -> tuple[JobRecord, PlanRevisionRecord]:
        """Creates a new PlanRevision, clears approval, and forces AWAITING_PLAN_APPROVAL."""
        job = await self.repo.get_job(job_id)
        if job.locked_by_attempt_id is not None:
            raise WorktreeLockedError(
                f"cannot submit plan revision while attempt {job.locked_by_attempt_id} holds lock"
            )
        updated_job, rev = await self.repo.create_plan_revision(
            job_id=job_id,
            content_md=content_md,
            expected_state_version=expected_state_version,
        )
        await self.repo.append_event(
            job_id=job_id,
            event_type="plan.revised",
            payload={"revision_id": rev.revision_id, "version_num": rev.version_num},
        )
        return updated_job, rev

    async def approve_plan(
        self,
        *,
        job_id: str,
        revision_id: str,
        device_id: str,
        expected_state_version: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        async def _apply() -> dict[str, Any]:
            device = await self.repo.get_device(device_id)
            if device.revoked_at is not None:
                raise InvariantViolationError(f"device {device_id} has been revoked")
            if "approve" not in device.permissions:
                raise InvariantViolationError(f"device {device_id} lacks 'approve' permission")

            job = await self.repo.get_job(job_id)
            if job.status != "AWAITING_PLAN_APPROVAL":
                raise InvariantViolationError(
                    f"job {job_id} status is {job.status}, expected AWAITING_PLAN_APPROVAL"
                )
            updated_job, rev = await self.repo.approve_plan_revision(
                job_id=job_id,
                revision_id=revision_id,
                device_id=device_id,
                expected_state_version=expected_state_version,
            )
            await self.repo.append_event(
                job_id=job_id,
                event_type="plan.approved",
                payload={
                    "revision_id": rev.revision_id,
                    "version_num": rev.version_num,
                    "device_id": device_id,
                    "approved_at": rev.approved_at,
                },
            )
            return {"job": asdict(updated_job), "plan_revision": asdict(rev)}

        return await self.execute_idempotent(
            idempotency_key=idempotency_key,
            device_id=device_id,
            action=_apply,
        )

    async def start_stage_attempt(
        self,
        *,
        job_id: str,
        stage: str,
        runtime_id: str,
        model_id: str,
        account_id: str,
        billing_mode: str,
        routing_reason: str,
        expected_state_version: int,
        attempt_id: str | None = None,
        provider_session_id: str | None = None,
    ) -> tuple[JobRecord, AttemptRecord]:
        if stage not in ACTIVE_STAGES:
            raise InvariantViolationError(f"stage {stage} is not an active stage")

        job = await self.repo.get_job(job_id)
        if job.state_version != expected_state_version:
            raise ConflictError(
                f"state_version mismatch for {job_id}: expected {expected_state_version}, got {job.state_version}"
            )
        await self._assert_single_writer_clear(job)
        self._assert_transition_allowed(job.status, stage)

        if stage == "IMPLEMENTING" or (
            stage == "VERIFYING" and job.status == "AWAITING_PLAN_APPROVAL"
        ):
            await self._assert_plan_approved(job)
        if stage == "REVIEWING":
            await self._assert_snapshot_check_fresh(job)

        start_sha = await asyncio.to_thread(compute_snapshot_sha, Path(job.worktree_path))
        att_id = attempt_id or f"att_{uuid.uuid4().hex[:12]}"
        updated_job, attempt = await self.repo.start_attempt(
            attempt_id=att_id,
            job_id=job_id,
            stage=stage,
            runtime_id=runtime_id,
            model_id=model_id,
            account_id=account_id,
            billing_mode=billing_mode,
            routing_reason=routing_reason,
            start_snapshot_sha=start_sha,
            expected_state_version=expected_state_version,
            provider_session_id=provider_session_id,
        )
        await self.repo.append_event(
            job_id=job_id,
            attempt_id=att_id,
            event_type="attempt.started",
            payload={
                "stage": stage,
                "runtime_id": runtime_id,
                "model_id": model_id,
                "account_id": account_id,
                "billing_mode": billing_mode,
                "start_snapshot_sha": start_sha,
            },
        )
        return updated_job, attempt

    async def finish_stage_attempt(
        self,
        *,
        job_id: str,
        attempt_id: str,
        exit_reason: str,
        new_job_status: str,
        provider_session_id: str | None = None,
    ) -> tuple[JobRecord, AttemptRecord]:
        job = await self.repo.get_job(job_id)
        if job.locked_by_attempt_id != attempt_id:
            raise WorktreeLockedError(
                f"attempt {attempt_id} does not hold lock on job {job_id} (lock={job.locked_by_attempt_id})"
            )
        self._assert_transition_allowed(job.status, new_job_status)

        status = await self.supervisor.cgroup_status(attempt_id)
        if status.running or status.pids:
            receipt = await self.supervisor.kill_cgroup(attempt_id)
            if not receipt.killed or receipt.surviving_pids:
                raise WorktreeLockedError(
                    f"attempt {attempt_id} still has live PIDs: {receipt.surviving_pids}"
                )

        if new_job_status in {"REVIEWING", "READY_FOR_PR"}:
            await self._assert_snapshot_check_fresh(job)

        end_sha = await asyncio.to_thread(compute_snapshot_sha, Path(job.worktree_path))
        updated_job, attempt = await self.repo.finish_attempt(
            attempt_id=attempt_id,
            job_id=job_id,
            end_snapshot_sha=end_sha,
            exit_reason=exit_reason,
            new_job_status=new_job_status,
            provider_session_id=provider_session_id,
        )
        await self.repo.append_event(
            job_id=job_id,
            attempt_id=attempt_id,
            event_type="attempt.finished",
            payload={
                "exit_reason": exit_reason,
                "new_job_status": new_job_status,
                "end_snapshot_sha": end_sha,
            },
        )
        return updated_job, attempt

    async def transition_to_review_or_pr(
        self,
        *,
        job_id: str,
        target_status: str,
        expected_state_version: int,
    ) -> JobRecord:
        if target_status not in {"REVIEWING", "READY_FOR_PR"}:
            raise ValueError(f"unsupported review/pr target status: {target_status}")
        job = await self.repo.get_job(job_id)
        if job.locked_by_attempt_id is not None:
            raise WorktreeLockedError(
                f"job {job_id} is locked by attempt {job.locked_by_attempt_id}"
            )
        self._assert_transition_allowed(job.status, target_status)
        await self._assert_snapshot_check_fresh(job)
        updated = await self.repo.update_job_status(
            job_id=job_id,
            new_status=target_status,
            expected_state_version=expected_state_version,
        )
        await self.repo.append_event(
            job_id=job_id,
            event_type="job.transitioned",
            payload={"from": job.status, "to": target_status},
        )
        return updated

    async def _assert_single_writer_clear(self, job: JobRecord) -> None:
        if job.locked_by_attempt_id is not None:
            raise WorktreeLockedError(
                f"job {job.job_id} already locked by attempt {job.locked_by_attempt_id}"
            )
        attempts = await self.repo.list_attempts(job.job_id)
        if not attempts:
            return
        prev_attempt = attempts[-1]
        cg_status = await self.supervisor.cgroup_status(prev_attempt.attempt_id)
        if cg_status.running or cg_status.pids:
            raise WorktreeLockedError(
                f"previous attempt {prev_attempt.attempt_id} still has {len(cg_status.pids)} live PIDs"
            )

    async def _assert_plan_approved(self, job: JobRecord) -> PlanRevisionRecord:
        if job.active_plan_revision_id is None:
            raise PlanApprovalRequiredError(f"job {job.job_id} has no active plan revision")
        rev = await self.repo.get_plan_revision(job.active_plan_revision_id)
        if rev.approved_at is None or rev.approved_by_device_id is None:
            raise PlanApprovalRequiredError(
                f"plan revision {rev.revision_id} (v{rev.version_num}) is not approved"
            )
        return rev

    async def _assert_snapshot_check_fresh(self, job: JobRecord) -> str:
        latest = await self.repo.get_latest_passed_check(job.job_id)
        if latest is None:
            raise StaleCheckError(f"job {job.job_id} has no passing check result")
        current_sha = await asyncio.to_thread(compute_snapshot_sha, Path(job.worktree_path))
        if current_sha != latest.snapshot_sha:
            await self.repo.append_event(
                job_id=job.job_id,
                event_type="check.stale",
                payload={
                    "latest_check_id": latest.check_id,
                    "checked_snapshot_sha": latest.snapshot_sha,
                    "current_snapshot_sha": current_sha,
                },
            )
            raise StaleCheckError(
                f"check {latest.check_id} is stale: checked {latest.snapshot_sha}, current worktree is {current_sha}"
            )
        return current_sha

    @staticmethod
    def _assert_transition_allowed(current: str, target: str) -> None:
        allowed = ALLOWED_TRANSITIONS.get(current, frozenset())
        if target not in allowed:
            raise InvariantViolationError(f"invalid state transition: {current} -> {target}")
