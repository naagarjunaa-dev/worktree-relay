from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import PlainTextResponse, StreamingResponse

from relay_py.api.deps import (
    AppContainer,
    ApprovePlanRequest,
    CreateJobRequest,
    PlanRevisionRequest,
    RunChecksRequest,
    RunStageRequest,
    StopJobRequest,
    TransitionJobRequest,
    get_acting_device,
    get_container,
    require_idempotency_key,
)
from relay_py.db.repository import DeviceRecord
from relay_py.engine.handoff import generate_handoff_md, generate_pr_evidence_md
from relay_py.engine.worktree import compute_snapshot_sha, create_worktree, unified_diff
from relay_py.routing.policy import resolve_policy

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_job(
    body: CreateJobRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    repo_dir = Path(body.repo_path).resolve()
    if not repo_dir.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"repo_path does not exist: {repo_dir}",
        )

    job_id = body.job_id or f"job_{uuid.uuid4().hex[:10]}"
    branch_name = body.branch_name or f"relay/{job_id}"
    wt_target = container.settings.worktrees_dir / job_id
    policy = resolve_policy(
        repo_path=repo_dir,
        personal_config_path=container.settings.personal_config_path,
        run_override=body.run_override,
    )

    wt_path, base_commit = await asyncio.to_thread(
        create_worktree,
        repo_dir,
        wt_target,
        branch_name,
        body.base_commit,
    )
    job = await container.repo.create_job(
        job_id=job_id,
        repo_path=str(repo_dir),
        base_commit=base_commit,
        worktree_path=str(wt_path),
        policy_profile=policy.policy_profile,
    )
    snapshot_sha = await asyncio.to_thread(compute_snapshot_sha, wt_path)
    return {
        "job": asdict(job),
        "current_snapshot_sha": snapshot_sha,
    }


@router.get("")
async def list_jobs(
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    jobs = await container.repo.list_jobs()
    serialized: list[dict[str, Any]] = []
    for j in jobs:
        item = asdict(j)
        plan_approved = False
        if j.active_plan_revision_id:
            plan = await container.repo.get_plan_revision(j.active_plan_revision_id)
            plan_approved = plan.approved_at is not None
        item["plan_approved"] = plan_approved
        serialized.append(item)
    return {"jobs": serialized}


@router.get("/{job_id}")
async def get_job_detail(
    job_id: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    job = await container.repo.get_job(job_id)
    plan = (
        await container.repo.get_plan_revision(job.active_plan_revision_id)
        if job.active_plan_revision_id
        else None
    )
    attempts = await container.repo.list_attempts(job_id)
    checks = await container.repo.list_check_results(job_id)
    events = await container.repo.list_events(job_id)
    wt_path = Path(job.worktree_path)
    snapshot_sha = (
        await asyncio.to_thread(compute_snapshot_sha, wt_path) if wt_path.is_dir() else None
    )
    return {
        "job": asdict(job),
        "active_plan_revision": asdict(plan) if plan else None,
        "attempts": [asdict(a) for a in attempts],
        "check_results": [asdict(c) for c in checks],
        "events": [asdict(e) for e in events],
        "current_snapshot_sha": snapshot_sha,
    }


@router.post("/{job_id}/plan")
async def submit_plan_revision(
    job_id: str,
    body: PlanRevisionRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    async def _action() -> dict[str, Any]:
        job, rev = await container.state_machine.submit_plan_revision(
            job_id=job_id,
            content_md=body.content_md,
            expected_state_version=body.expected_state_version,
        )
        return {"job": asdict(job), "plan_revision": asdict(rev)}

    return await container.state_machine.execute_idempotent(
        idempotency_key=idempotency_key,
        device_id=device.device_id,
        action=_action,
    )


@router.post("/{job_id}/approve")
async def approve_plan(
    job_id: str,
    body: ApprovePlanRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    return await container.state_machine.approve_plan(
        job_id=job_id,
        revision_id=body.revision_id,
        device_id=device.device_id,
        expected_state_version=body.expected_state_version,
        idempotency_key=idempotency_key,
    )


def _require_control(
    device: DeviceRecord, run_override: dict[str, Any] | None = None
) -> None:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )
    if (
        run_override
        and any(k in run_override for k in ("roles", "allowed_accounts", "metered_allowance_usd"))
        and "switch_account" not in device.permissions
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'switch_account' permission",
        )


@router.post("/{job_id}/run")
async def run_stage(
    job_id: str,
    body: RunStageRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    _require_control(device, body.run_override)

    async def _action() -> dict[str, Any]:
        updated_job = await container.orchestrator.run_stage(
            job_id=job_id,
            stage=body.stage,
            prompt=body.prompt,
            expected_state_version=body.expected_state_version,
            run_override=body.run_override,
            requested_skills=body.requested_skills,
            user_approved_metered=body.user_approved_metered,
        )
        return {"job": asdict(updated_job)}

    return await container.state_machine.execute_idempotent(
        idempotency_key=idempotency_key,
        device_id=device.device_id,
        action=_action,
    )


@router.post("/{job_id}/checks")
async def run_checks(
    job_id: str,
    body: RunChecksRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    _require_control(device, body.run_override)

    async def _action() -> dict[str, Any]:
        updated_job, summary = await container.orchestrator.run_checks(
            job_id=job_id,
            expected_state_version=body.expected_state_version,
            commands=body.commands,
            run_override=body.run_override,
        )
        return {
            "job": asdict(updated_job),
            "summary": {
                "snapshot_sha": summary.snapshot_sha,
                "all_passed": summary.all_passed,
                "results": [asdict(r) for r in summary.results],
            },
        }

    return await container.state_machine.execute_idempotent(
        idempotency_key=idempotency_key,
        device_id=device.device_id,
        action=_action,
    )


@router.post("/{job_id}/transition")
async def transition_job(
    job_id: str,
    body: TransitionJobRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    _require_control(device)

    async def _action() -> dict[str, Any]:
        updated_job = await container.state_machine.transition_to_review_or_pr(
            job_id=job_id,
            target_status=body.target_status,
            expected_state_version=body.expected_state_version,
        )
        if updated_job.status == "READY_FOR_PR":
            await generate_pr_evidence_md(
                container.repo,
                job_id,
                output_dir=container.orchestrator.evidence_path(job_id).parent,
            )
        return {"job": asdict(updated_job)}

    return await container.state_machine.execute_idempotent(
        idempotency_key=idempotency_key,
        device_id=device.device_id,
        action=_action,
    )


@router.post("/{job_id}/stop")
async def stop_job(
    job_id: str,
    body: StopJobRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    _require_control(device)

    async def _action() -> dict[str, Any]:
        updated_job = await container.orchestrator.stop_job(
            job_id=job_id,
            expected_state_version=body.expected_state_version,
        )
        return {"job": asdict(updated_job)}

    return await container.state_machine.execute_idempotent(
        idempotency_key=idempotency_key,
        device_id=device.device_id,
        action=_action,
    )


@router.get("/{job_id}/diff")
async def get_job_diff(
    job_id: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    job = await container.repo.get_job(job_id)
    wt_path = Path(job.worktree_path)
    if not wt_path.is_dir():
        return {
            "job_id": job_id,
            "base_commit": job.base_commit,
            "current_snapshot_sha": None,
            "diff": "",
        }
    diff_text = await asyncio.to_thread(unified_diff, wt_path, job.base_commit)
    snapshot_sha = await asyncio.to_thread(compute_snapshot_sha, wt_path)
    return {
        "job_id": job_id,
        "base_commit": job.base_commit,
        "current_snapshot_sha": snapshot_sha,
        "diff": diff_text,
    }


@router.get("/{job_id}/handoff", response_class=PlainTextResponse)
async def get_handoff(
    job_id: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> str:
    path = container.orchestrator.handoff_path(job_id)
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return await generate_handoff_md(
        container.repo,
        job_id,
        next_action="Continue next workflow stage.",
        output_path=path,
    )


@router.get("/{job_id}/evidence", response_class=PlainTextResponse)
async def get_pr_evidence(
    job_id: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> str:
    job = await container.repo.get_job(job_id)
    if job.status not in {"READY_FOR_PR", "COMPLETED"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"PR evidence unavailable while job status is {job.status}",
        )
    path = container.orchestrator.evidence_path(job_id)
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return await generate_pr_evidence_md(
        container.repo,
        job_id,
        output_dir=path.parent,
    )


@router.get("/{job_id}/events")
async def stream_job_events(
    job_id: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
    replay_only: Annotated[bool, Query()] = False,
) -> StreamingResponse:
    await container.repo.get_job(job_id)
    historical = await container.repo.list_events(job_id)

    async def event_stream():
        for evt in historical:
            payload = json.dumps(asdict(evt))
            yield f"event: {evt.event_type}\ndata: {payload}\n\n"
        if replay_only:
            return
        async with container.event_bus.subscribe(job_id) as queue:
            while True:
                try:
                    live_evt = await asyncio.wait_for(queue.get(), timeout=15.0)
                    ev_name = str(live_evt.get("event_type", "message"))
                    yield f"event: {ev_name}\ndata: {json.dumps(live_evt)}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")
