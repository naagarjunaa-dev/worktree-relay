from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from relay_py.adapters.base import (
    AttemptContext,
    ModelCapability,
    ProviderAdapter,
    RateLimitError,
)
from relay_py.config import RelaySettings
from relay_py.db.repository import JobRecord, RelayRepository
from relay_py.engine.checks import CheckRunSummary, run_job_checks
from relay_py.engine.handoff import generate_handoff_md, generate_pr_evidence_md
from relay_py.engine.skills import SkillPolicyError, evaluate_skills
from relay_py.engine.state_machine import InvariantViolationError, JobStateMachine
from relay_py.engine.supervisor_client import SupervisorPort
from relay_py.routing.free_first import (
    SelectedRoute,
    handle_limit_interception,
    select_route,
)
from relay_py.routing.policy import ResolvedPolicy, resolve_policy
from relay_py.routing.proxy import LoopbackCredentialProxy


@dataclass(frozen=True)
class UpstreamCredential:
    upstream_base_url: str
    auth_header_name: str
    auth_header_value: str


CredentialResolver = Callable[[str, str], UpstreamCredential | None]


def default_credential_resolver(runtime_id: str, _account_id: str) -> UpstreamCredential | None:
    if runtime_id == "claude":
        key = os.environ.get("ANTHROPIC_API_KEY", "")
        if key:
            return UpstreamCredential("https://api.anthropic.com", "x-api-key", key)
    elif runtime_id == "codex":
        key = os.environ.get("OPENAI_API_KEY", "")
        if key:
            return UpstreamCredential("https://api.openai.com", "Authorization", f"Bearer {key}")
    elif runtime_id in {"gemini", "antigravity"}:
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
        if key:
            return UpstreamCredential(
                "https://generativelanguage.googleapis.com", "x-goog-api-key", key
            )
    return None


class EventBus:
    """In-memory pub/sub fan-out for SSE job streams."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def publish(self, job_id: str, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(job_id, ())):
            queue.put_nowait(event)

    @contextlib.asynccontextmanager
    async def subscribe(self, job_id: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subscribers[job_id].add(queue)
        try:
            yield queue
        finally:
            self._subscribers[job_id].discard(queue)
            if not self._subscribers[job_id]:
                self._subscribers.pop(job_id, None)


class JobOrchestrator:
    """Coordinates policy, SKILL.md gating, Free-first routing, proxy grants, execution, and handoffs."""

    def __init__(
        self,
        *,
        settings: RelaySettings,
        repo: RelayRepository,
        supervisor: SupervisorPort,
        state_machine: JobStateMachine,
        proxy: LoopbackCredentialProxy,
        adapters: dict[str, ProviderAdapter],
        event_bus: EventBus | None = None,
        credential_resolver: CredentialResolver | None = None,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.supervisor = supervisor
        self.state_machine = state_machine
        self.proxy = proxy
        self.adapters = adapters
        self.event_bus = event_bus or EventBus()
        self.credential_resolver = credential_resolver or default_credential_resolver
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}

    def handoff_path(self, job_id: str) -> Path:
        return self.settings.artifacts_dir / job_id / "HANDOFF.md"

    def evidence_path(self, job_id: str) -> Path:
        return self.settings.artifacts_dir / job_id / f"PR_EVIDENCE_{job_id}.md"

    async def _emit(
        self,
        *,
        job_id: str,
        event_type: str,
        payload: dict[str, Any],
        attempt_id: str | None = None,
    ) -> None:
        rec = await self.repo.append_event(
            job_id=job_id,
            attempt_id=attempt_id,
            event_type=event_type,
            payload=payload,
        )
        self.event_bus.publish(
            job_id,
            {
                "event_id": rec.event_id,
                "job_id": rec.job_id,
                "attempt_id": rec.attempt_id,
                "event_type": rec.event_type,
                "payload": rec.payload,
                "created_at": rec.created_at,
            },
        )

    async def run_checks(
        self,
        *,
        job_id: str,
        expected_state_version: int,
        commands: list[str] | None = None,
        run_override: Mapping[str, Any] | None = None,
    ) -> tuple[JobRecord, CheckRunSummary]:
        job = await self.repo.get_job(job_id)
        if job.state_version != expected_state_version:
            raise InvariantViolationError(
                f"state_version mismatch for {job_id}: expected {expected_state_version}, got {job.state_version}"
            )
        policy = resolve_policy(
            repo_path=job.repo_path,
            personal_config_path=self.settings.personal_config_path,
            run_override=run_override,
        )
        job, attempt = await self.state_machine.start_stage_attempt(
            job_id=job_id,
            stage="VERIFYING",
            runtime_id="check-runner",
            model_id="sandbox-checks",
            account_id="local-host",
            billing_mode="local",
            routing_reason="configured checks",
            expected_state_version=job.state_version,
        )
        try:
            summary = await run_job_checks(
                repo=self.repo,
                supervisor=self.supervisor,
                job_id=job_id,
                policy=policy,
                logs_dir=self.settings.logs_dir,
                commands=commands,
                on_output=lambda chk_id, chunk: self._publish_transient_check_output(
                    job_id, chk_id, chunk
                ),
            )
        except Exception as exc:
            await self.state_machine.finish_stage_attempt(
                job_id=job_id,
                attempt_id=attempt.attempt_id,
                exit_reason=f"CHECK_ERROR: {exc}",
                new_job_status="FAILED",
            )
            raise

        next_status = "REVIEWING" if summary.all_passed else "IMPLEMENTING"
        job, _ = await self.state_machine.finish_stage_attempt(
            job_id=job_id,
            attempt_id=attempt.attempt_id,
            exit_reason="CHECKS_PASSED" if summary.all_passed else "CHECKS_FAILED",
            new_job_status=next_status,
        )
        self.event_bus.publish(
            job_id,
            {
                "event_type": "job.updated",
                "job_id": job_id,
                "payload": asdict(job),
            },
        )
        return job, summary

    async def _publish_transient_check_output(
        self, job_id: str, check_id: str, chunk: str
    ) -> None:
        self.event_bus.publish(
            job_id,
            {
                "event_type": "check.output",
                "job_id": job_id,
                "payload": {"check_id": check_id, "data": chunk},
            },
        )

    async def run_stage(
        self,
        *,
        job_id: str,
        stage: str,
        prompt: str,
        expected_state_version: int,
        run_override: Mapping[str, Any] | None = None,
        requested_skills: list[str] | None = None,
        user_approved_metered: bool = False,
    ) -> JobRecord:
        job = await self.repo.get_job(job_id)
        if job.state_version != expected_state_version:
            raise InvariantViolationError(
                f"state_version mismatch for {job_id}: expected {expected_state_version}, got {job.state_version}"
            )

        policy = resolve_policy(
            repo_path=job.repo_path,
            personal_config_path=self.settings.personal_config_path,
            run_override=run_override,
        )

        # If VERIFYING is requested without an agent verify role, execute configured checks directly.
        if stage == "VERIFYING" and "verify" not in policy.roles and policy.check_commands:
            updated_job, _ = await self.run_checks(
                job_id=job_id,
                expected_state_version=job.state_version,
                run_override=run_override,
            )
            return updated_job

        route = await select_route(
            stage=stage,
            policy=policy,
            adapters=self.adapters,
            user_approved_metered=user_approved_metered,
        )
        return await self._execute_with_route(
            job=job,
            stage=stage,
            prompt=prompt,
            policy=policy,
            route=route,
            requested_skills=requested_skills,
            max_fallback_hops=4,
        )

    async def _execute_with_route(
        self,
        *,
        job: JobRecord,
        stage: str,
        prompt: str,
        policy: ResolvedPolicy,
        route: SelectedRoute,
        requested_skills: list[str] | None,
        max_fallback_hops: int,
    ) -> JobRecord:
        current_job = job
        current_route = route
        handoff_file = self.handoff_path(current_job.job_id)

        for _ in range(max_fallback_hops):
            adapter = self.adapters[current_route.runtime_id]
            caps = await adapter.discover()
            matched_cap = next(
                (c for c in caps if c.model_id == current_route.model_id),
                ModelCapability(
                    runtime_id=current_route.runtime_id,
                    model_id=current_route.model_id,
                    display_name=current_route.model_id,
                    can_edit_files=True,
                    can_run_shell=True,
                    can_read_only=True,
                    supports_native_resume=False,
                    reports_quota=False,
                ),
            )

            skill_eval = evaluate_skills(
                stage=stage,
                policy=policy,
                capability=matched_cap,
                worktree_path=Path(current_job.worktree_path),
                requested_skills=requested_skills,
            )
            if not skill_eval.allowed:
                await self._emit(
                    job_id=current_job.job_id,
                    event_type="policy.blocked",
                    payload={
                        "stage": stage,
                        "violations": [asdict(v) for v in skill_eval.violations],
                    },
                )
                await self.repo.update_job_status(
                    job_id=current_job.job_id,
                    new_status="BLOCKED_POLICY",
                    expected_state_version=current_job.state_version,
                )
                raise SkillPolicyError(list(skill_eval.violations))

            if skill_eval.matched_skills:
                await self._emit(
                    job_id=current_job.job_id,
                    event_type="skills.resolved",
                    payload=skill_eval.to_event_payload(),
                )

            attempt_id = f"att_{uuid.uuid4().hex[:12]}"
            proxy_token: str | None = None
            proxy_url: str | None = None
            if current_route.billing_mode != "local":
                cred = self.credential_resolver(current_route.runtime_id, current_route.account_id)
                if cred is not None:
                    proxy_url = await self.proxy.start()
                    proxy_token = self.proxy.register_grant(
                        job_id=current_job.job_id,
                        attempt_id=attempt_id,
                        account_id=current_route.account_id,
                        upstream_base_url=cred.upstream_base_url,
                        auth_header_name=cred.auth_header_name,
                        auth_header_value=cred.auth_header_value,
                        policy=policy,
                    )

            current_job, attempt = await self.state_machine.start_stage_attempt(
                job_id=current_job.job_id,
                stage=stage,
                runtime_id=current_route.runtime_id,
                model_id=current_route.model_id,
                account_id=current_route.account_id,
                billing_mode=current_route.billing_mode,
                routing_reason=current_route.routing_reason,
                expected_state_version=current_job.state_version,
                attempt_id=attempt_id,
            )

            output_parts: list[str] = []
            read_only = stage in {"PLANNING", "REVIEWING"}
            ctx = AttemptContext(
                job_id=current_job.job_id,
                attempt_id=attempt.attempt_id,
                stage=stage,
                worktree_path=Path(current_job.worktree_path),
                prompt=prompt,
                model_id=current_route.model_id,
                account_id=current_route.account_id,
                policy_profile=policy.policy_profile,
                read_only=read_only,
                network_mode=policy.policy_profile,
                proxy_url=proxy_url,
                proxy_token=proxy_token,
                handoff_md_path=handoff_file if handoff_file.is_file() else None,
            )

            try:
                async for ev in adapter.execute(ctx):
                    if ev.event_type == "output" and ev.message:
                        output_parts.append(ev.message)
                    self.event_bus.publish(
                        current_job.job_id,
                        {
                            "event_type": f"attempt.{ev.event_type}",
                            "job_id": current_job.job_id,
                            "attempt_id": attempt.attempt_id,
                            "payload": {"message": ev.message, "data": ev.data},
                        },
                    )
            except RateLimitError as exc:
                outcome = await handle_limit_interception(
                    repo=self.repo,
                    state_machine=self.state_machine,
                    job_id=current_job.job_id,
                    attempt_id=attempt.attempt_id,
                    stage=stage,
                    exit_reason=exc.reason,
                    policy=policy,
                    adapters=self.adapters,
                    handoff_output_path=handoff_file,
                )
                current_job = await self.repo.get_job(current_job.job_id)
                if outcome.auto_fell_back and outcome.next_route is not None:
                    current_route = outcome.next_route
                    continue
                return current_job
            except Exception as exc:
                await self.state_machine.finish_stage_attempt(
                    job_id=current_job.job_id,
                    attempt_id=attempt.attempt_id,
                    exit_reason=f"ERROR: {exc}",
                    new_job_status="FAILED",
                )
                await generate_handoff_md(
                    self.repo,
                    current_job.job_id,
                    next_action=f"Inspect failure during {stage} and retry.",
                    output_path=handoff_file,
                )
                raise
            finally:
                self.proxy.revoke_attempt(attempt.attempt_id)

            combined_text = "".join(output_parts).strip() or f"{stage} completed."

            if stage == "PLANNING":
                current_job, _ = await self.state_machine.finish_stage_attempt(
                    job_id=current_job.job_id,
                    attempt_id=attempt.attempt_id,
                    exit_reason="COMPLETED",
                    new_job_status="AWAITING_PLAN_APPROVAL",
                )
                current_job, _ = await self.state_machine.submit_plan_revision(
                    job_id=current_job.job_id,
                    content_md=combined_text,
                    expected_state_version=current_job.state_version,
                )
                await generate_handoff_md(
                    self.repo,
                    current_job.job_id,
                    next_action="Review and approve active plan revision.",
                    output_path=handoff_file,
                )
                return current_job

            if stage == "IMPLEMENTING":
                next_status = "VERIFYING" if policy.check_commands else "PAUSED_MANUAL"
                current_job, _ = await self.state_machine.finish_stage_attempt(
                    job_id=current_job.job_id,
                    attempt_id=attempt.attempt_id,
                    exit_reason="COMPLETED",
                    new_job_status=next_status,
                )
                await generate_handoff_md(
                    self.repo,
                    current_job.job_id,
                    next_action="Run verification checks bound to current SNAPSHOT_SHA.",
                    output_path=handoff_file,
                )
                return current_job

            if stage == "VERIFYING":
                if policy.check_commands:
                    summary = await run_job_checks(
                        repo=self.repo,
                        supervisor=self.supervisor,
                        job_id=current_job.job_id,
                        policy=policy,
                        logs_dir=self.settings.logs_dir,
                    )
                    next_status = "REVIEWING" if summary.all_passed else "IMPLEMENTING"
                    exit_reason = "CHECKS_PASSED" if summary.all_passed else "CHECKS_FAILED"
                else:
                    next_status = "REVIEWING"
                    exit_reason = "COMPLETED"
                current_job, _ = await self.state_machine.finish_stage_attempt(
                    job_id=current_job.job_id,
                    attempt_id=attempt.attempt_id,
                    exit_reason=exit_reason,
                    new_job_status=next_status,
                )
                return current_job

            if stage == "REVIEWING":
                current_job, _ = await self.state_machine.finish_stage_attempt(
                    job_id=current_job.job_id,
                    attempt_id=attempt.attempt_id,
                    exit_reason="COMPLETED",
                    new_job_status="READY_FOR_PR",
                )
                await generate_pr_evidence_md(
                    self.repo,
                    current_job.job_id,
                    output_dir=self.evidence_path(current_job.job_id).parent,
                )
                return current_job

        return current_job

    async def stop_job(
        self,
        *,
        job_id: str,
        expected_state_version: int,
    ) -> JobRecord:
        job = await self.repo.get_job(job_id)
        if job.state_version != expected_state_version:
            raise InvariantViolationError(
                f"state_version mismatch for {job_id}: expected {expected_state_version}, got {job.state_version}"
            )
        task = self._active_tasks.pop(job_id, None)
        if task is not None and not task.done():
            task.cancel()

        if job.locked_by_attempt_id is not None:
            attempt_id = job.locked_by_attempt_id
            await self.supervisor.kill_cgroup(attempt_id)
            self.proxy.revoke_attempt(attempt_id)
            updated_job, _ = await self.state_machine.finish_stage_attempt(
                job_id=job_id,
                attempt_id=attempt_id,
                exit_reason="MANUAL_STOP",
                new_job_status="PAUSED_MANUAL",
            )
        else:
            updated_job = await self.repo.update_job_status(
                job_id=job_id,
                new_status="PAUSED_MANUAL",
                expected_state_version=job.state_version,
            )

        await generate_handoff_md(
            self.repo,
            job_id,
            next_action="Resume stage when ready.",
            output_path=self.handoff_path(job_id),
        )
        await self._emit(
            job_id=job_id,
            event_type="job.stopped",
            payload={"status": updated_job.status, "state_version": updated_job.state_version},
        )
        return updated_job
