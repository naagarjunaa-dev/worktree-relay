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
    update_project_policy,
    validate_project_slug,
)
from relay_py.routing.policy import OwnershipRule, resolve_policy

router = APIRouter(prefix="/api/projects", tags=["projects"])


class CreateProjectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    init_git: bool = True
    policy_profile: str = "standard"
    allowed_accounts: list[str] = Field(default_factory=list)
    check_commands: list[str] = Field(default_factory=list)
    workflows: WorkflowCollection | None = None


class OwnershipRulePayload(BaseModel):
    pattern: str = Field(min_length=1)
    owners: list[str] = Field(min_length=1)
    require_explicit_signoff: bool = False


class UpdateProjectPolicyRequest(BaseModel):
    auto_fallback: bool | None = None
    policy_profile: str | None = None
    allowed_accounts: list[str] | None = None
    check_commands: list[str] | None = None
    codeowners_enabled: bool | None = None
    require_codeowners_signoff: bool | None = None
    default_owners: list[str] | None = None
    protected_patterns: list[str] | None = None
    ownership_rules: list[OwnershipRulePayload] | None = None


def _serialize_policy(project_dir: Path, personal_config_path: Path | None) -> dict[str, Any]:
    pol = resolve_policy(repo_path=project_dir, personal_config_path=personal_config_path)
    return {
        "policy_profile": pol.policy_profile,
        "allowed_accounts": list(pol.allowed_accounts),
        "free_first": pol.free_first,
        "metered_allowance_usd": pol.metered_allowance_usd,
        "auto_fallback": pol.auto_fallback,
        "check_commands": list(pol.check_commands),
        "codeowners_enabled": pol.codeowners_enabled,
        "require_codeowners_signoff": pol.require_codeowners_signoff,
        "default_owners": list(pol.default_owners),
        "protected_patterns": list(pol.protected_ownership_patterns),
        "ownership_rules": [asdict(r) for r in pol.ownership_rules],
        "roles": {k: asdict(v) for k, v in pol.roles.items()},
        "fallbacks": {k: [asdict(e) for e in vals] for k, vals in pol.role_fallbacks.items()},
    }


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


@router.get("/{slug}/policy")
async def get_project_policy(
    slug: str,
    container: Annotated[AppContainer, Depends(get_container)],
    _device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    project_dir = _resolve_project_dir(container, slug)
    return _serialize_policy(project_dir, container.settings.personal_config_path)


@router.patch("/{slug}/policy")
async def patch_project_policy(
    slug: str,
    body: UpdateProjectPolicyRequest,
    container: Annotated[AppContainer, Depends(get_container)],
    device: Annotated[DeviceRecord, Depends(get_acting_device)],
) -> dict[str, Any]:
    if "control" not in device.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Device {device.device_id} lacks 'control' permission",
        )
    project_dir = _resolve_project_dir(container, slug)
    parsed_rules = (
        tuple(
            OwnershipRule(
                pattern=r.pattern.strip(),
                owners=tuple(o.strip() for o in r.owners if o.strip()),
                require_explicit_signoff=r.require_explicit_signoff,
            )
            for r in body.ownership_rules
        )
        if body.ownership_rules is not None
        else None
    )
    update_project_policy(
        project_dir,
        auto_fallback=body.auto_fallback,
        policy_profile=body.policy_profile,
        allowed_accounts=(
            tuple(body.allowed_accounts) if body.allowed_accounts is not None else None
        ),
        check_commands=(
            tuple(body.check_commands) if body.check_commands is not None else None
        ),
        codeowners_enabled=body.codeowners_enabled,
        require_codeowners_signoff=body.require_codeowners_signoff,
        default_owners=(tuple(body.default_owners) if body.default_owners is not None else None),
        protected_ownership_patterns=(
            tuple(body.protected_patterns) if body.protected_patterns is not None else None
        ),
        ownership_rules=parsed_rules,
        personal_config_path=container.settings.personal_config_path,
    )
    return _serialize_policy(project_dir, container.settings.personal_config_path)
