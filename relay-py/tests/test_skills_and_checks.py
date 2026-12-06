from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from relay_py.adapters import ModelCapability
from relay_py.db import RelayRepository
from relay_py.engine import (
    CgroupStatus,
    JobStateMachine,
    KillCgroupReceipt,
    StaleCheckError,
    compute_snapshot_sha,
    create_worktree,
    discover_skills,
    evaluate_skills,
    run_job_checks,
)
from relay_py.routing import resolve_policy


class CheckTestSupervisor:
    def __init__(self, *, exit_code: int = 0, output: str = "2 passed\n") -> None:
        self.exit_code = exit_code
        self.output = output
        self.calls: list[dict[str, Any]] = []

    async def cgroup_status(self, attempt_id: str) -> CgroupStatus:
        return CgroupStatus(
            attempt_id=attempt_id,
            cgroup_name=f"worktree-relay-attempt-{attempt_id}.scope",
            running=False,
            pids=[],
        )

    async def kill_cgroup(self, attempt_id: str, timeout_ms: int = 3000) -> KillCgroupReceipt:
        return KillCgroupReceipt(
            attempt_id=attempt_id,
            cgroup_name=f"worktree-relay-attempt-{attempt_id}.scope",
            killed=True,
            surviving_pids=[],
            method="mock",
        )

    async def run_sandboxed_stream(
        self,
        *,
        attempt_id: str,
        worktree_path: Path,
        network_mode: str,
        read_only: bool,
        cmd: list[str],
        env: dict[str, str] | None = None,
        use_pty: bool = False,
        secret_values: list[str] | None = None,
        cli_auth_profile: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        self.calls.append(
            {
                "attempt_id": attempt_id,
                "network_mode": network_mode,
                "read_only": read_only,
                "cmd": cmd,
            }
        )
        yield {"type": "started", "cgroup_name": f"worktree-relay-attempt-{attempt_id}.scope"}
        yield {"type": "output", "stream": "stdout", "data": self.output}
        yield {"type": "exited", "exit_code": self.exit_code}


def _init_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("def ok():\n    return True\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    wt, base = create_worktree(repo, tmp_path / "worktrees" / "j_chk", "relay/j_chk")
    return repo, wt, base


def test_skill_discovery_and_policy_capability_gating(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    repo_skills = wt / ".agents" / "skills"
    (repo_skills / "web-fetch").mkdir(parents=True)
    (repo_skills / "web-fetch" / "SKILL.md").write_text(
        "---\n"
        "name: web-fetch\n"
        "required_tools:\n"
        "  - read_file\n"
        "requires_network: true\n"
        "min_role_access: read_only\n"
        "---\n"
        "# Web Fetch\n",
        encoding="utf-8",
    )
    (repo_skills / "code-edit").mkdir(parents=True)
    (repo_skills / "code-edit" / "SKILL.md").write_text(
        "---\n"
        "name: code-edit\n"
        "required_tools: [edit_file, run_command]\n"
        "requires_network: false\n"
        "min_role_access: write\n"
        "---\n"
        "# Code Edit\n",
        encoding="utf-8",
    )

    discovered = discover_skills([".agents/skills"], worktree_path=wt)
    assert [s.name for s in discovered] == ["code-edit", "web-fetch"]
    assert all(len(s.sha256) == 64 for s in discovered)

    ro_cap = ModelCapability(
        runtime_id="gemini",
        model_id="gemini-2.5-pro",
        display_name="Gemini",
        can_edit_files=False,
        can_run_shell=False,
        can_read_only=True,
        supports_native_resume=False,
        reports_quota=False,
    )
    rw_cap = ModelCapability(
        runtime_id="claude",
        model_id="claude-sonnet-4-6",
        display_name="Claude",
        can_edit_files=True,
        can_run_shell=True,
        can_read_only=True,
        supports_native_resume=True,
        reports_quota=False,
    )

    local_policy = resolve_policy(
        personal_config_path=None,
        run_override={"policy_profile": "local_only", "skills": {"paths": [".agents/skills"]}},
    )
    # Network skill blocked on local_only repository.
    res_net = evaluate_skills(
        stage="IMPLEMENTING",
        policy=local_policy,
        capability=rw_cap,
        worktree_path=wt,
        requested_skills=["web-fetch"],
    )
    assert res_net.allowed is False
    assert "local_only" in res_net.violations[0].reason

    # Write skill blocked during read-only REVIEWING stage.
    std_policy = resolve_policy(
        personal_config_path=None,
        run_override={"policy_profile": "standard", "skills": {"paths": [".agents/skills"]}},
    )
    res_write_in_review = evaluate_skills(
        stage="REVIEWING",
        policy=std_policy,
        capability=rw_cap,
        worktree_path=wt,
        requested_skills=["code-edit"],
    )
    assert res_write_in_review.allowed is False
    assert "read-only stage REVIEWING" in res_write_in_review.violations[0].reason

    # Write skill blocked when selected model lacks edit/shell capabilities.
    res_cap_mismatch = evaluate_skills(
        stage="IMPLEMENTING",
        policy=std_policy,
        capability=ro_cap,
        worktree_path=wt,
        requested_skills=["code-edit"],
    )
    assert res_cap_mismatch.allowed is False
    assert len(res_cap_mismatch.violations) == 2

    # Valid combination passes and produces SHA-256 audit payload.
    res_ok = evaluate_skills(
        stage="IMPLEMENTING",
        policy=std_policy,
        capability=rw_cap,
        worktree_path=wt,
        requested_skills=["code-edit"],
    )
    assert res_ok.allowed is True
    assert res_ok.to_event_payload()["skills"][0]["name"] == "code-edit"


@pytest.mark.asyncio
async def test_check_runner_enforces_local_only_and_post_check_invalidation(
    tmp_path: Path,
) -> None:
    repo, wt_path, base_commit = _init_repo(tmp_path)
    db = RelayRepository(tmp_path / "relay.sqlite")
    await db.initialize()
    sup = CheckTestSupervisor(exit_code=0, output="all tests ok\n")
    sm = JobStateMachine(db, sup)

    try:
        job = await db.create_job(
            job_id="j_chk",
            repo_path=str(repo),
            base_commit=base_commit,
            worktree_path=str(wt_path),
            policy_profile="local_only",
            status="VERIFYING",
        )
        policy = resolve_policy(
            personal_config_path=None,
            run_override={
                "policy_profile": "local_only",
                "checks": {"commands": ["pytest -q"]},
            },
        )
        summary = await run_job_checks(
            repo=db,
            supervisor=sup,
            job_id="j_chk",
            policy=policy,
            logs_dir=tmp_path / "logs",
        )
        assert summary.all_passed is True
        assert summary.snapshot_sha == compute_snapshot_sha(wt_path)
        assert sup.calls[0]["network_mode"] == "local_only"
        assert Path(summary.results[0].redacted_log_path).read_text(encoding="utf-8") == "all tests ok\n"

        # Transition to REVIEWING succeeds while snapshot matches.
        job = await sm.transition_to_review_or_pr(
            job_id="j_chk",
            target_status="REVIEWING",
            expected_state_version=job.state_version,
        )
        assert job.status == "REVIEWING"

        # Any post-check edit invalidates check freshness and blocks READY_FOR_PR.
        (wt_path / "app.py").write_text("def ok():\n    return False\n", encoding="utf-8")
        with pytest.raises(StaleCheckError):
            await sm.transition_to_review_or_pr(
                job_id="j_chk",
                target_status="READY_FOR_PR",
                expected_state_version=job.state_version,
            )
    finally:
        await db.close()
