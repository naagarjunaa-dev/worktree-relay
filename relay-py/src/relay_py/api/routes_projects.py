from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from relay_py.api.deps import AppContainer, get_acting_device, get_container
from relay_py.db.repository import DeviceRecord
from relay_py.engine.projects import (
    ProjectError,
    WorkflowCollection,
    create_project,
    inspect_project,
    load_workflows,
    project_summary_dict,
    save_workflows,
    scan_projects,
    validate_project_slug,
)

router = APIRouter(prefix="/api/projects", tags=["projects"])


class CreateProjectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    init_git: bool = True
    policy_profile: str = "standard"
    allowed_accounts: list[str] = Field(default_factory=list)
    check_commands: list[str] = Field(default_factory=list)
    workflows: WorkflowCollection | None = None


def _resolve_project_dir(container: AppContainer, slug: str) -> Path:
    try:
        clean = validate_project_slug(slug)
    except ProjectError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    target = (container.settings.projects_dir / clean).resolve()
    if not target.is_dir():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project '{clean}' not found under {container.settings.projects_dir}",
        )
    return target


@router.get("")
async def list_projects(
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    counts: dict[str, int] = {}
    async with container.repo.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='chat_threads'"
    ) as cur:
        has_threads = await cur.fetchone()
    if has_threads:
        async with container.repo.conn.execute(
            "SELECT project_path, COUNT(*) AS cnt FROM chat_threads GROUP BY project_path"
        ) as cur:
            for row in await cur.fetchall():
                counts[str(row["project_path"])] = int(row["cnt"])

    projects = scan_projects(
        container.settings.projects_dir,
        personal_config_path=container.settings.personal_config_path,
        thread_counts_by_path=counts,
    )
    return {
        "projects_dir": str(container.settings.projects_dir),
        "projects": [project_summary_dict(p) for p in projects],
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_new_project(
    body: CreateProjectRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )
    if body.policy_profile not in {"standard", "local_only"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported policy_profile: {body.policy_profile}",
        )

    summary = create_project(
        container.settings.projects_dir,
        slug=body.name,
        init_git=body.init_git,
        policy_profile=body.policy_profile,
        allowed_accounts=tuple(body.allowed_accounts),
        check_commands=tuple(body.check_commands),
        workflows=body.workflows,
        personal_config_path=container.settings.personal_config_path,
    )
    wf = load_workflows(Path(summary.path))
    return {
        "project": project_summary_dict(summary),
        "workflows": wf.model_dump(),
    }


@router.get("/{slug}")
async def get_project_detail(
    slug: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    project_dir = _resolve_project_dir(container, slug)
    summary = inspect_project(
        project_dir,
        personal_config_path=container.settings.personal_config_path,
    )
    workflows = load_workflows(project_dir)
    return {
        "project": asdict(summary),
        "workflows": workflows.model_dump(),
    }


@router.get("/{slug}/workflows")
async def get_project_workflows(
    slug: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    project_dir = _resolve_project_dir(container, slug)
    return load_workflows(project_dir).model_dump()


@router.put("/{slug}/workflows")
async def update_project_workflows(
    slug: str,
    body: WorkflowCollection,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )
    project_dir = _resolve_project_dir(container, slug)
    saved = save_workflows(project_dir, body)
    return saved.model_dump()
