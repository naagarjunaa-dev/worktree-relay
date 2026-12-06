from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from relay_py.db.repository import RelayRepository
from relay_py.engine.handoff import generate_handoff_md
from relay_py.engine.state_machine import JobStateMachine
from relay_py.routing.policy import ResolvedPolicy, RoleAssignment, check_route_policy

if TYPE_CHECKING:
    from relay_py.adapters.base import ProviderAdapter

BILLING_PRIORITY = {
    "local": 0,
    "free": 1,
    "included": 2,
    "metered": 3,
}

STAGE_TO_ROLE = {
    "PLANNING": "plan",
    "IMPLEMENTING": "implement",
    "VERIFYING": "verify",
    "REVIEWING": "review",
}


class NoEligibleRouteError(RuntimeError):
    """Raised when no configured provider/account passes capabilities and policy guards."""


@dataclass(frozen=True)
class SelectedRoute:
    runtime_id: str
    model_id: str
    account_id: str
    billing_mode: str
    routing_reason: str


@dataclass(frozen=True)
class InterceptionOutcome:
    exit_reason: str
    handoff_md: str
    auto_fell_back: bool
    next_route: SelectedRoute | None
    push_payload: dict[str, str] | None


def normalize_limit_reason(status_code: int | None = None, message: str = "") -> str | None:
    msg = message.lower()
    if status_code == 429 or "429" in msg or "rate limit" in msg or "too many requests" in msg:
        return "RATE_LIMITED"
    if "quota" in msg or "insufficient_quota" in msg or "credit balance" in msg:
        return "QUOTA_EXHAUSTED"
    if status_code in (401, 403) or "token expired" in msg or "auth expired" in msg:
        return "AUTH_EXPIRED"
    return None


def stage_requires_write(stage: str) -> bool:
    return stage in {"IMPLEMENTING", "VERIFYING"}


async def select_route(
    *,
    stage: str,
    policy: ResolvedPolicy,
    adapters: dict[str, ProviderAdapter],
    user_approved_metered: bool = False,
    exclude_routes: set[tuple[str, str, str]] | None = None,
) -> SelectedRoute:
    """Walks the developer's configured role assignment + fallbacks under Free-first & policy rules."""
    role = STAGE_TO_ROLE.get(stage)
    if role is None:
        raise NoEligibleRouteError(f"unsupported stage for routing: {stage}")

    ordered: list[RoleAssignment] = []
    if role in policy.roles:
        ordered.append(policy.roles[role])
    ordered.extend(policy.role_fallbacks.get(role, ()))
    if not ordered:
        raise NoEligibleRouteError(
            f"no runtime/model configured for role '{role}' (zero unset-default bias)"
        )

    excluded = exclude_routes or set()
    needs_write = stage_requires_write(stage)
    evaluated: list[tuple[int, int, SelectedRoute]] = []
    reasons: list[str] = []

    for idx, candidate in enumerate(ordered):
        key = (candidate.runtime, candidate.model, candidate.account)
        if key in excluded:
            reasons.append(f"{candidate.runtime}/{candidate.account}: skipped (excluded)")
            continue

        adapter = adapters.get(candidate.runtime)
        if adapter is None:
            reasons.append(f"{candidate.runtime}: adapter not registered")
            continue

        entitlement = await adapter.check_entitlement(candidate.account, policy)
        if not entitlement.authorized:
            reasons.append(
                f"{candidate.runtime}/{candidate.account}: {entitlement.reason or 'unauthorized'}"
            )
            continue

        allowed, policy_reason = check_route_policy(
            policy,
            account_id=candidate.account,
            billing_mode=entitlement.billing_mode,
            user_approved_metered=user_approved_metered,
        )
        if not allowed:
            reasons.append(f"{candidate.runtime}/{candidate.account}: {policy_reason}")
            continue

        caps = await adapter.discover()
        matched_cap = next((c for c in caps if c.model_id == candidate.model), None)
        if matched_cap is None:
            # Allow explicitly configured model IDs when the CLI/runtime itself is enabled
            # and satisfies the stage's capabilities (avoids blocking newer model releases).
            enabled_caps = [c for c in caps if c.enabled]
            stage_compatible = [
                c
                for c in enabled_caps
                if (
                    (c.can_edit_files and c.can_run_shell)
                    if needs_write
                    else c.can_read_only
                )
            ]
            if stage_compatible and candidate.runtime != "local-model":
                matched_cap = stage_compatible[0]
            else:
                reasons.append(f"{candidate.runtime}/{candidate.model}: model not discovered")
                continue
        if not matched_cap.enabled:
            reasons.append(
                f"{candidate.runtime}/{candidate.model}: {matched_cap.disabled_reason or 'disabled'}"
            )
            continue
        if needs_write and not (matched_cap.can_edit_files and matched_cap.can_run_shell):
            reasons.append(
                f"{candidate.runtime}/{candidate.model}: lacks write/shell capability for {stage}"
            )
            continue
        if not needs_write and not matched_cap.can_read_only:
            reasons.append(
                f"{candidate.runtime}/{candidate.model}: lacks read-only capability for {stage}"
            )
            continue

        priority = BILLING_PRIORITY[entitlement.billing_mode] if policy.free_first else 0
        reason = (
            f"selected {entitlement.billing_mode} route ({candidate.runtime}/{candidate.model})"
            if idx == 0
            else f"fallback #{idx} ({entitlement.billing_mode})"
        )
        evaluated.append(
            (
                priority,
                idx,
                SelectedRoute(
                    runtime_id=candidate.runtime,
                    model_id=candidate.model,
                    account_id=candidate.account,
                    billing_mode=entitlement.billing_mode,
                    routing_reason=reason,
                ),
            )
        )

    if not evaluated:
        raise NoEligibleRouteError("; ".join(reasons) or "no eligible routes")

    evaluated.sort(key=lambda item: (item[0], item[1]))
    return evaluated[0][2]


def build_generic_push_payload(job_id: str) -> dict[str, str]:
    """Generic lock-screen privacy rule: never include repo names, file paths, code, or errors."""
    return {
        "title": "Worktree Relay",
        "body": f"Worktree Relay: Job #{job_id} requires attention",
        "job_id": job_id,
    }


async def handle_limit_interception(
    *,
    repo: RelayRepository,
    state_machine: JobStateMachine,
    job_id: str,
    attempt_id: str,
    stage: str,
    exit_reason: str,
    policy: ResolvedPolicy,
    adapters: dict[str, ProviderAdapter],
    handoff_output_path: Path | None = None,
    push_sender: Callable[[dict[str, str]], Awaitable[None]] | None = None,
) -> InterceptionOutcome:
    """Executes the 4-step quota/rate-limit interception protocol."""
    attempt = await repo.get_attempt(attempt_id)
    await state_machine.finish_stage_attempt(
        job_id=job_id,
        attempt_id=attempt_id,
        exit_reason=exit_reason,
        new_job_status="PAUSED_QUOTA",
    )

    handoff_md = await generate_handoff_md(
        repo,
        job_id,
        next_action=f"Resume {stage} from SNAPSHOT_SHA using an eligible fallback route.",
        output_path=handoff_output_path,
    )

    await repo.append_event(
        job_id=job_id,
        attempt_id=attempt_id,
        event_type="route.limit_intercepted",
        payload={
            "runtime_id": attempt.runtime_id,
            "model_id": attempt.model_id,
            "account_id": attempt.account_id,
            "billing_mode": attempt.billing_mode,
            "exit_reason": exit_reason,
        },
    )

    next_route: SelectedRoute | None = None
    if policy.auto_fallback:
        excluded = {(attempt.runtime_id, attempt.model_id, attempt.account_id)}
        try:
            candidate = await select_route(
                stage=stage,
                policy=policy,
                adapters=adapters,
                user_approved_metered=False,
                exclude_routes=excluded,
            )
            if candidate.billing_mode in {"local", "free", "included"}:
                next_route = candidate
        except NoEligibleRouteError:
            next_route = None

    if next_route is not None:
        return InterceptionOutcome(
            exit_reason=exit_reason,
            handoff_md=handoff_md,
            auto_fell_back=True,
            next_route=next_route,
            push_payload=None,
        )

    push_payload = build_generic_push_payload(job_id)
    if push_sender is not None:
        await push_sender(push_payload)

    return InterceptionOutcome(
        exit_reason=exit_reason,
        handoff_md=handoff_md,
        auto_fell_back=False,
        next_route=None,
        push_payload=push_payload,
    )
