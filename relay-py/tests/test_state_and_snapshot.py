from __future__ import annotations

import asyncio
import hashlib
import subprocess
from pathlib import Path

import pytest
from relay_py.db import ConflictError, RelayRepository
from relay_py.engine import (
    CgroupStatus,
    InvariantViolationError,
    JobStateMachine,
    KillCgroupReceipt,
    PlanApprovalRequiredError,
    StaleCheckError,
    UnixSupervisorClient,
    WorktreeLockedError,
    compute_snapshot_sha,
    create_worktree,
    generate_handoff_md,
    generate_pr_evidence_md,
)


class FakeSupervisor:
    def __init__(self) -> None:
        self.live_by_attempt: dict[str, list[int]] = {}
        self.killed: list[str] = []

    async def cgroup_status(self, attempt_id: str) -> CgroupStatus:
        pids = self.live_by_attempt.get(attempt_id, [])
        return CgroupStatus(
            attempt_id=attempt_id,
            cgroup_name=f"worktree-relay-attempt-{attempt_id}.scope",
            running=bool(pids),
            pids=pids,
        )

    async def kill_cgroup(self, attempt_id: str, timeout_ms: int = 3000) -> KillCgroupReceipt:
        self.killed.append(attempt_id)
        self.live_by_attempt[attempt_id] = []
        return KillCgroupReceipt(
            attempt_id=attempt_id,
            cgroup_name=f"worktree-relay-attempt-{attempt_id}.scope",
            killed=True,
            surviving_pids=[],
            method="fake",
        )


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_sample_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")

    wt_path, base_commit = create_worktree(
        repo,
        tmp_path / "worktrees" / "job-1",
        "relay/job-1",
    )
    return repo, wt_path, base_commit


@pytest.mark.asyncio
async def test_sqlite_wal_and_snapshot_isolation(tmp_path: Path) -> None:
    repo_db = RelayRepository(tmp_path / "relay.sqlite")
    await repo_db.initialize()
    try:
        async with repo_db.conn.execute("PRAGMA journal_mode;") as cur:
            row = await cur.fetchone()
        assert row is not None and row[0].lower() == "wal"

        async with repo_db.conn.execute("PRAGMA foreign_keys;") as cur:
            fk = await cur.fetchone()
        assert fk is not None and fk[0] == 1
    finally:
        await repo_db.close()

    _, wt_path, _ = _init_sample_repo(tmp_path)
    git_dir_raw = _git(wt_path, "rev-parse", "--git-dir")
    git_index = (wt_path / git_dir_raw / "index").resolve()
    index_before = git_index.read_bytes()

    sha1 = compute_snapshot_sha(wt_path)
    assert len(sha1) == 40
    # `.git/index` must not be mutated by compute_snapshot_sha.
    assert git_index.read_bytes() == index_before

    # Ignored files do not affect SNAPSHOT_SHA; untracked non-ignored files do.
    (wt_path / "build.ignored").write_text("temp\n", encoding="utf-8")
    assert compute_snapshot_sha(wt_path) == sha1

    (wt_path / "notes.txt").write_text("hello\n", encoding="utf-8")
    sha2 = compute_snapshot_sha(wt_path)
    assert sha2 != sha1
    assert git_index.read_bytes() == index_before


@pytest.mark.asyncio
async def test_plan_approval_lock_snapshot_and_idempotency_invariants(tmp_path: Path) -> None:
    _, wt_path, base_commit = _init_sample_repo(tmp_path)
    db = RelayRepository(tmp_path / "relay.sqlite")
    await db.initialize()
    supervisor = FakeSupervisor()
    sm = JobStateMachine(db, supervisor)

    try:
        await db.register_device(
            device_id="dev_phone",
            name="Pixel",
            token_hash=hashlib.sha256(b"tok").hexdigest(),
            wireguard_ip="10.100.0.2",
            permissions=["read", "approve", "control"],
        )
        job = await db.create_job(
            job_id="job_1",
            repo_path=str(tmp_path / "repo"),
            base_commit=base_commit,
            worktree_path=str(wt_path),
            policy_profile="standard",
        )

        # Cannot jump directly from DRAFT to IMPLEMENTING.
        with pytest.raises(InvariantViolationError):
            await sm.start_stage_attempt(
                job_id="job_1",
                stage="IMPLEMENTING",
                runtime_id="claude",
                model_id="claude-sonnet-4-6",
                account_id="work-claude",
                billing_mode="included",
                routing_reason="explicit",
                expected_state_version=job.state_version,
            )

        # Submit plan v1 -> forces AWAITING_PLAN_APPROVAL.
        job, rev1 = await sm.submit_plan_revision(
            job_id="job_1",
            content_md="1. Update app.py",
            expected_state_version=job.state_version,
        )
        assert job.status == "AWAITING_PLAN_APPROVAL"
        assert rev1.version_num == 1
        assert rev1.approved_at is None

        # Cannot enter IMPLEMENTING without approval on the active plan revision.
        with pytest.raises(PlanApprovalRequiredError):
            await sm.start_stage_attempt(
                job_id="job_1",
                stage="IMPLEMENTING",
                runtime_id="claude",
                model_id="claude-sonnet-4-6",
                account_id="work-claude",
                billing_mode="included",
                routing_reason="explicit",
                expected_state_version=job.state_version,
            )

        # Approve v1 idempotently.
        res1 = await sm.approve_plan(
            job_id="job_1",
            revision_id=rev1.revision_id,
            device_id="dev_phone",
            expected_state_version=job.state_version,
            idempotency_key="idem-approve-1",
        )
        res_dup = await sm.approve_plan(
            job_id="job_1",
            revision_id=rev1.revision_id,
            device_id="dev_phone",
            expected_state_version=job.state_version,
            idempotency_key="idem-approve-1",
        )
        assert res1 == res_dup
        job = await db.get_job("job_1")

        # Editing the plan creates v2, clears approval, and blocks IMPLEMENTING again.
        job, rev2 = await sm.submit_plan_revision(
            job_id="job_1",
            content_md="1. Update app.py\n2. Add test",
            expected_state_version=job.state_version,
        )
        assert rev2.version_num == 2
        assert rev2.approved_at is None
        with pytest.raises(PlanApprovalRequiredError):
            await sm.start_stage_attempt(
                job_id="job_1",
                stage="IMPLEMENTING",
                runtime_id="claude",
                model_id="claude-sonnet-4-6",
                account_id="work-claude",
                billing_mode="included",
                routing_reason="explicit",
                expected_state_version=job.state_version,
            )

        # Stale expected_state_version is rejected.
        with pytest.raises(ConflictError):
            await sm.approve_plan(
                job_id="job_1",
                revision_id=rev2.revision_id,
                device_id="dev_phone",
                expected_state_version=job.state_version - 1,
                idempotency_key="idem-approve-stale",
            )

        await sm.approve_plan(
            job_id="job_1",
            revision_id=rev2.revision_id,
            device_id="dev_phone",
            expected_state_version=job.state_version,
            idempotency_key="idem-approve-2",
        )
        job = await db.get_job("job_1")

        # Start IMPLEMENTING and verify single-writer lock rejects a second writer.
        job, att1 = await sm.start_stage_attempt(
            job_id="job_1",
            stage="IMPLEMENTING",
            runtime_id="antigravity",
            model_id="gemini-2.5-pro",
            account_id="work-agy",
            billing_mode="included",
            routing_reason="free_first",
            expected_state_version=job.state_version,
            attempt_id="att_1",
        )
        assert job.locked_by_attempt_id == "att_1"

        with pytest.raises(WorktreeLockedError):
            await sm.start_stage_attempt(
                job_id="job_1",
                stage="IMPLEMENTING",
                runtime_id="codex",
                model_id="gpt-5-codex",
                account_id="work-codex",
                billing_mode="included",
                routing_reason="fallback",
                expected_state_version=job.state_version,
            )

        # Simulate mid-edit quota pause and finish att_1.
        (wt_path / "app.py").write_text("print('v2')\n", encoding="utf-8")
        supervisor.live_by_attempt["att_1"] = [4242]
        job, att1 = await sm.finish_stage_attempt(
            job_id="job_1",
            attempt_id="att_1",
            exit_reason="RATE_LIMITED",
            new_job_status="PAUSED_QUOTA",
        )
        assert "att_1" in supervisor.killed
        assert job.locked_by_attempt_id is None
        assert att1.end_snapshot_sha == compute_snapshot_sha(wt_path)

        # If supervisor still reports live PIDs from att_1, refuse next attempt even if DB lock is NULL.
        supervisor.live_by_attempt["att_1"] = [9999]
        with pytest.raises(WorktreeLockedError):
            await sm.start_stage_attempt(
                job_id="job_1",
                stage="VERIFYING",
                runtime_id="codex",
                model_id="gpt-5-codex",
                account_id="work-codex",
                billing_mode="included",
                routing_reason="fallback",
                expected_state_version=job.state_version,
            )
        supervisor.live_by_attempt["att_1"] = []

        # Run VERIFYING, record passing check bound to current SNAPSHOT_SHA, then transition to REVIEWING.
        job, _att2 = await sm.start_stage_attempt(
            job_id="job_1",
            stage="VERIFYING",
            runtime_id="codex",
            model_id="gpt-5-codex",
            account_id="work-codex",
            billing_mode="included",
            routing_reason="explicit",
            expected_state_version=job.state_version,
            attempt_id="att_2",
        )
        checked_sha = compute_snapshot_sha(wt_path)
        await db.record_check_result(
            check_id="chk_1",
            job_id="job_1",
            snapshot_sha=checked_sha,
            command="pytest -q",
            exit_code=0,
            passed=True,
            redacted_log_path=str(tmp_path / "chk_1.log"),
        )
        job, _ = await sm.finish_stage_attempt(
            job_id="job_1",
            attempt_id="att_2",
            exit_reason="COMPLETED",
            new_job_status="REVIEWING",
        )
        assert job.status == "REVIEWING"

        # Any post-check edit invalidates the snapshot check and blocks READY_FOR_PR.
        (wt_path / "app.py").write_text("print('v3-untested')\n", encoding="utf-8")
        with pytest.raises(StaleCheckError):
            await sm.transition_to_review_or_pr(
                job_id="job_1",
                target_status="READY_FOR_PR",
                expected_state_version=job.state_version,
            )

        # Re-record check on new snapshot and transition cleanly to READY_FOR_PR.
        new_sha = compute_snapshot_sha(wt_path)
        await db.record_check_result(
            check_id="chk_2",
            job_id="job_1",
            snapshot_sha=new_sha,
            command="pytest -q",
            exit_code=0,
            passed=True,
            redacted_log_path=str(tmp_path / "chk_2.log"),
        )
        job = await sm.transition_to_review_or_pr(
            job_id="job_1",
            target_status="READY_FOR_PR",
            expected_state_version=job.state_version,
        )
        assert job.status == "READY_FOR_PR"

        # Record active SKILL.md hashes and generate HANDOFF.md + PR_EVIDENCE_<job_id>.md.
        await db.append_event(
            job_id="job_1",
            event_type="skills.resolved",
            payload={"skills": [{"name": "python", "sha256": "deadbeef"}]},
        )
        handoff_path = tmp_path / "artifacts" / "HANDOFF.md"
        handoff_md = await generate_handoff_md(
            db,
            "job_1",
            next_action="Open PR from verified snapshot.",
            output_path=handoff_path,
        )
        assert new_sha in handoff_md
        assert "att_1" in handoff_md
        assert "python" in handoff_md
        assert compute_snapshot_sha(wt_path) == new_sha

        evidence_md = await generate_pr_evidence_md(
            db,
            "job_1",
            output_dir=tmp_path / "artifacts",
        )
        assert (tmp_path / "artifacts" / "PR_EVIDENCE_job_1.md").is_file()
        assert new_sha in evidence_md
        assert "chk_2" in evidence_md
        assert "chk_1" not in evidence_md

        # Revoked device cannot approve plans.
        await db.revoke_device("dev_phone")
        job, rev3 = await sm.submit_plan_revision(
            job_id="job_1",
            content_md="1. Revise",
            expected_state_version=job.state_version,
        )
        with pytest.raises(InvariantViolationError):
            await sm.approve_plan(
                job_id="job_1",
                revision_id=rev3.revision_id,
                device_id="dev_phone",
                expected_state_version=job.state_version,
                idempotency_key="idem-revoked",
            )
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_unix_supervisor_client_ipc_with_rust_binary(tmp_path: Path) -> None:
    supervisor_bin = (
        Path(__file__).resolve().parents[2]
        / "supervisor-rs"
        / "target"
        / "debug"
        / "supervisor-rs"
    )
    if not supervisor_bin.is_file():
        pytest.skip(f"supervisor-rs debug binary not built at {supervisor_bin}")

    sock_path = tmp_path / "supervisor.sock"
    proc = await asyncio.create_subprocess_exec(
        str(supervisor_bin),
        "--socket",
        str(sock_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        for _ in range(50):
            if sock_path.exists():
                break
            await asyncio.sleep(0.05)
        assert sock_path.exists(), "supervisor-rs did not bind socket in time"

        client = UnixSupervisorClient(sock_path)
        pong = await client.ping()
        assert pong["service"] == "supervisor-rs"

        status = await client.cgroup_status("nonexistent_att")
        assert status.running is False
        assert status.pids == []
    finally:
        proc.terminate()
        await asyncio.wait_for(proc.wait(), timeout=5.0)
