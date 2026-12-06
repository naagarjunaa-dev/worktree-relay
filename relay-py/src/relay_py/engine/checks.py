from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from relay_py.db.repository import CheckResultRecord, RelayRepository
from relay_py.engine.supervisor_client import SupervisorPort
from relay_py.engine.worktree import compute_snapshot_sha
from relay_py.routing.policy import ResolvedPolicy


@dataclass(frozen=True)
class CheckRunSummary:
    job_id: str
    snapshot_sha: str
    all_passed: bool
    results: tuple[CheckResultRecord, ...]


async def run_job_checks(
    *,
    repo: RelayRepository,
    supervisor: SupervisorPort,
    job_id: str,
    policy: ResolvedPolicy,
    logs_dir: Path,
    commands: Sequence[str] | None = None,
    on_output: Callable[[str, str], Awaitable[None]] | None = None,
) -> CheckRunSummary:
    """Executes configured check commands inside the supervisor sandbox and binds results to SNAPSHOT_SHA."""
    job = await repo.get_job(job_id)
    wt_path = Path(job.worktree_path)
    cmd_list = list(commands if commands is not None else policy.check_commands)
    if not cmd_list:
        raise ValueError("no check commands configured in [checks].commands or request")

    job_log_dir = logs_dir / job_id
    job_log_dir.mkdir(parents=True, exist_ok=True)

    raw_runs: list[tuple[str, str, int, bool, Path]] = []
    all_passed = True

    for command in cmd_list:
        check_id = f"chk_{uuid.uuid4().hex[:12]}"
        sup_attempt_id = f"chk_{check_id[4:]}"
        log_path = job_log_dir / f"{check_id}.log"
        output_chunks: list[str] = []
        exit_code = 1

        await repo.append_event(
            job_id=job_id,
            event_type="check.started",
            payload={"check_id": check_id, "command": command},
        )

        async for ev in supervisor.run_sandboxed_stream(
            attempt_id=sup_attempt_id,
            worktree_path=wt_path,
            network_mode=policy.policy_profile,
            read_only=False,
            cmd=["sh", "-c", command],
            env={
                "PYTHONDONTWRITEBYTECODE": "1",
                "TMPDIR": "/tmp",
            },
            use_pty=False,
        ):
            ev_type = ev.get("type")
            if ev_type == "output":
                chunk = str(ev.get("data", ""))
                output_chunks.append(chunk)
                if on_output is not None:
                    await on_output(check_id, chunk)
            elif ev_type == "exited":
                raw_code = ev.get("exit_code")
                exit_code = int(raw_code) if raw_code is not None else 1

        log_path.write_text("".join(output_chunks), encoding="utf-8")
        passed = exit_code == 0
        if not passed:
            all_passed = False
        raw_runs.append((check_id, command, exit_code, passed, log_path))

    # Bind check results to the exact post-check worktree snapshot SHA.
    snapshot_sha = await asyncio.to_thread(compute_snapshot_sha, wt_path)
    records: list[CheckResultRecord] = []
    for check_id, command, exit_code, passed, log_path in raw_runs:
        rec = await repo.record_check_result(
            check_id=check_id,
            job_id=job_id,
            snapshot_sha=snapshot_sha,
            command=command,
            exit_code=exit_code,
            passed=passed,
            redacted_log_path=str(log_path),
        )
        records.append(rec)
        await repo.append_event(
            job_id=job_id,
            event_type="check.completed",
            payload={
                "check_id": check_id,
                "command": command,
                "exit_code": exit_code,
                "passed": passed,
                "snapshot_sha": snapshot_sha,
                "redacted_log_path": str(log_path),
            },
        )

    return CheckRunSummary(
        job_id=job_id,
        snapshot_sha=snapshot_sha,
        all_passed=all_passed,
        results=tuple(records),
    )
