from __future__ import annotations

import asyncio
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from relay_py.api.deps import (
    AppContainer,
    get_acting_device,
    get_container,
    require_idempotency_key,
)
from relay_py.api.routes_projects import _resolve_project_dir
from relay_py.db.repository import DeviceRecord
from relay_py.engine.orchestrator import detect_bug_intent
from relay_py.engine.ownership import (
    evaluate_job_ownership,
    serialize_ownership_payload,
)
from relay_py.engine.projects import load_workflows
from relay_py.engine.worktree import (
    compute_snapshot_sha,
    create_worktree,
    merge_worktree_to_branch,
    remove_worktree,
)
from relay_py.routing.policy import resolve_policy

router = APIRouter(tags=["threads"])


class CreateThreadRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    workflow_name: str | None = "feature"
    preferred_runtime: str | None = None
    preferred_model: str | None = None
    preferred_account: str | None = None


class UpdateThreadRequest(BaseModel):
    workflow_name: str | None = None
    clear_workflow: bool = False
    preferred_runtime: str | None = None
    preferred_model: str | None = None
    preferred_account: str | None = None


class SendMessageRequest(BaseModel):
    prompt: str = Field(min_length=1)
    expected_state_version: int = Field(ge=1)
    runtime_override: str | None = None
    model_override: str | None = None
    account_override: str | None = None
    requested_skills: list[str] | None = None
    user_approved_metered: bool = False


class ContinueThreadRequest(BaseModel):
    expected_state_version: int = Field(ge=1)
    approve_active_plan: bool = False
    user_approved_metered: bool = False


class MergeThreadRequest(BaseModel):
    target_branch: str | None = None
    commit_message: str = "Apply Worktree Relay thread changes"
    allow_without_checks: bool = False
    allow_without_ownership: bool = False
    archive_worktree: bool = False


@router.get("/api/projects/{slug}/threads")
async def list_project_threads(
    slug: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    project_dir = _resolve_project_dir(container, slug)
    threads = await container.repo.list_chat_threads(str(project_dir))
    enriched: list[dict[str, Any]] = []
    for t in threads:
        job = await container.repo.get_job(t.job_id)
        plan_approved = False
        if job.active_plan_revision_id:
            plan = await container.repo.get_plan_revision(job.active_plan_revision_id)
            plan_approved = plan.approved_at is not None
        enriched.append(
            {
                **asdict(t),
                "job_status": job.status,
                "state_version": job.state_version,
                "plan_approved": plan_approved,
            }
        )
    return {"threads": enriched}


@router.post("/api/projects/{slug}/threads", status_code=status.HTTP_201_CREATED)
async def create_project_thread(
    slug: str,
    body: CreateThreadRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )
    project_dir = _resolve_project_dir(container, slug)
    policy = resolve_policy(
        repo_path=project_dir,
        personal_config_path=container.settings.personal_config_path,
    )
    job_id = f"thr_{uuid.uuid4().hex[:10]}"
    thread_id = job_id
    branch = f"relay/{job_id}"
    wt_target = container.settings.worktrees_dir / job_id

    wt_path, base_commit = await asyncio.to_thread(
        create_worktree,
        project_dir,
        wt_target,
        branch,
    )
    job = await container.repo.create_job(
        job_id=job_id,
        repo_path=str(project_dir),
        base_commit=base_commit,
        worktree_path=str(wt_path),
        policy_profile=policy.policy_profile,
    )
    thread = await container.repo.create_chat_thread(
        thread_id=thread_id,
        project_path=str(project_dir),
        job_id=job_id,
        title=body.title.strip(),
        workflow_name=body.workflow_name,
        preferred_runtime=body.preferred_runtime,
        preferred_model=body.preferred_model,
        preferred_account=body.preferred_account,
    )
    snap = await asyncio.to_thread(compute_snapshot_sha, wt_path)
    return {
        "thread": asdict(thread),
        "job": asdict(job),
        "current_snapshot_sha": snap,
    }


@router.get("/api/threads/{thread_id}")
async def get_thread_detail(
    thread_id: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    thread = await container.repo.get_chat_thread(thread_id)
    job = await container.repo.get_job(thread.job_id)
    plan = (
        await container.repo.get_plan_revision(job.active_plan_revision_id)
        if job.active_plan_revision_id
        else None
    )
    messages = await container.repo.list_chat_messages(thread_id)
    attempts = await container.repo.list_attempts(job.job_id)
    checks = await container.repo.list_check_results(job.job_id)
    workflows = load_workflows(Path(thread.project_path))
    wt_path = Path(job.worktree_path)
    snap = await asyncio.to_thread(compute_snapshot_sha, wt_path) if wt_path.is_dir() else None
    ownership_ev, _, signoffs = await evaluate_job_ownership(
        repo=container.repo,
        job_id=job.job_id,
        personal_config_path=container.settings.personal_config_path,
    )
    shots = await container.repo.list_screenshots(job.job_id)
    return {
        "thread": asdict(thread),
        "job": asdict(job),
        "active_plan_revision": asdict(plan) if plan else None,
        "messages": [asdict(m) for m in messages],
        "attempts": [asdict(a) for a in attempts],
        "check_results": [asdict(c) for c in checks],
        "workflows": workflows.model_dump(),
        "current_snapshot_sha": snap,
        "ownership": serialize_ownership_payload(
            ownership_ev, snapshot_sha=snap, signoffs=signoffs
        ),
        "screenshots": [
            {
                **asdict(s),
                "fresh": snap is not None and s.snapshot_sha == snap,
                "image_url": f"/api/jobs/{job.job_id}/screenshots/{s.screenshot_id}/image",
            }
            for s in shots
        ],
    }


@router.patch("/api/threads/{thread_id}")
async def update_thread_settings(
    thread_id: str,
    body: UpdateThreadRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )
    if (
        (body.preferred_runtime or body.preferred_model or body.preferred_account)
        and "switch_account" not in device.permissions
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'switch_account' permission",
        )
    updated = await container.repo.update_chat_thread(
        thread_id,
        workflow_name=body.workflow_name,
        clear_workflow=body.clear_workflow,
        preferred_runtime=body.preferred_runtime,
        preferred_model=body.preferred_model,
        preferred_account=body.preferred_account,
    )
    return {"thread": asdict(updated)}


@router.post("/api/threads/{thread_id}/messages")
async def post_thread_message(
    thread_id: str,
    body: SendMessageRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )
    if (
        (body.runtime_override or body.model_override or body.account_override)
        and "switch_account" not in device.permissions
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'switch_account' permission",
        )

    async def _action() -> dict[str, Any]:
        thread, job = await container.orchestrator.send_chat_message(
            thread_id=thread_id,
            prompt=body.prompt,
            device_id=device.device_id,
            expected_state_version=body.expected_state_version,
            runtime_override=body.runtime_override,
            model_override=body.model_override,
            account_override=body.account_override,
            requested_skills=body.requested_skills,
            user_approved_metered=body.user_approved_metered,
        )
        messages = await container.repo.list_chat_messages(thread_id)
        suggest_bugfix = (
            thread.workflow_name == "feature" and detect_bug_intent(body.prompt)
        )
        return {
            "thread": asdict(thread),
            "job": asdict(job),
            "messages": [asdict(m) for m in messages],
            "suggest_bugfix_workflow": suggest_bugfix,
        }

    return await container.state_machine.execute_idempotent(
        idempotency_key=idempotency_key,
        device_id=device.device_id,
        action=_action,
    )


@router.post("/api/threads/{thread_id}/continue")
async def continue_thread(
    thread_id: str,
    body: ContinueThreadRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )

    async def _action() -> dict[str, Any]:
        thread = await container.repo.get_chat_thread(thread_id)
        job = await container.repo.get_job(thread.job_id)
        state_ver = body.expected_state_version
        if body.approve_active_plan and job.active_plan_revision_id:
            approved = await container.state_machine.approve_plan(
                job_id=job.job_id,
                revision_id=job.active_plan_revision_id,
                device_id=device.device_id,
                expected_state_version=state_ver,
                idempotency_key=f"{idempotency_key}:approve",
            )
            state_ver = int(approved["job"]["state_version"])

        updated_thread, updated_job = await container.orchestrator.continue_thread_workflow(
            thread_id=thread_id,
            device_id=device.device_id,
            expected_state_version=state_ver,
            user_approved_metered=body.user_approved_metered,
        )
        messages = await container.repo.list_chat_messages(thread_id)
        return {
            "thread": asdict(updated_thread),
            "job": asdict(updated_job),
            "messages": [asdict(m) for m in messages],
        }

    return await container.state_machine.execute_idempotent(
        idempotency_key=idempotency_key,
        device_id=device.device_id,
        action=_action,
    )


@router.post("/api/threads/{thread_id}/merge")
async def merge_thread(
    thread_id: str,
    body: MergeThreadRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )

    async def _action() -> dict[str, Any]:
        thread = await container.repo.get_chat_thread(thread_id)
        job = await container.repo.get_job(thread.job_id)
        if not body.allow_without_checks and job.status not in {"READY_FOR_PR", "COMPLETED"}:
            await container.state_machine._assert_snapshot_check_fresh(job)
        if not body.allow_without_ownership:
            ev, _snap, _signoffs = await evaluate_job_ownership(
                repo=container.repo,
                job_id=job.job_id,
                personal_config_path=container.settings.personal_config_path,
            )
            if not ev.satisfied:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "Owner sign-off required before merge for: "
                        + ", ".join(ev.missing_owners or ev.required_owners)
                    ),
                )

        receipt = await asyncio.to_thread(
            merge_worktree_to_branch,
            job.repo_path,
            job.worktree_path,
            target_branch=body.target_branch,
            commit_message=body.commit_message,
        )
        updated_job = await container.repo.update_job_status(
            job_id=job.job_id,
            new_status="COMPLETED",
            expected_state_version=job.state_version,
            release_lock=True,
        )
        await container.repo.append_chat_message(
            thread_id=thread_id,
            role="system",
            content_md=(
                f"Merged `{receipt.worktree_branch}` into `{receipt.target_branch}` "
                f"(`{receipt.merged_commit[:10]}`)."
            ),
        )
        if body.archive_worktree and Path(job.worktree_path).is_dir():
            await asyncio.to_thread(remove_worktree, job.repo_path, job.worktree_path)

        return {
            "job": asdict(updated_job),
            "merge": asdict(receipt),
        }

    return await container.state_machine.execute_idempotent(
        idempotency_key=idempotency_key,
        device_id=device.device_id,
        action=_action,
    )
