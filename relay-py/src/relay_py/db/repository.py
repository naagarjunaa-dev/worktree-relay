from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


class NotFoundError(LookupError):
    """Raised when a requested record does not exist."""


class ConflictError(RuntimeError):
    """Raised when optimistic locking or single-writer invariants reject a mutation."""


@dataclass(frozen=True)
class JobRecord:
    job_id: str
    repo_path: str
    base_commit: str
    worktree_path: str
    policy_profile: str
    status: str
    active_plan_revision_id: str | None
    locked_by_attempt_id: str | None
    state_version: int
    created_at: str


@dataclass(frozen=True)
class PlanRevisionRecord:
    revision_id: str
    job_id: str
    version_num: int
    content_md: str
    approved_by_device_id: str | None
    approved_at: str | None
    created_at: str


@dataclass(frozen=True)
class AttemptRecord:
    attempt_id: str
    job_id: str
    stage: str
    runtime_id: str
    model_id: str
    account_id: str
    billing_mode: str
    routing_reason: str
    provider_session_id: str | None
    start_snapshot_sha: str
    end_snapshot_sha: str | None
    exit_reason: str | None
    started_at: str
    ended_at: str | None


@dataclass(frozen=True)
class CheckResultRecord:
    check_id: str
    job_id: str
    snapshot_sha: str
    command: str
    exit_code: int
    passed: bool
    redacted_log_path: str
    created_at: str


@dataclass(frozen=True)
class DeviceRecord:
    device_id: str
    name: str
    token_hash: str
    wireguard_ip: str
    permissions: list[str]
    push_subscription: dict[str, Any] | None
    revoked_at: str | None


@dataclass(frozen=True)
class EventRecord:
    event_id: str
    job_id: str
    attempt_id: str | None
    event_type: str
    payload: dict[str, Any]
    created_at: str


@dataclass(frozen=True)
class ChatThreadRecord:
    thread_id: str
    project_path: str
    job_id: str
    title: str
    workflow_name: str | None
    preferred_runtime: str | None
    preferred_model: str | None
    preferred_account: str | None
    active_node_id: str | None
    created_at: str


@dataclass(frozen=True)
class ChatMessageRecord:
    message_id: str
    thread_id: str
    role: str
    content_md: str
    attempt_id: str | None
    matched_skills: list[dict[str, Any]]
    snapshot_sha: str | None
    node_id: str | None
    created_at: str


@dataclass(frozen=True)
class OwnerSignoffRecord:
    signoff_id: str
    job_id: str
    owner_handle: str
    device_id: str
    snapshot_sha: str
    note: str
    created_at: str


@dataclass(frozen=True)
class ScreenshotRecord:
    screenshot_id: str
    job_id: str
    phase: str
    label: str
    snapshot_sha: str
    viewport: str
    source: str
    mime_type: str
    file_path: str
    created_at: str


def _row_to_job(row: aiosqlite.Row) -> JobRecord:
    return JobRecord(
        job_id=row["job_id"],
        repo_path=row["repo_path"],
        base_commit=row["base_commit"],
        worktree_path=row["worktree_path"],
        policy_profile=row["policy_profile"],
        status=row["status"],
        active_plan_revision_id=row["active_plan_revision_id"],
        locked_by_attempt_id=row["locked_by_attempt_id"],
        state_version=row["state_version"],
        created_at=row["created_at"],
    )


def _row_to_plan(row: aiosqlite.Row) -> PlanRevisionRecord:
    return PlanRevisionRecord(
        revision_id=row["revision_id"],
        job_id=row["job_id"],
        version_num=row["version_num"],
        content_md=row["content_md"],
        approved_by_device_id=row["approved_by_device_id"],
        approved_at=row["approved_at"],
        created_at=row["created_at"],
    )


def _row_to_attempt(row: aiosqlite.Row) -> AttemptRecord:
    return AttemptRecord(
        attempt_id=row["attempt_id"],
        job_id=row["job_id"],
        stage=row["stage"],
        runtime_id=row["runtime_id"],
        model_id=row["model_id"],
        account_id=row["account_id"],
        billing_mode=row["billing_mode"],
        routing_reason=row["routing_reason"],
        provider_session_id=row["provider_session_id"],
        start_snapshot_sha=row["start_snapshot_sha"],
        end_snapshot_sha=row["end_snapshot_sha"],
        exit_reason=row["exit_reason"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
    )


def _row_to_check(row: aiosqlite.Row) -> CheckResultRecord:
    return CheckResultRecord(
        check_id=row["check_id"],
        job_id=row["job_id"],
        snapshot_sha=row["snapshot_sha"],
        command=row["command"],
        exit_code=row["exit_code"],
        passed=bool(row["passed"]),
        redacted_log_path=row["redacted_log_path"],
        created_at=row["created_at"],
    )


class RelayRepository:
    """Async SQLite WAL persistence layer for Worktree Relay."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None

    async def initialize(self) -> None:
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.db_path)
        conn.row_factory = aiosqlite.Row
        await conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        await conn.commit()
        self._conn = conn

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("RelayRepository is not initialized")
        return self._conn

    async def register_device(
        self,
        *,
        device_id: str,
        name: str,
        token_hash: str,
        wireguard_ip: str,
        permissions: list[str],
        push_subscription: dict[str, Any] | None = None,
    ) -> DeviceRecord:
        push_json = json.dumps(push_subscription) if push_subscription is not None else None
        perms_json = json.dumps(permissions)
        await self.conn.execute(
            """
            INSERT INTO devices (
                device_id, name, token_hash, wireguard_ip, permissions_json, push_subscription_json, revoked_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT(device_id) DO UPDATE SET
                name = excluded.name,
                token_hash = excluded.token_hash,
                wireguard_ip = excluded.wireguard_ip,
                permissions_json = excluded.permissions_json,
                push_subscription_json = COALESCE(excluded.push_subscription_json, devices.push_subscription_json),
                revoked_at = NULL
            """,
            (device_id, name, token_hash, wireguard_ip, perms_json, push_json),
        )
        await self.conn.commit()
        return await self.get_device(device_id)

    async def revoke_device(self, device_id: str) -> DeviceRecord:
        now = utc_now_iso()
        cur = await self.conn.execute(
            "UPDATE devices SET revoked_at = ? WHERE device_id = ?",
            (now, device_id),
        )
        if cur.rowcount == 0:
            raise NotFoundError(f"device not found: {device_id}")
        await self.conn.commit()
        return await self.get_device(device_id)

    async def get_device(self, device_id: str) -> DeviceRecord:
        async with self.conn.execute(
            "SELECT * FROM devices WHERE device_id = ?",
            (device_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise NotFoundError(f"device not found: {device_id}")
        push_raw = row["push_subscription_json"]
        return DeviceRecord(
            device_id=row["device_id"],
            name=row["name"],
            token_hash=row["token_hash"],
            wireguard_ip=row["wireguard_ip"],
            permissions=json.loads(row["permissions_json"]),
            push_subscription=json.loads(push_raw) if push_raw else None,
            revoked_at=row["revoked_at"],
        )

    async def list_devices(self) -> list[DeviceRecord]:
        async with self.conn.execute("SELECT * FROM devices ORDER BY device_id ASC") as cur:
            rows = await cur.fetchall()
        results: list[DeviceRecord] = []
        for row in rows:
            push_raw = row["push_subscription_json"]
            results.append(
                DeviceRecord(
                    device_id=row["device_id"],
                    name=row["name"],
                    token_hash=row["token_hash"],
                    wireguard_ip=row["wireguard_ip"],
                    permissions=json.loads(row["permissions_json"]),
                    push_subscription=json.loads(push_raw) if push_raw else None,
                    revoked_at=row["revoked_at"],
                )
            )
        return results

    async def update_device_push_subscription(
        self, device_id: str, push_subscription: dict[str, Any] | None
    ) -> DeviceRecord:
        push_json = json.dumps(push_subscription) if push_subscription is not None else None
        cur = await self.conn.execute(
            "UPDATE devices SET push_subscription_json = ? WHERE device_id = ?",
            (push_json, device_id),
        )
        if cur.rowcount == 0:
            raise NotFoundError(f"device not found: {device_id}")
        await self.conn.commit()
        return await self.get_device(device_id)

    async def create_job(
        self,
        *,
        job_id: str,
        repo_path: str,
        base_commit: str,
        worktree_path: str,
        policy_profile: str = "standard",
        status: str = "DRAFT",
    ) -> JobRecord:
        now = utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO jobs (
                job_id, repo_path, base_commit, worktree_path, policy_profile,
                status, active_plan_revision_id, locked_by_attempt_id, state_version, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, 1, ?)
            """,
            (job_id, repo_path, base_commit, worktree_path, policy_profile, status, now),
        )
        await self.conn.commit()
        return await self.get_job(job_id)

    async def get_job(self, job_id: str) -> JobRecord:
        async with self.conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)) as cur:
            row = await cur.fetchone()
        if row is None:
            raise NotFoundError(f"job not found: {job_id}")
        return _row_to_job(row)

    async def list_jobs(self) -> list[JobRecord]:
        async with self.conn.execute("SELECT * FROM jobs ORDER BY created_at DESC") as cur:
            rows = await cur.fetchall()
        return [_row_to_job(row) for row in rows]

    async def update_job_status(
        self,
        *,
        job_id: str,
        new_status: str,
        expected_state_version: int,
        release_lock: bool = False,
    ) -> JobRecord:
        lock_clause = ", locked_by_attempt_id = NULL" if release_lock else ""
        cur = await self.conn.execute(
            f"""
            UPDATE jobs
            SET status = ?, state_version = state_version + 1{lock_clause}
            WHERE job_id = ? AND state_version = ?
            """,
            (new_status, job_id, expected_state_version),
        )
        if cur.rowcount == 0:
            await self._raise_missing_or_version_conflict(job_id, expected_state_version)
        await self.conn.commit()
        return await self.get_job(job_id)

    async def create_plan_revision(
        self,
        *,
        job_id: str,
        content_md: str,
        expected_state_version: int,
        revision_id: str | None = None,
    ) -> tuple[JobRecord, PlanRevisionRecord]:
        """Creates a new plan revision, clears prior approval, and forces AWAITING_PLAN_APPROVAL."""
        rev_id = revision_id or f"rev_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            async with self.conn.execute(
                "SELECT state_version FROM jobs WHERE job_id = ?",
                (job_id,),
            ) as cur:
                job_row = await cur.fetchone()
            if job_row is None:
                raise NotFoundError(f"job not found: {job_id}")
            if job_row["state_version"] != expected_state_version:
                raise ConflictError(
                    f"state_version mismatch for {job_id}: expected {expected_state_version}, got {job_row['state_version']}"
                )

            async with self.conn.execute(
                "SELECT COALESCE(MAX(version_num), 0) AS max_ver FROM plan_revisions WHERE job_id = ?",
                (job_id,),
            ) as cur:
                max_row = await cur.fetchone()
            next_ver = int(max_row["max_ver"]) + 1

            await self.conn.execute(
                """
                INSERT INTO plan_revisions (
                    revision_id, job_id, version_num, content_md, approved_by_device_id, approved_at, created_at
                ) VALUES (?, ?, ?, ?, NULL, NULL, ?)
                """,
                (rev_id, job_id, next_ver, content_md, now),
            )
            await self.conn.execute(
                """
                UPDATE jobs
                SET active_plan_revision_id = ?,
                    status = 'AWAITING_PLAN_APPROVAL',
                    state_version = state_version + 1
                WHERE job_id = ? AND state_version = ?
                """,
                (rev_id, job_id, expected_state_version),
            )
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise
        return await self.get_job(job_id), await self.get_plan_revision(rev_id)

    async def approve_plan_revision(
        self,
        *,
        job_id: str,
        revision_id: str,
        device_id: str,
        expected_state_version: int,
    ) -> tuple[JobRecord, PlanRevisionRecord]:
        now = utc_now_iso()
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            async with self.conn.execute(
                "SELECT * FROM jobs WHERE job_id = ?",
                (job_id,),
            ) as cur:
                job_row = await cur.fetchone()
            if job_row is None:
                raise NotFoundError(f"job not found: {job_id}")
            if job_row["state_version"] != expected_state_version:
                raise ConflictError(
                    f"state_version mismatch for {job_id}: expected {expected_state_version}, got {job_row['state_version']}"
                )
            if job_row["active_plan_revision_id"] != revision_id:
                raise ConflictError(
                    f"revision {revision_id} is not active revision {job_row['active_plan_revision_id']}"
                )

            cur = await self.conn.execute(
                """
                UPDATE plan_revisions
                SET approved_by_device_id = ?, approved_at = ?
                WHERE revision_id = ? AND job_id = ?
                """,
                (device_id, now, revision_id, job_id),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"plan revision not found: {revision_id}")

            await self.conn.execute(
                """
                UPDATE jobs
                SET state_version = state_version + 1
                WHERE job_id = ? AND state_version = ?
                """,
                (job_id, expected_state_version),
            )
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise
        return await self.get_job(job_id), await self.get_plan_revision(revision_id)

    async def get_plan_revision(self, revision_id: str) -> PlanRevisionRecord:
        async with self.conn.execute(
            "SELECT * FROM plan_revisions WHERE revision_id = ?",
            (revision_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise NotFoundError(f"plan revision not found: {revision_id}")
        return _row_to_plan(row)

    async def start_attempt(
        self,
        *,
        attempt_id: str,
        job_id: str,
        stage: str,
        runtime_id: str,
        model_id: str,
        account_id: str,
        billing_mode: str,
        routing_reason: str,
        start_snapshot_sha: str,
        expected_state_version: int,
        provider_session_id: str | None = None,
    ) -> tuple[JobRecord, AttemptRecord]:
        now = utc_now_iso()
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            cur = await self.conn.execute(
                """
                UPDATE jobs
                SET status = ?,
                    locked_by_attempt_id = ?,
                    state_version = state_version + 1
                WHERE job_id = ?
                  AND state_version = ?
                  AND locked_by_attempt_id IS NULL
                """,
                (stage, attempt_id, job_id, expected_state_version),
            )
            if cur.rowcount == 0:
                await self._raise_lock_or_version_conflict(job_id, expected_state_version)

            await self.conn.execute(
                """
                INSERT INTO attempts (
                    attempt_id, job_id, stage, runtime_id, model_id, account_id,
                    billing_mode, routing_reason, provider_session_id,
                    start_snapshot_sha, end_snapshot_sha, exit_reason, started_at, ended_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, NULL)
                """,
                (
                    attempt_id,
                    job_id,
                    stage,
                    runtime_id,
                    model_id,
                    account_id,
                    billing_mode,
                    routing_reason,
                    provider_session_id,
                    start_snapshot_sha,
                    now,
                ),
            )
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise
        return await self.get_job(job_id), await self.get_attempt(attempt_id)

    async def finish_attempt(
        self,
        *,
        attempt_id: str,
        job_id: str,
        end_snapshot_sha: str,
        exit_reason: str,
        new_job_status: str,
        provider_session_id: str | None = None,
    ) -> tuple[JobRecord, AttemptRecord]:
        now = utc_now_iso()
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            cur = await self.conn.execute(
                """
                UPDATE attempts
                SET end_snapshot_sha = ?,
                    exit_reason = ?,
                    ended_at = ?,
                    provider_session_id = COALESCE(?, provider_session_id)
                WHERE attempt_id = ? AND job_id = ?
                """,
                (end_snapshot_sha, exit_reason, now, provider_session_id, attempt_id, job_id),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"attempt not found: {attempt_id}")

            cur = await self.conn.execute(
                """
                UPDATE jobs
                SET status = ?,
                    locked_by_attempt_id = NULL,
                    state_version = state_version + 1
                WHERE job_id = ? AND locked_by_attempt_id = ?
                """,
                (new_job_status, job_id, attempt_id),
            )
            if cur.rowcount == 0:
                raise ConflictError(f"job {job_id} is not locked by attempt {attempt_id}")
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise
        return await self.get_job(job_id), await self.get_attempt(attempt_id)

    async def get_attempt(self, attempt_id: str) -> AttemptRecord:
        async with self.conn.execute(
            "SELECT * FROM attempts WHERE attempt_id = ?",
            (attempt_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise NotFoundError(f"attempt not found: {attempt_id}")
        return _row_to_attempt(row)

    async def list_attempts(self, job_id: str) -> list[AttemptRecord]:
        async with self.conn.execute(
            "SELECT * FROM attempts WHERE job_id = ? ORDER BY started_at ASC",
            (job_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_attempt(row) for row in rows]

    async def record_check_result(
        self,
        *,
        check_id: str,
        job_id: str,
        snapshot_sha: str,
        command: str,
        exit_code: int,
        passed: bool,
        redacted_log_path: str,
    ) -> CheckResultRecord:
        now = utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO check_results (
                check_id, job_id, snapshot_sha, command, exit_code, passed, redacted_log_path, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (check_id, job_id, snapshot_sha, command, exit_code, int(passed), redacted_log_path, now),
        )
        await self.conn.commit()
        return await self.get_check_result(check_id)

    async def get_check_result(self, check_id: str) -> CheckResultRecord:
        async with self.conn.execute(
            "SELECT * FROM check_results WHERE check_id = ?",
            (check_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise NotFoundError(f"check_result not found: {check_id}")
        return _row_to_check(row)

    async def list_check_results(self, job_id: str) -> list[CheckResultRecord]:
        async with self.conn.execute(
            "SELECT * FROM check_results WHERE job_id = ? ORDER BY created_at DESC",
            (job_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_check(row) for row in rows]

    async def get_latest_passed_check(self, job_id: str) -> CheckResultRecord | None:
        async with self.conn.execute(
            """
            SELECT * FROM check_results
            WHERE job_id = ? AND passed = 1
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (job_id,),
        ) as cur:
            row = await cur.fetchone()
        return _row_to_check(row) if row is not None else None

    async def append_event(
        self,
        *,
        job_id: str,
        event_type: str,
        payload: dict[str, Any],
        attempt_id: str | None = None,
        event_id: str | None = None,
    ) -> EventRecord:
        eid = event_id or f"evt_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO events (event_id, job_id, attempt_id, event_type, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (eid, job_id, attempt_id, event_type, json.dumps(payload), now),
        )
        await self.conn.commit()
        return EventRecord(
            event_id=eid,
            job_id=job_id,
            attempt_id=attempt_id,
            event_type=event_type,
            payload=payload,
            created_at=now,
        )

    async def list_events(self, job_id: str) -> list[EventRecord]:
        async with self.conn.execute(
            "SELECT * FROM events WHERE job_id = ? ORDER BY created_at ASC",
            (job_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [
            EventRecord(
                event_id=row["event_id"],
                job_id=row["job_id"],
                attempt_id=row["attempt_id"],
                event_type=row["event_type"],
                payload=json.loads(row["payload_json"]),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def get_idempotent_response(self, *, key: str, device_id: str) -> dict[str, Any] | None:
        async with self.conn.execute(
            "SELECT response_json FROM idempotency_keys WHERE key = ? AND device_id = ?",
            (key, device_id),
        ) as cur:
            row = await cur.fetchone()
        return json.loads(row["response_json"]) if row is not None else None

    async def save_idempotent_response(
        self, *, key: str, device_id: str, response: dict[str, Any]
    ) -> None:
        now = utc_now_iso()
        await self.conn.execute(
            """
            INSERT OR IGNORE INTO idempotency_keys (key, device_id, response_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (key, device_id, json.dumps(response), now),
        )
        await self.conn.commit()

    async def create_chat_thread(
        self,
        *,
        thread_id: str,
        project_path: str,
        job_id: str,
        title: str,
        workflow_name: str | None = "feature",
        preferred_runtime: str | None = None,
        preferred_model: str | None = None,
        preferred_account: str | None = None,
        active_node_id: str | None = None,
    ) -> ChatThreadRecord:
        now = utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO chat_threads (
                thread_id, project_path, job_id, title, workflow_name,
                preferred_runtime, preferred_model, preferred_account, active_node_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                thread_id,
                project_path,
                job_id,
                title,
                workflow_name,
                preferred_runtime,
                preferred_model,
                preferred_account,
                active_node_id,
                now,
            ),
        )
        await self.conn.commit()
        return await self.get_chat_thread(thread_id)

    async def get_chat_thread(self, thread_id: str) -> ChatThreadRecord:
        async with self.conn.execute(
            "SELECT * FROM chat_threads WHERE thread_id = ?",
            (thread_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise NotFoundError(f"chat_thread not found: {thread_id}")
        return ChatThreadRecord(
            thread_id=row["thread_id"],
            project_path=row["project_path"],
            job_id=row["job_id"],
            title=row["title"],
            workflow_name=row["workflow_name"],
            preferred_runtime=row["preferred_runtime"],
            preferred_model=row["preferred_model"],
            preferred_account=row["preferred_account"],
            active_node_id=row["active_node_id"],
            created_at=row["created_at"],
        )

    async def get_chat_thread_by_job(self, job_id: str) -> ChatThreadRecord | None:
        async with self.conn.execute(
            "SELECT thread_id FROM chat_threads WHERE job_id = ?",
            (job_id,),
        ) as cur:
            row = await cur.fetchone()
        return await self.get_chat_thread(row["thread_id"]) if row is not None else None

    async def list_chat_threads(self, project_path: str | None = None) -> list[ChatThreadRecord]:
        if project_path is not None:
            cur = await self.conn.execute(
                "SELECT * FROM chat_threads WHERE project_path = ? ORDER BY created_at DESC",
                (project_path,),
            )
        else:
            cur = await self.conn.execute(
                "SELECT * FROM chat_threads ORDER BY created_at DESC"
            )
        async with cur:
            rows = await cur.fetchall()
        return [
            ChatThreadRecord(
                thread_id=row["thread_id"],
                project_path=row["project_path"],
                job_id=row["job_id"],
                title=row["title"],
                workflow_name=row["workflow_name"],
                preferred_runtime=row["preferred_runtime"],
                preferred_model=row["preferred_model"],
                preferred_account=row["preferred_account"],
                active_node_id=row["active_node_id"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def update_chat_thread(
        self,
        thread_id: str,
        *,
        workflow_name: str | None = None,
        clear_workflow: bool = False,
        preferred_runtime: str | None = None,
        preferred_model: str | None = None,
        preferred_account: str | None = None,
        active_node_id: str | None = None,
        clear_active_node: bool = False,
    ) -> ChatThreadRecord:
        existing = await self.get_chat_thread(thread_id)
        next_wf = None if clear_workflow else (workflow_name if workflow_name is not None else existing.workflow_name)
        next_rt = preferred_runtime if preferred_runtime is not None else existing.preferred_runtime
        next_md = preferred_model if preferred_model is not None else existing.preferred_model
        next_ac = preferred_account if preferred_account is not None else existing.preferred_account
        next_node = (
            None
            if clear_active_node
            else (active_node_id if active_node_id is not None else existing.active_node_id)
        )
        await self.conn.execute(
            """
            UPDATE chat_threads
            SET workflow_name = ?,
                preferred_runtime = ?,
                preferred_model = ?,
                preferred_account = ?,
                active_node_id = ?
            WHERE thread_id = ?
            """,
            (next_wf, next_rt, next_md, next_ac, next_node, thread_id),
        )
        await self.conn.commit()
        return await self.get_chat_thread(thread_id)

    async def append_chat_message(
        self,
        *,
        thread_id: str,
        role: str,
        content_md: str,
        attempt_id: str | None = None,
        matched_skills: list[dict[str, Any]] | None = None,
        snapshot_sha: str | None = None,
        node_id: str | None = None,
        message_id: str | None = None,
    ) -> ChatMessageRecord:
        mid = message_id or f"msg_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        skills_list = matched_skills or []
        await self.conn.execute(
            """
            INSERT INTO chat_messages (
                message_id, thread_id, role, content_md, attempt_id,
                matched_skills_json, snapshot_sha, node_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mid,
                thread_id,
                role,
                content_md,
                attempt_id,
                json.dumps(skills_list),
                snapshot_sha,
                node_id,
                now,
            ),
        )
        await self.conn.commit()
        return ChatMessageRecord(
            message_id=mid,
            thread_id=thread_id,
            role=role,
            content_md=content_md,
            attempt_id=attempt_id,
            matched_skills=skills_list,
            snapshot_sha=snapshot_sha,
            node_id=node_id,
            created_at=now,
        )

    async def list_chat_messages(self, thread_id: str) -> list[ChatMessageRecord]:
        async with self.conn.execute(
            "SELECT * FROM chat_messages WHERE thread_id = ? ORDER BY created_at ASC",
            (thread_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [
            ChatMessageRecord(
                message_id=row["message_id"],
                thread_id=row["thread_id"],
                role=row["role"],
                content_md=row["content_md"],
                attempt_id=row["attempt_id"],
                matched_skills=json.loads(row["matched_skills_json"]),
                snapshot_sha=row["snapshot_sha"],
                node_id=row["node_id"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def record_owner_signoff(
        self,
        *,
        job_id: str,
        owner_handle: str,
        device_id: str,
        snapshot_sha: str,
        note: str = "",
        signoff_id: str | None = None,
    ) -> OwnerSignoffRecord:
        sid = signoff_id or f"sign_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO owner_signoffs (
                signoff_id, job_id, owner_handle, device_id, snapshot_sha, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (sid, job_id, owner_handle, device_id, snapshot_sha, note, now),
        )
        await self.conn.commit()
        return OwnerSignoffRecord(
            signoff_id=sid,
            job_id=job_id,
            owner_handle=owner_handle,
            device_id=device_id,
            snapshot_sha=snapshot_sha,
            note=note,
            created_at=now,
        )

    async def list_owner_signoffs(self, job_id: str) -> list[OwnerSignoffRecord]:
        async with self.conn.execute(
            "SELECT * FROM owner_signoffs WHERE job_id = ? ORDER BY created_at DESC",
            (job_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [
            OwnerSignoffRecord(
                signoff_id=row["signoff_id"],
                job_id=row["job_id"],
                owner_handle=row["owner_handle"],
                device_id=row["device_id"],
                snapshot_sha=row["snapshot_sha"],
                note=row["note"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def record_screenshot(
        self,
        *,
        job_id: str,
        phase: str,
        label: str,
        snapshot_sha: str,
        viewport: str,
        source: str,
        mime_type: str,
        file_path: str,
        screenshot_id: str | None = None,
    ) -> ScreenshotRecord:
        scid = screenshot_id or f"shot_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO screenshots (
                screenshot_id, job_id, phase, label, snapshot_sha,
                viewport, source, mime_type, file_path, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (scid, job_id, phase, label, snapshot_sha, viewport, source, mime_type, file_path, now),
        )
        await self.conn.commit()
        return ScreenshotRecord(
            screenshot_id=scid,
            job_id=job_id,
            phase=phase,
            label=label,
            snapshot_sha=snapshot_sha,
            viewport=viewport,
            source=source,
            mime_type=mime_type,
            file_path=file_path,
            created_at=now,
        )

    async def list_screenshots(self, job_id: str) -> list[ScreenshotRecord]:
        async with self.conn.execute(
            "SELECT * FROM screenshots WHERE job_id = ? ORDER BY created_at ASC",
            (job_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [
            ScreenshotRecord(
                screenshot_id=row["screenshot_id"],
                job_id=row["job_id"],
                phase=row["phase"],
                label=row["label"],
                snapshot_sha=row["snapshot_sha"],
                viewport=row["viewport"],
                source=row["source"],
                mime_type=row["mime_type"],
                file_path=row["file_path"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def get_screenshot(self, screenshot_id: str) -> ScreenshotRecord:
        async with self.conn.execute(
            "SELECT * FROM screenshots WHERE screenshot_id = ?",
            (screenshot_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise NotFoundError(f"screenshot not found: {screenshot_id}")
        return ScreenshotRecord(
            screenshot_id=row["screenshot_id"],
            job_id=row["job_id"],
            phase=row["phase"],
            label=row["label"],
            snapshot_sha=row["snapshot_sha"],
            viewport=row["viewport"],
            source=row["source"],
            mime_type=row["mime_type"],
            file_path=row["file_path"],
            created_at=row["created_at"],
        )

    async def _raise_missing_or_version_conflict(
        self, job_id: str, expected_state_version: int
    ) -> None:
        job = await self.get_job(job_id)
        raise ConflictError(
            f"state_version mismatch for {job_id}: expected {expected_state_version}, got {job.state_version}"
        )

    async def _raise_lock_or_version_conflict(
        self, job_id: str, expected_state_version: int
    ) -> None:
        job = await self.get_job(job_id)
        if job.locked_by_attempt_id is not None:
            raise ConflictError(
                f"job {job_id} is locked by active attempt {job.locked_by_attempt_id}"
            )
        raise ConflictError(
            f"state_version mismatch for {job_id}: expected {expected_state_version}, got {job.state_version}"
        )
