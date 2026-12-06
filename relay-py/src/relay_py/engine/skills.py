from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from relay_py.engine.projects import detect_project_stack

if TYPE_CHECKING:
    from relay_py.adapters.base import ModelCapability
    from relay_py.routing.policy import ResolvedPolicy

WRITE_TOOLS = frozenset({"edit_file", "create_file", "write_file", "write", "edit"})
SHELL_TOOLS = frozenset({"run_command", "run_shell", "bash", "shell"})
STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "your",
        "you",
        "are",
        "can",
        "use",
        "when",
        "will",
        "have",
        "has",
        "need",
        "make",
        "please",
        "just",
        "about",
        "some",
        "want",
        "how",
        "what",
    }
)
TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]{1,}")


class SkillPolicyError(RuntimeError):
    """Raised when explicitly matched skills violate repository policy or role/model capabilities."""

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
    tags: tuple[str, ...] = ()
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
    skipped_reasons: tuple[str, ...] = ()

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
            ],
            "skipped": list(self.skipped_reasons),
        }


def _extract_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return {}, text
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text
    raw_yaml = "\n".join(lines[1:end_idx])
    try:
        parsed = yaml.safe_load(raw_yaml)
    except yaml.YAMLError:
        return {}, text
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return (parsed if isinstance(parsed, dict) else {}), body


def parse_skill_file(skill_md_path: Path, *, repo_local: bool = False) -> SkillSpec:
    raw_bytes = skill_md_path.read_bytes()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    text = raw_bytes.decode("utf-8", errors="replace")
    meta, _ = _extract_frontmatter(text)

    name = str(meta.get("name") or skill_md_path.parent.name).strip()
    raw_tools = meta.get("required_tools") or ()
    if isinstance(raw_tools, str):
        tools = tuple(t.strip().lower() for t in raw_tools.split(",") if t.strip())
    elif isinstance(raw_tools, list):
        tools = tuple(str(t).strip().lower() for t in raw_tools if str(t).strip())
    else:
        tools = ()

    raw_tags = meta.get("tags") or ()
    if isinstance(raw_tags, str):
        tags = tuple(t.strip().lower() for t in raw_tags.split(",") if t.strip())
    elif isinstance(raw_tags, list):
        tags = tuple(str(t).strip().lower() for t in raw_tags if str(t).strip())
    else:
        tags = ()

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
        tags=tags,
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


def _check_skill_compatibility(
    skill: SkillSpec,
    *,
    stage: str,
    policy: ResolvedPolicy,
    capability: ModelCapability,
) -> list[SkillViolation]:
    is_read_only_stage = stage in {"PLANNING", "REVIEWING"}
    violations: list[SkillViolation] = []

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
    return violations


def _tokenize(text: str) -> set[str]:
    tokens = {tok for tok in TOKEN_RE.findall(text.lower()) if tok not in STOPWORDS}
    expanded: set[str] = set(tokens)
    for tok in tokens:
        if "-" in tok or "_" in tok:
            for part in re.split(r"[-_]", tok):
                if len(part) >= 2 and part not in STOPWORDS:
                    expanded.add(part)
    return expanded


def auto_select_skills(
    *,
    prompt: str,
    stage: str,
    policy: ResolvedPolicy,
    capability: ModelCapability,
    worktree_path: Path,
    discovered: Sequence[SkillSpec] | None = None,
    max_skills: int = 4,
    min_score: float = 3.0,
) -> SkillEvaluationResult:
    """Deterministically picks top relevant, policy-safe skills from stack + prompt signals."""
    pool = (
        list(discovered)
        if discovered is not None
        else discover_skills(policy.skill_paths, worktree_path=worktree_path)
    )
    prompt_lower = prompt.lower()
    prompt_tokens = _tokenize(prompt)
    stack_tags = set(detect_project_stack(worktree_path)) if worktree_path.is_dir() else set()

    scored: list[tuple[float, SkillSpec]] = []
    for skill in pool:
        score = 0.0
        name_lower = skill.name.lower()
        name_tokens = _tokenize(name_lower)
        desc_tokens = _tokenize(skill.description)
        tag_tokens = set(skill.tags)

        if name_lower in prompt_lower:
            score += 12.0
        score += 4.0 * len(prompt_tokens & name_tokens)
        score += 3.0 * len(prompt_tokens & tag_tokens)
        score += 1.5 * len(prompt_tokens & desc_tokens)

        if stack_tags & (name_tokens | tag_tokens):
            score += 2.5 if not prompt_tokens else 3.5
        if skill.repo_local:
            score += 2.0

        if score >= min_score:
            scored.append((score, skill))

    scored.sort(key=lambda item: (-item[0], item[1].name))

    selected: list[SkillSpec] = []
    skipped: list[str] = []
    for _, skill in scored:
        violations = _check_skill_compatibility(
            skill,
            stage=stage,
            policy=policy,
            capability=capability,
        )
        if violations:
            skipped.append(f"{skill.name}: {violations[0].reason}")
            continue
        selected.append(skill)
        if len(selected) >= max_skills:
            break

    return SkillEvaluationResult(
        allowed=True,
        matched_skills=tuple(selected),
        violations=(),
        skipped_reasons=tuple(skipped),
    )


def format_skills_prompt_section(
    skills: Sequence[SkillSpec], *, max_chars_per_skill: int = 2500
) -> str:
    if not skills:
        return ""
    blocks: list[str] = ["## Active Skills"]
    for skill in skills:
        try:
            _, body = _extract_frontmatter(skill.path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        snippet = body[:max_chars_per_skill].strip()
        blocks.append(f"### Skill: {skill.name} (sha256:{skill.sha256[:12]})\n{snippet}")
    return "\n\n".join(blocks) if len(blocks) > 1 else ""


def evaluate_skills(
    *,
    stage: str,
    policy: ResolvedPolicy,
    capability: ModelCapability,
    worktree_path: Path,
    requested_skills: Sequence[str] | None = None,
    prompt: str = "",
) -> SkillEvaluationResult:
    """Validates explicit requested_skills (blocking on violation), or auto-selects when omitted."""
    discovered = discover_skills(policy.skill_paths, worktree_path=worktree_path)
    if requested_skills is None:
        if prompt.strip():
            return auto_select_skills(
                prompt=prompt,
                stage=stage,
                policy=policy,
                capability=capability,
                worktree_path=worktree_path,
                discovered=discovered,
            )
        matched = [s for s in discovered if s.repo_local]
        violations: list[SkillViolation] = []
        for skill in matched:
            violations.extend(
                _check_skill_compatibility(
                    skill, stage=stage, policy=policy, capability=capability
                )
            )
        return SkillEvaluationResult(
            allowed=not violations,
            matched_skills=tuple(matched),
            violations=tuple(violations),
        )

    by_name = {s.name: s for s in discovered}
    matched = []
    violations = []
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
            violations.extend(
                _check_skill_compatibility(
                    spec, stage=stage, policy=policy, capability=capability
                )
            )

    return SkillEvaluationResult(
        allowed=not violations,
        matched_skills=tuple(matched),
        violations=tuple(violations),
    )
