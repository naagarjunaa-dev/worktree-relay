from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from relay_py.adapters.base import ModelCapability
    from relay_py.routing.policy import ResolvedPolicy

WRITE_TOOLS = frozenset({"edit_file", "create_file", "write_file", "write", "edit"})
SHELL_TOOLS = frozenset({"run_command", "run_shell", "bash", "shell"})


class SkillPolicyError(RuntimeError):
    """Raised when matched skills violate repository policy or role/model capabilities."""

    def __init__(self, violations: list[SkillViolation]) -> None:
        self.violations = violations
        summary = "; ".join(f"{v.skill_name}: {v.reason}" for v in violations)
        super().__init__(f"BLOCKED_POLICY: {summary}")


@dataclass(frozen=True)
class SkillSpec:
    name: str
    path: Path
    sha256: str
    required_tools: tuple[str, ...]
    requires_network: bool
    min_role_access: str  # "read_only" | "write"
    description: str = ""
    repo_local: bool = False


@dataclass(frozen=True)
class SkillViolation:
    skill_name: str
    skill_path: str
    reason: str
    suggested_action: str


@dataclass(frozen=True)
class SkillEvaluationResult:
    allowed: bool
    matched_skills: tuple[SkillSpec, ...]
    violations: tuple[SkillViolation, ...]

    def to_event_payload(self) -> dict[str, Any]:
        return {
            "skills": [
                {
                    "name": s.name,
                    "path": str(s.path),
                    "sha256": s.sha256,
                    "requires_network": s.requires_network,
                    "min_role_access": s.min_role_access,
                    "required_tools": list(s.required_tools),
                }
                for s in self.matched_skills
            ]
        }


def _extract_frontmatter(text: str) -> dict[str, Any]:
    if not text.startswith("---"):
        return {}
    lines = text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return {}
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}
    raw_yaml = "\n".join(lines[1:end_idx])
    parsed = yaml.safe_load(raw_yaml)
    return parsed if isinstance(parsed, dict) else {}


def parse_skill_file(skill_md_path: Path, *, repo_local: bool = False) -> SkillSpec:
    raw_bytes = skill_md_path.read_bytes()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    text = raw_bytes.decode("utf-8", errors="replace")
    meta = _extract_frontmatter(text)

    name = str(meta.get("name") or skill_md_path.parent.name).strip()
    raw_tools = meta.get("required_tools") or ()
    if isinstance(raw_tools, str):
        tools = tuple(t.strip().lower() for t in raw_tools.split(",") if t.strip())
    elif isinstance(raw_tools, list):
        tools = tuple(str(t).strip().lower() for t in raw_tools if str(t).strip())
    else:
        tools = ()

    requires_network = bool(meta.get("requires_network", False))
    min_access = str(meta.get("min_role_access", "read_only")).strip().lower()
    if min_access not in {"read_only", "write"}:
        min_access = "read_only"
    description = str(meta.get("description") or "").strip()

    return SkillSpec(
        name=name,
        path=skill_md_path,
        sha256=digest,
        required_tools=tools,
        requires_network=requires_network,
        min_role_access=min_access,
        description=description,
        repo_local=repo_local,
    )


def discover_skills(
    skill_paths: Sequence[str],
    *,
    worktree_path: Path,
) -> list[SkillSpec]:
    """Scans configured skill roots in precedence order, deduplicating by skill name."""
    wt_resolved = worktree_path.resolve()
    seen: dict[str, SkillSpec] = {}

    for raw_root in skill_paths:
        expanded = Path(raw_root).expanduser()
        root = expanded if expanded.is_absolute() else (wt_resolved / expanded)
        if not root.is_dir():
            continue
        resolved_root = root.resolve()
        is_repo_local = resolved_root == wt_resolved or wt_resolved in resolved_root.parents

        candidates: list[Path] = []
        direct_file = resolved_root / "SKILL.md"
        if direct_file.is_file():
            candidates.append(direct_file)
        for child in sorted(resolved_root.iterdir()):
            if child.is_dir():
                skill_md = child / "SKILL.md"
                if skill_md.is_file():
                    candidates.append(skill_md)

        for skill_md in candidates:
            spec = parse_skill_file(skill_md, repo_local=is_repo_local)
            if spec.name not in seen:
                seen[spec.name] = spec

    return list(seen.values())


def evaluate_skills(
    *,
    stage: str,
    policy: ResolvedPolicy,
    capability: ModelCapability,
    worktree_path: Path,
    requested_skills: Sequence[str] | None = None,
) -> SkillEvaluationResult:
    """Validates matched SKILL.md entries against policy_profile, stage access, and model capabilities."""
    discovered = discover_skills(policy.skill_paths, worktree_path=worktree_path)
    by_name = {s.name: s for s in discovered}

    matched: list[SkillSpec] = []
    violations: list[SkillViolation] = []

    if requested_skills is not None:
        for req_name in requested_skills:
            spec = by_name.get(req_name)
            if spec is None:
                violations.append(
                    SkillViolation(
                        skill_name=req_name,
                        skill_path="",
                        reason="requested skill was not found in configured skill paths",
                        suggested_action="Verify [skills].paths or remove the missing skill reference.",
                    )
                )
            else:
                matched.append(spec)
    else:
        matched = [s for s in discovered if s.repo_local]

    is_read_only_stage = stage in {"PLANNING", "REVIEWING"}

    for skill in matched:
        if skill.requires_network and policy.policy_profile == "local_only":
            violations.append(
                SkillViolation(
                    skill_name=skill.name,
                    skill_path=str(skill.path),
                    reason="skill requires network access on a local_only repository",
                    suggested_action="Disable network-requiring skills or switch policy_profile to 'standard'.",
                )
            )
        if skill.min_role_access == "write" and is_read_only_stage:
            violations.append(
                SkillViolation(
                    skill_name=skill.name,
                    skill_path=str(skill.path),
                    reason=f"skill requires write access during read-only stage {stage}",
                    suggested_action="Run this skill in IMPLEMENTING/VERIFYING or reassign a read-only skill.",
                )
            )
        if any(t in WRITE_TOOLS for t in skill.required_tools) and not capability.can_edit_files:
            violations.append(
                SkillViolation(
                    skill_name=skill.name,
                    skill_path=str(skill.path),
                    reason=f"model '{capability.model_id}' lacks file-editing capability required by skill",
                    suggested_action="Reassign this stage to a write-capable worker/model.",
                )
            )
        if any(t in SHELL_TOOLS for t in skill.required_tools) and not capability.can_run_shell:
            violations.append(
                SkillViolation(
                    skill_name=skill.name,
                    skill_path=str(skill.path),
                    reason=f"model '{capability.model_id}' lacks shell execution capability required by skill",
                    suggested_action="Reassign this stage to a shell-capable worker/model.",
                )
            )

    return SkillEvaluationResult(
        allowed=not violations,
        matched_skills=tuple(matched),
        violations=tuple(violations),
    )
