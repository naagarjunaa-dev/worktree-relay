from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from relay_py.api.deps import AppContainer, get_container
from relay_py.engine.supervisor_client import SupervisorRpcError
from relay_py.routing.policy import resolve_policy

router = APIRouter()


@router.get("/health")
async def health_check(
    container: Annotated[AppContainer, Depends(get_container)],
) -> dict[str, Any]:
    supervisor_info: dict[str, Any]
    try:
        ping = getattr(container.supervisor, "ping", None)
        if ping is not None:
            supervisor_info = {"reachable": True, **(await ping())}
        else:
            supervisor_info = {"reachable": True}
    except (SupervisorRpcError, OSError) as exc:
        supervisor_info = {"reachable": False, "error": str(exc)}

    async with container.repo.conn.execute("SELECT 1") as cur:
        await cur.fetchone()

    return {
        "status": "ok",
        "data_dir": str(container.settings.data_dir),
        "supervisor": supervisor_info,
    }


@router.get("/api/providers")
async def list_providers(
    container: Annotated[AppContainer, Depends(get_container)],
    repo_path: Annotated[str | None, Query()] = None,
    account_id: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    policy = resolve_policy(
        repo_path=repo_path,
        personal_config_path=container.settings.personal_config_path,
    )
    providers: list[dict[str, Any]] = []
    for runtime_id, adapter in sorted(container.adapters.items()):
        models = [asdict(cap) for cap in await adapter.discover()]
        entitlement = None
        if account_id is not None:
            entitlement = asdict(await adapter.check_entitlement(account_id, policy))
        providers.append(
            {
                "runtime_id": runtime_id,
                "models": models,
                "entitlement": entitlement,
            }
        )

    return {
        "policy_profile": policy.policy_profile,
        "allowed_accounts": list(policy.allowed_accounts),
        "free_first": policy.free_first,
        "metered_allowance_usd": policy.metered_allowance_usd,
        "roles": {role: asdict(val) for role, val in policy.roles.items()},
        "providers": providers,
    }
