from __future__ import annotations

import contextlib
import hashlib
from collections.abc import AsyncIterator
from dataclasses import asdict

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from relay_py.adapters.base import ProviderAdapter
from relay_py.adapters.registry import build_default_adapters
from relay_py.api.deps import LOCAL_DESKTOP_DEVICE_ID, AppContainer
from relay_py.api.routes_jobs import router as jobs_router
from relay_py.api.routes_providers import router as providers_router
from relay_py.config import RelaySettings
from relay_py.db.repository import ConflictError, NotFoundError, RelayRepository
from relay_py.engine.orchestrator import CredentialResolver, EventBus, JobOrchestrator
from relay_py.engine.skills import SkillPolicyError
from relay_py.engine.state_machine import JobStateMachine
from relay_py.engine.supervisor_client import SupervisorPort, UnixSupervisorClient
from relay_py.engine.worktree import WorktreeError
from relay_py.routing.free_first import NoEligibleRouteError
from relay_py.routing.policy import PolicyError
from relay_py.routing.proxy import LoopbackCredentialProxy


def create_app(
    *,
    settings: RelaySettings | None = None,
    supervisor: SupervisorPort | None = None,
    adapters: dict[str, ProviderAdapter] | None = None,
    proxy: LoopbackCredentialProxy | None = None,
    credential_resolver: CredentialResolver | None = None,
) -> FastAPI:
    resolved_settings = settings or RelaySettings.from_env()

    @contextlib.asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        resolved_settings.ensure_dirs()
        repo = RelayRepository(resolved_settings.db_path)
        await repo.initialize()
        await repo.register_device(
            device_id=LOCAL_DESKTOP_DEVICE_ID,
            name="Local Desktop",
            token_hash=hashlib.sha256(b"local-desktop-loopback").hexdigest(),
            wireguard_ip="127.0.0.1",
            permissions=["read", "approve", "control", "switch_account"],
        )

        sup: SupervisorPort = supervisor or UnixSupervisorClient(resolved_settings.supervisor_socket)
        cred_proxy = proxy or LoopbackCredentialProxy()
        adapter_map = adapters or build_default_adapters(sup)
        state_machine = JobStateMachine(repo, sup)
        event_bus = EventBus()
        orchestrator = JobOrchestrator(
            settings=resolved_settings,
            repo=repo,
            supervisor=sup,
            state_machine=state_machine,
            proxy=cred_proxy,
            adapters=adapter_map,
            event_bus=event_bus,
            credential_resolver=credential_resolver,
        )
        app_instance.state.container = AppContainer(
            settings=resolved_settings,
            repo=repo,
            supervisor=sup,
            state_machine=state_machine,
            proxy=cred_proxy,
            adapters=adapter_map,
            event_bus=event_bus,
            orchestrator=orchestrator,
        )
        try:
            yield
        finally:
            await cred_proxy.stop()
            await repo.close()

    app_instance = FastAPI(
        title="Worktree Relay Control Plane",
        version="0.1.0",
        lifespan=lifespan,
    )

    @app_instance.exception_handler(NotFoundError)
    async def _handle_not_found(_req: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app_instance.exception_handler(ConflictError)
    async def _handle_conflict(_req: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})

    @app_instance.exception_handler(SkillPolicyError)
    async def _handle_skill_policy(_req: Request, exc: SkillPolicyError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "status": "BLOCKED_POLICY",
                "detail": str(exc),
                "violations": [asdict(v) for v in exc.violations],
            },
        )

    @app_instance.exception_handler(NoEligibleRouteError)
    @app_instance.exception_handler(PolicyError)
    @app_instance.exception_handler(WorktreeError)
    @app_instance.exception_handler(ValueError)
    async def _handle_bad_request(_req: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

    app_instance.include_router(providers_router)
    app_instance.include_router(jobs_router)
    return app_instance


app = create_app()
