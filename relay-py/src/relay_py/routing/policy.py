from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VALID_POLICY_PROFILES = frozenset({"standard", "local_only"})
VALID_BILLING_MODES = frozenset({"free", "included", "local", "metered"})
DEFAULT_PERSONAL_CONFIG = Path.home() / ".config" / "worktree-relay" / "config.toml"


class PolicyError(ValueError):
    """Raised when configuration or repository policy is invalid or violated."""


@dataclass(frozen=True)
class RoleAssignment:
    runtime: str
    model: str
    account: str


@dataclass(frozen=True)
class OwnershipRule:
    pattern: str
    owners: tuple[str, ...]
    require_explicit_signoff: bool = False


@dataclass(frozen=True)
class ResolvedPolicy:
    policy_profile: str = "standard"
    allowed_accounts: tuple[str, ...] = ()
    free_first: bool = True
    metered_allowance_usd: float = 0.0
    auto_fallback: bool = False
    roles: dict[str, RoleAssignment] = field(default_factory=dict)
    role_fallbacks: dict[str, tuple[RoleAssignment, ...]] = field(default_factory=dict)
    check_commands: tuple[str, ...] = ()
    skill_paths: tuple[str, ...] = (".agents/skills", "~/.agents/skills")
    allowed_egress_hosts: tuple[str, ...] = (
        "api.anthropic.com",
        "api.openai.com",
        "generativelanguage.googleapis.com",
        "aiplatform.googleapis.com",
    )
    codeowners_enabled: bool = True
    require_codeowners_signoff: bool = False
    default_owners: tuple[str, ...] = ()
    protected_ownership_patterns: tuple[str, ...] = ()
    ownership_rules: tuple[OwnershipRule, ...] = ()


def _load_toml(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    if not isinstance(data, dict):
        raise PolicyError(f"config file {path} must parse to a TOML table")
    return data


def _parse_role_assignment(raw: Any, role_name: str) -> RoleAssignment:
    if isinstance(raw, RoleAssignment):
        return raw
    if not isinstance(raw, Mapping):
        raise PolicyError(f"role '{role_name}' must be a mapping")
    runtime = str(raw.get("runtime", "")).strip()
    model = str(raw.get("model", "")).strip()
    account = str(raw.get("account", "")).strip()
    if not runtime or not model or not account:
        raise PolicyError(f"role '{role_name}' must specify runtime, model, and account")
    return RoleAssignment(runtime=runtime, model=model, account=account)


def resolve_policy(
    *,
    repo_path: Path | str | None = None,
    personal_config_path: Path | None = DEFAULT_PERSONAL_CONFIG,
    run_override: Mapping[str, Any] | None = None,
) -> ResolvedPolicy:
    """Resolves policy in strict precedence:
    1. Per-Run Override
    2. Repository Policy (.worktree-relay.toml)
    3. Personal Defaults (~/.config/worktree-relay/config.toml)
    4. System Baseline (all role models unset, metered_allowance_usd = 0.0)
    """
    personal_data = _load_toml(personal_config_path)
    repo_cfg_path = (Path(repo_path) / ".worktree-relay.toml") if repo_path else None
    repo_data = _load_toml(repo_cfg_path)
    override_data = dict(run_override) if run_override else {}

    layers = (personal_data, repo_data, override_data)

    policy_profile = "standard"
    allowed_accounts: tuple[str, ...] = ()
    free_first = True
    metered_allowance_usd = 0.0
    auto_fallback = False
    roles: dict[str, RoleAssignment] = {}
    role_fallbacks: dict[str, tuple[RoleAssignment, ...]] = {}
    check_commands: tuple[str, ...] = ()
    skill_paths: tuple[str, ...] = (".agents/skills", "~/.agents/skills")
    allowed_egress_hosts: tuple[str, ...] = ResolvedPolicy().allowed_egress_hosts
    codeowners_enabled = True
    require_codeowners_signoff = False
    default_owners: tuple[str, ...] = ()
    protected_ownership_patterns: tuple[str, ...] = ()
    ownership_rules: tuple[OwnershipRule, ...] = ()

    for layer in layers:
        if not layer:
            continue
        if "policy_profile" in layer:
            profile = str(layer["policy_profile"])
            if profile not in VALID_POLICY_PROFILES:
                raise PolicyError(f"unsupported policy_profile: {profile!r}")
            policy_profile = profile
        if "allowed_accounts" in layer:
            allowed_accounts = tuple(str(a) for a in layer["allowed_accounts"])
        if "free_first" in layer:
            free_first = bool(layer["free_first"])
        if "metered_allowance_usd" in layer:
            allowance = float(layer["metered_allowance_usd"])
            if allowance < 0.0:
                raise PolicyError("metered_allowance_usd cannot be negative")
            metered_allowance_usd = allowance
        if "auto_fallback" in layer:
            auto_fallback = bool(layer["auto_fallback"])
        if "roles" in layer and isinstance(layer["roles"], Mapping):
            for role_name, val in layer["roles"].items():
                if val is None:
                    roles.pop(str(role_name), None)
                else:
                    roles[str(role_name)] = _parse_role_assignment(val, str(role_name))
        if "fallbacks" in layer and isinstance(layer["fallbacks"], Mapping):
            for role_name, entries in layer["fallbacks"].items():
                if not isinstance(entries, list):
                    raise PolicyError(f"fallbacks.{role_name} must be a list")
                role_fallbacks[str(role_name)] = tuple(
                    _parse_role_assignment(item, str(role_name)) for item in entries
                )
        if "checks" in layer and isinstance(layer["checks"], Mapping):
            cmds = layer["checks"].get("commands")
            if cmds is not None:
                check_commands = tuple(str(c) for c in cmds)
        if "skills" in layer and isinstance(layer["skills"], Mapping):
            paths = layer["skills"].get("paths")
            if paths is not None:
                skill_paths = tuple(os.path.expanduser(str(p)) for p in paths)
        if "egress" in layer and isinstance(layer["egress"], Mapping):
            hosts = layer["egress"].get("allowed_hosts")
            if hosts is not None:
                allowed_egress_hosts = tuple(str(h).lower() for h in hosts)
        if "ownership" in layer and isinstance(layer["ownership"], Mapping):
            own = layer["ownership"]
            if "codeowners_enabled" in own:
                codeowners_enabled = bool(own["codeowners_enabled"])
            if "require_codeowners_signoff" in own:
                require_codeowners_signoff = bool(own["require_codeowners_signoff"])
            if "default_owners" in own and isinstance(own["default_owners"], list):
                default_owners = tuple(str(o).strip() for o in own["default_owners"] if str(o).strip())
            if "protected_patterns" in own and isinstance(own["protected_patterns"], list):
                protected_ownership_patterns = tuple(
                    str(p).strip() for p in own["protected_patterns"] if str(p).strip()
                )
            if "rules" in own and isinstance(own["rules"], list):
                parsed_rules: list[OwnershipRule] = []
                for idx_r, raw_rule in enumerate(own["rules"]):
                    if not isinstance(raw_rule, Mapping):
                        raise PolicyError(f"ownership.rules[{idx_r}] must be a mapping")
                    pat = str(raw_rule.get("pattern", "")).strip()
                    raw_owners = raw_rule.get("owners", [])
                    if isinstance(raw_owners, str):
                        owners = tuple(o.strip() for o in raw_owners.split(",") if o.strip())
                    elif isinstance(raw_owners, list):
                        owners = tuple(str(o).strip() for o in raw_owners if str(o).strip())
                    else:
                        owners = ()
                    if not pat or not owners:
                        raise PolicyError(
                            f"ownership.rules[{idx_r}] must specify non-empty pattern and owners"
                        )
                    parsed_rules.append(
                        OwnershipRule(
                            pattern=pat,
                            owners=owners,
                            require_explicit_signoff=bool(
                                raw_rule.get("require_explicit_signoff", False)
                            ),
                        )
                    )
                ownership_rules = tuple(parsed_rules)

    return ResolvedPolicy(
        policy_profile=policy_profile,
        allowed_accounts=allowed_accounts,
        free_first=free_first,
        metered_allowance_usd=metered_allowance_usd,
        auto_fallback=auto_fallback,
        roles=roles,
        role_fallbacks=role_fallbacks,
        check_commands=check_commands,
        skill_paths=skill_paths,
        allowed_egress_hosts=allowed_egress_hosts,
        codeowners_enabled=codeowners_enabled,
        require_codeowners_signoff=require_codeowners_signoff,
        default_owners=default_owners,
        protected_ownership_patterns=protected_ownership_patterns,
        ownership_rules=ownership_rules,
    )


def check_route_policy(
    policy: ResolvedPolicy,
    *,
    account_id: str,
    billing_mode: str,
    user_approved_metered: bool = False,
) -> tuple[bool, str | None]:
    if billing_mode not in VALID_BILLING_MODES:
        return False, f"unsupported billing_mode: {billing_mode}"
    if policy.allowed_accounts and account_id not in policy.allowed_accounts:
        return False, f"account '{account_id}' is not in repository allowed_accounts"
    if policy.policy_profile == "local_only" and billing_mode != "local":
        return False, f"local_only policy blocks non-local billing_mode '{billing_mode}'"
    if (
        billing_mode == "metered"
        and policy.metered_allowance_usd <= 0.0
        and not user_approved_metered
    ):
        return False, "metered route blocked: metered_allowance_usd is 0.0 and no approval granted"
    return True, None
