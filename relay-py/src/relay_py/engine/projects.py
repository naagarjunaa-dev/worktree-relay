from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from relay_py.routing.policy import (
    OwnershipRule,
    ResolvedPolicy,
    RoleAssignment,
    resolve_policy,
)

WORKFLOWS_REL_PATH = Path(".worktree-relay") / "workflows.json"
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class ProjectError(ValueError):
    """Raised when project discovery, creation, or workflow persistence fails."""


class NodePosition(BaseModel):
    x: float = 0.0
    y: float = 0.0


class WorkflowNode(BaseModel):
    id: str
    type: Literal["start", "task", "approval", "check", "end"]
    label: str
    position: NodePosition = Field(default_factory=NodePosition)
    config: dict[str, Any] = Field(default_factory=dict)


class WorkflowEdge(BaseModel):
    id: str
    source: str
    target: str
    condition: Literal["always", "on_pass", "on_fail"] = "always"
    label: str = ""


class WorkflowDefinition(BaseModel):
    workflow_id: str
    name: str
    description: str = ""
    nodes: list[WorkflowNode]
    edges: list[WorkflowEdge]


class WorkflowCollection(BaseModel):
    version: int = 1
    default_workflow: str = "feature"
    workflows: dict[str, WorkflowDefinition]


@dataclass(frozen=True)
class ProjectSummary:
    slug: str
    name: str
    path: str
    is_git_repo: bool
    current_branch: str | None
    detected_stack: tuple[str, ...]
    has_relay_config: bool
    has_workflows: bool
    policy_profile: str
    workflow_names: tuple[str, ...]
    active_thread_count: int = 0
    auto_fallback: bool = False


def default_feature_workflow() -> WorkflowDefinition:
    return WorkflowDefinition(
        workflow_id="feature",
        name="Feature Workflow",
        description="Structured Plan -> Mobile/Desktop Approval -> Implement -> Checks -> Review",
        nodes=[
            WorkflowNode(
                id="start",
                type="start",
                label="Start",
                position=NodePosition(x=40, y=140),
            ),
            WorkflowNode(
                id="plan",
                type="task",
                label="Plan",
                position=NodePosition(x=200, y=140),
                config={
                    "stage": "PLANNING",
                    "access": "read_only",
                    "runtime": "",
                    "model": "",
                    "account": "",
                    "prompt_template": "Analyze the codebase and produce a concise implementation plan.",
                },
            ),
            WorkflowNode(
                id="approve",
                type="approval",
                label="Approve Plan",
                position=NodePosition(x=400, y=140),
                config={"message": "Review and approve plan before editing code."},
            ),
            WorkflowNode(
                id="implement",
                type="task",
                label="Implement",
                position=NodePosition(x=600, y=140),
                config={
                    "stage": "IMPLEMENTING",
                    "access": "write",
                    "runtime": "",
                    "model": "",
                    "account": "",
                    "prompt_template": "Implement the approved plan cleanly with tests.",
                },
            ),
            WorkflowNode(
                id="verify",
                type="check",
                label="Checks Gate",
                position=NodePosition(x=810, y=140),
                config={"commands": [], "max_retries": 2},
            ),
            WorkflowNode(
                id="review",
                type="task",
                label="Review",
                position=NodePosition(x=1020, y=140),
                config={
                    "stage": "REVIEWING",
                    "access": "read_only",
                    "runtime": "",
                    "model": "",
                    "account": "",
                    "prompt_template": "Review the diff against the plan and verify edge cases.",
                },
            ),
            WorkflowNode(
                id="end",
                type="end",
                label="Ready for PR",
                position=NodePosition(x=1220, y=140),
            ),
        ],
        edges=[
            WorkflowEdge(id="e-start-plan", source="start", target="plan"),
            WorkflowEdge(id="e-plan-approve", source="plan", target="approve"),
            WorkflowEdge(id="e-approve-impl", source="approve", target="implement"),
            WorkflowEdge(id="e-impl-verify", source="implement", target="verify"),
            WorkflowEdge(
                id="e-verify-pass",
                source="verify",
                target="review",
                condition="on_pass",
                label="pass",
            ),
            WorkflowEdge(
                id="e-verify-fail",
                source="verify",
                target="implement",
                condition="on_fail",
                label="fail (retry)",
            ),
            WorkflowEdge(id="e-review-end", source="review", target="end"),
        ],
    )


def default_bugfix_workflow() -> WorkflowDefinition:
    return WorkflowDefinition(
        workflow_id="bugfix",
        name="Bugfix Workflow",
        description="Fast Fix -> Snapshot Checks -> Review (skips upfront plan ceremony)",
        nodes=[
            WorkflowNode(
                id="start",
                type="start",
                label="Start Bugfix",
                position=NodePosition(x=40, y=140),
            ),
            WorkflowNode(
                id="fix",
                type="task",
                label="Reproduce & Fix",
                position=NodePosition(x=240, y=140),
                config={
                    "stage": "IMPLEMENTING",
                    "access": "write",
                    "runtime": "",
                    "model": "",
                    "account": "",
                    "prompt_template": "Reproduce the bug, implement the minimal fix, and add a regression test.",
                },
            ),
            WorkflowNode(
                id="verify",
                type="check",
                label="Verify Fix",
                position=NodePosition(x=470, y=140),
                config={"commands": [], "max_retries": 2},
            ),
            WorkflowNode(
                id="review",
                type="task",
                label="Quick Review",
                position=NodePosition(x=700, y=140),
                config={
                    "stage": "REVIEWING",
                    "access": "read_only",
                    "runtime": "",
                    "model": "",
                    "account": "",
                    "prompt_template": "Confirm fix completeness and zero regressions.",
                },
            ),
            WorkflowNode(
                id="end",
                type="end",
                label="Ready to Merge",
                position=NodePosition(x=910, y=140),
            ),
        ],
        edges=[
            WorkflowEdge(id="e-b-start-fix", source="start", target="fix"),
            WorkflowEdge(id="e-b-fix-verify", source="fix", target="verify"),
            WorkflowEdge(
                id="e-b-verify-pass",
                source="verify",
                target="review",
                condition="on_pass",
                label="pass",
            ),
            WorkflowEdge(
                id="e-b-verify-fail",
                source="verify",
                target="fix",
                condition="on_fail",
                label="fail (retry)",
            ),
            WorkflowEdge(id="e-b-review-end", source="review", target="end"),
        ],
    )


def default_workflow_collection() -> WorkflowCollection:
    return WorkflowCollection(
        version=1,
        default_workflow="feature",
        workflows={
            "feature": default_feature_workflow(),
            "bugfix": default_bugfix_workflow(),
        },
    )


def validate_project_slug(slug: str) -> str:
    cleaned = slug.strip()
    if not SLUG_RE.match(cleaned) or cleaned in {".", ".."}:
        raise ProjectError(
            "project slug must be 1-64 chars (letters, digits, '.', '_', '-') and not '.' or '..'"
        )
    return cleaned


def detect_project_stack(project_dir: Path) -> tuple[str, ...]:
    markers: list[tuple[str, str]] = [
        ("Cargo.toml", "rust"),
        ("pyproject.toml", "python"),
        ("requirements.txt", "python"),
        ("package.json", "typescript"),
        ("tsconfig.json", "typescript"),
        ("go.mod", "go"),
        ("Dockerfile", "docker"),
        ("docker-compose.yml", "docker"),
    ]
    found: list[str] = []
    for filename, tag in markers:
        if (project_dir / filename).exists() and tag not in found:
            found.append(tag)
    if (project_dir / "web" / "package.json").exists() and "typescript" not in found:
        found.append("typescript")
    if (project_dir / "supervisor-rs" / "Cargo.toml").exists() and "rust" not in found:
        found.append("rust")
    if (project_dir / "relay-py" / "pyproject.toml").exists() and "python" not in found:
        found.append("python")
    return tuple(found)


def _git_branch(project_dir: Path) -> str | None:
    if not (project_dir / ".git").exists():
        return None
    proc = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=project_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def load_workflows(project_dir: Path) -> WorkflowCollection:
    wf_file = project_dir / WORKFLOWS_REL_PATH
    if not wf_file.is_file():
        return default_workflow_collection()
    raw = json.loads(wf_file.read_text(encoding="utf-8"))
    return WorkflowCollection.model_validate(raw)


def save_workflows(project_dir: Path, collection: WorkflowCollection) -> WorkflowCollection:
    wf_file = project_dir / WORKFLOWS_REL_PATH
    wf_file.parent.mkdir(parents=True, exist_ok=True)
    wf_file.write_text(collection.model_dump_json(indent=2) + "\n", encoding="utf-8")
    _sync_toml_from_workflows(project_dir, collection)
    return collection


def _toml_quote(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _write_relay_toml(
    project_dir: Path,
    *,
    policy_profile: str,
    allowed_accounts: tuple[str, ...],
    free_first: bool,
    metered_allowance_usd: float,
    auto_fallback: bool,
    roles: dict[str, dict[str, str]],
    check_commands: tuple[str, ...],
    skill_paths: tuple[str, ...],
    role_fallbacks: dict[str, tuple[RoleAssignment, ...]] | None = None,
    codeowners_enabled: bool = True,
    require_codeowners_signoff: bool = False,
    default_owners: tuple[str, ...] = (),
    protected_ownership_patterns: tuple[str, ...] = (),
    ownership_rules: tuple[OwnershipRule, ...] = (),
) -> None:
    accounts_str = ", ".join(_toml_quote(a) for a in allowed_accounts)
    checks_str = ", ".join(_toml_quote(c) for c in check_commands)
    skills_str = ", ".join(_toml_quote(s) for s in skill_paths)

    lines = [
        "# Worktree Relay repository policy",
        f"policy_profile = {_toml_quote(policy_profile)}",
        f"allowed_accounts = [{accounts_str}]",
        f"free_first = {'true' if free_first else 'false'}",
        f"metered_allowance_usd = {metered_allowance_usd}",
        f"auto_fallback = {'true' if auto_fallback else 'false'}",
        "",
        "[roles]",
    ]
    for role_name, cfg in sorted(roles.items()):
        rt = _toml_quote(cfg["runtime"])
        md = _toml_quote(cfg["model"])
        ac = _toml_quote(cfg["account"])
        lines.append(f"{role_name} = {{ runtime = {rt}, model = {md}, account = {ac} }}")

    if role_fallbacks:
        lines.extend(["", "[fallbacks]"])
        for role_name, entries in sorted(role_fallbacks.items()):
            formatted = ", ".join(
                f"{{ runtime = {_toml_quote(e.runtime)}, model = {_toml_quote(e.model)}, account = {_toml_quote(e.account)} }}"
                for e in entries
            )
            lines.append(f"{role_name} = [{formatted}]")

    lines.extend(
        [
            "",
            "[checks]",
            f"commands = [{checks_str}]",
            "",
            "[skills]",
            f"paths = [{skills_str}]",
            "",
            "[ownership]",
            f"codeowners_enabled = {'true' if codeowners_enabled else 'false'}",
            f"require_codeowners_signoff = {'true' if require_codeowners_signoff else 'false'}",
            f"default_owners = [{', '.join(_toml_quote(o) for o in default_owners)}]",
            f"protected_patterns = [{', '.join(_toml_quote(p) for p in protected_ownership_patterns)}]",
        ]
    )
    for rule in ownership_rules:
        owners_str = ", ".join(_toml_quote(o) for o in rule.owners)
        req_str = "true" if rule.require_explicit_signoff else "false"
        lines.extend(
            [
                "",
                "[[ownership.rules]]",
                f"pattern = {_toml_quote(rule.pattern)}",
                f"owners = [{owners_str}]",
                f"require_explicit_signoff = {req_str}",
            ]
        )
    lines.append("")
    (project_dir / ".worktree-relay.toml").write_text("\n".join(lines), encoding="utf-8")


def update_project_policy(
    project_dir: Path,
    *,
    auto_fallback: bool | None = None,
    policy_profile: str | None = None,
    allowed_accounts: tuple[str, ...] | None = None,
    check_commands: tuple[str, ...] | None = None,
    codeowners_enabled: bool | None = None,
    require_codeowners_signoff: bool | None = None,
    default_owners: tuple[str, ...] | None = None,
    protected_ownership_patterns: tuple[str, ...] | None = None,
    ownership_rules: tuple[OwnershipRule, ...] | None = None,
    personal_config_path: Path | None = None,
) -> ResolvedPolicy:
    existing = resolve_policy(repo_path=project_dir, personal_config_path=None)
    roles: dict[str, dict[str, str]] = {
        k: {"runtime": v.runtime, "model": v.model, "account": v.account}
        for k, v in existing.roles.items()
    }
    _write_relay_toml(
        project_dir,
        policy_profile=policy_profile if policy_profile is not None else existing.policy_profile,
        allowed_accounts=(
            allowed_accounts if allowed_accounts is not None else existing.allowed_accounts
        ),
        free_first=existing.free_first,
        metered_allowance_usd=existing.metered_allowance_usd,
        auto_fallback=auto_fallback if auto_fallback is not None else existing.auto_fallback,
        roles=roles,
        check_commands=check_commands if check_commands is not None else existing.check_commands,
        skill_paths=existing.skill_paths,
        role_fallbacks=existing.role_fallbacks,
        codeowners_enabled=(
            codeowners_enabled if codeowners_enabled is not None else existing.codeowners_enabled
        ),
        require_codeowners_signoff=(
            require_codeowners_signoff
            if require_codeowners_signoff is not None
            else existing.require_codeowners_signoff
        ),
        default_owners=default_owners if default_owners is not None else existing.default_owners,
        protected_ownership_patterns=(
            protected_ownership_patterns
            if protected_ownership_patterns is not None
            else existing.protected_ownership_patterns
        ),
        ownership_rules=(
            ownership_rules if ownership_rules is not None else existing.ownership_rules
        ),
    )
    return resolve_policy(repo_path=project_dir, personal_config_path=personal_config_path)


def _sync_toml_from_workflows(project_dir: Path, collection: WorkflowCollection) -> None:
    existing = resolve_policy(repo_path=project_dir, personal_config_path=None)
    roles: dict[str, dict[str, str]] = {
        k: {"runtime": v.runtime, "model": v.model, "account": v.account}
        for k, v in existing.roles.items()
    }
    check_commands: list[str] = list(existing.check_commands)

    primary = collection.workflows.get(collection.default_workflow) or next(
        iter(collection.workflows.values()), None
    )
    if primary is not None:
        stage_to_role = {
            "PLANNING": "plan",
            "IMPLEMENTING": "implement",
            "VERIFYING": "verify",
            "REVIEWING": "review",
        }
        for node in primary.nodes:
            if node.type == "task":
                stage = str(node.config.get("stage", "")).upper()
                role = stage_to_role.get(stage)
                rt = str(node.config.get("runtime", "")).strip()
                md = str(node.config.get("model", "")).strip()
                ac = str(node.config.get("account", "")).strip()
                if role and rt and md and ac:
                    roles[role] = {"runtime": rt, "model": md, "account": ac}
            elif node.type == "check":
                cmds = node.config.get("commands")
                if isinstance(cmds, list) and cmds:
                    check_commands = [str(c) for c in cmds if str(c).strip()]

    _write_relay_toml(
        project_dir,
        policy_profile=existing.policy_profile,
        allowed_accounts=existing.allowed_accounts,
        free_first=existing.free_first,
        metered_allowance_usd=existing.metered_allowance_usd,
        auto_fallback=existing.auto_fallback,
        roles=roles,
        check_commands=tuple(check_commands),
        skill_paths=existing.skill_paths,
        role_fallbacks=existing.role_fallbacks,
        codeowners_enabled=existing.codeowners_enabled,
        require_codeowners_signoff=existing.require_codeowners_signoff,
        default_owners=existing.default_owners,
        protected_ownership_patterns=existing.protected_ownership_patterns,
        ownership_rules=existing.ownership_rules,
    )


def inspect_project(
    project_dir: Path,
    *,
    personal_config_path: Path | None = None,
    active_thread_count: int = 0,
) -> ProjectSummary:
    policy = resolve_policy(repo_path=project_dir, personal_config_path=personal_config_path)
    has_wf = (project_dir / WORKFLOWS_REL_PATH).is_file()
    wf_collection = load_workflows(project_dir) if has_wf else default_workflow_collection()
    return ProjectSummary(
        slug=project_dir.name,
        name=project_dir.name,
        path=str(project_dir.resolve()),
        is_git_repo=(project_dir / ".git").exists(),
        current_branch=_git_branch(project_dir),
        detected_stack=detect_project_stack(project_dir),
        has_relay_config=(project_dir / ".worktree-relay.toml").is_file(),
        has_workflows=has_wf,
        policy_profile=policy.policy_profile,
        workflow_names=tuple(wf_collection.workflows.keys()),
        active_thread_count=active_thread_count,
        auto_fallback=policy.auto_fallback,
    )


def scan_projects(
    projects_dir: Path,
    *,
    personal_config_path: Path | None = None,
    thread_counts_by_path: dict[str, int] | None = None,
) -> list[ProjectSummary]:
    if not projects_dir.is_dir():
        return []
    counts = thread_counts_by_path or {}
    summaries: list[ProjectSummary] = []
    for child in sorted(projects_dir.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        resolved_str = str(child.resolve())
        summaries.append(
            inspect_project(
                child,
                personal_config_path=personal_config_path,
                active_thread_count=counts.get(resolved_str, 0),
            )
        )
    return summaries


def create_project(
    projects_dir: Path,
    *,
    slug: str,
    init_git: bool = True,
    policy_profile: str = "standard",
    allowed_accounts: tuple[str, ...] = (),
    check_commands: tuple[str, ...] = (),
    workflows: WorkflowCollection | None = None,
    personal_config_path: Path | None = None,
) -> ProjectSummary:
    clean_slug = validate_project_slug(slug)
    projects_dir.mkdir(parents=True, exist_ok=True)
    target = (projects_dir / clean_slug).resolve()
    if target.parent != projects_dir.resolve():
        raise ProjectError("invalid project path traversal")
    target.mkdir(parents=True, exist_ok=True)

    if init_git and not (target / ".git").exists():
        subprocess.run(
            ["git", "init", "-b", "main"],
            cwd=target,
            capture_output=True,
            text=True,
            check=True,
        )
        # Ensure local repo has author identity if host git config is unset.
        for cfg_key, fallback_val in (
            ("user.email", "relay@localhost"),
            ("user.name", "Worktree Relay"),
        ):
            chk = subprocess.run(
                ["git", "config", cfg_key],
                cwd=target,
                capture_output=True,
                text=True,
                check=False,
            )
            if chk.returncode != 0 or not chk.stdout.strip():
                subprocess.run(
                    ["git", "config", cfg_key, fallback_val],
                    cwd=target,
                    check=True,
                )

    _write_relay_toml(
        target,
        policy_profile=policy_profile,
        allowed_accounts=allowed_accounts,
        free_first=True,
        metered_allowance_usd=0.0,
        auto_fallback=False,
        roles={},
        check_commands=check_commands,
        skill_paths=(".agents/skills", "~/.agents/skills"),
    )
    wf_col = workflows or default_workflow_collection()
    save_workflows(target, wf_col)

    readme = target / "README.md"
    if not readme.exists():
        readme.write_text(f"# {clean_slug}\n", encoding="utf-8")

    if init_git and _git_branch(target) is None:
        # No HEAD commit yet; commit initial scaffold so `git worktree add` works cleanly.
        subprocess.run(["git", "add", "-A"], cwd=target, check=True)
        subprocess.run(
            ["git", "commit", "-m", "Initialize Worktree Relay project"],
            cwd=target,
            capture_output=True,
            text=True,
            check=True,
        )

    return inspect_project(target, personal_config_path=personal_config_path)


def project_summary_dict(summary: ProjectSummary) -> dict[str, Any]:
    return asdict(summary)
