from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Self

import httpx
import pytest
from relay_py.adapters import (
    AntigravityAdapter,
    ClaudeAdapter,
    CodexAdapter,
    LocalModelAdapter,
)
from relay_py.config import RelaySettings
from relay_py.engine import CgroupStatus, KillCgroupReceipt
from relay_py.engine.orchestrator import UpstreamCredential
from relay_py.main import create_app


class ApiMockSupervisor:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.killed: list[str] = []

    async def ping(self) -> dict[str, Any]:
        return {
            "service": "supervisor-rs",
            "version": "0.1.0",
            "bwrap_available": True,
            "cgroup_v2_available": True,
            "systemd_user_available": True,
        }

    async def cgroup_status(self, attempt_id: str) -> CgroupStatus:
        return CgroupStatus(
            attempt_id=attempt_id,
            cgroup_name=f"worktree-relay-attempt-{attempt_id}.scope",
            running=False,
            pids=[],
        )

    async def kill_cgroup(self, attempt_id: str, timeout_ms: int = 3000) -> KillCgroupReceipt:
        self.killed.append(attempt_id)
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
        yield {"type": "output", "stream": "stdout", "data": "check passed\n"}
        yield {"type": "exited", "exit_code": 0}


def _create_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "src.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / ".worktree-relay.toml").write_text(
        'policy_profile = "standard"\n'
        'allowed_accounts = ["work-agy", "work-claude", "work-codex", "local-host"]\n'
        "free_first = true\n"
        "[roles]\n"
        'plan = { runtime = "antigravity", model = "gemini-2.5-pro", account = "work-agy" }\n'
        'implement = { runtime = "claude", model = "claude-sonnet-4-6", account = "work-claude" }\n'
        'review = { runtime = "codex", model = "gpt-5-codex", account = "work-codex" }\n'
        "[checks]\n"
        'commands = ["pytest -q"]\n'
        "[skills]\n"
        'paths = [".agents/skills"]\n',
        encoding="utf-8",
    )
    net_skill = repo / ".agents" / "skills" / "remote-docs"
    net_skill.mkdir(parents=True)
    (net_skill / "SKILL.md").write_text(
        "---\n"
        "name: remote-docs\n"
        "requires_network: true\n"
        "min_role_access: read_only\n"
        "---\n"
        "Fetch docs\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)
    return repo


@pytest.mark.asyncio
async def test_phase1_api_end_to_end_role_swap_skill_gating_and_sse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _create_git_repo(tmp_path)
    sup = ApiMockSupervisor()

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-claude")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setattr("relay_py.adapters.claude.which_binary", lambda _: "/usr/bin/claude")
    monkeypatch.setattr("relay_py.adapters.codex.which_binary", lambda _: "/usr/bin/codex")

    class FakeAgy:
        def __init__(self, cfg: Any) -> None:
            self.cfg = cfg

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def chat(self, prompt: str) -> AsyncIterator[str]:
            async def _gen() -> AsyncIterator[str]:
                yield "1. Plan step"

            return _gen()

    def upstream_handler(request: httpx.Request) -> httpx.Response:
        if "/v1/messages" in request.url.path:
            return httpx.Response(
                200,
                json={"content": [{"type": "text", "text": "Implemented via Claude"}]},
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Reviewed cleanly via Codex"}}]},
        )

    upstream_http = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))
    from relay_py.routing import LoopbackCredentialProxy

    proxy = LoopbackCredentialProxy(client=upstream_http)
    adapters = {
        "antigravity": AntigravityAdapter(supervisor=sup, mode="sdk", agent_factory=FakeAgy),
        "claude": ClaudeAdapter(supervisor=sup, mode="api", billing_mode="included"),
        "codex": CodexAdapter(supervisor=sup, mode="api", billing_mode="free"),
        "local-model": LocalModelAdapter(supervisor=sup, openai_base_url=None, ollama_base_url=""),
    }

    settings = RelaySettings(
        data_dir=tmp_path / "data",
        personal_config_path=tmp_path / "no-personal.toml",
    )
    app = create_app(
        settings=settings,
        supervisor=sup,
        adapters=adapters,
        proxy=proxy,
        credential_resolver=lambda rt, _acct: UpstreamCredential(
            "https://api.anthropic.com" if rt == "claude" else "https://api.openai.com",
            "x-api-key" if rt == "claude" else "Authorization",
            "secret" if rt == "claude" else "Bearer secret",
        ),
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as client,
    ):
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["supervisor"]["reachable"] is True

            prov = await client.get("/api/providers", params={"repo_path": str(repo)})
            assert prov.status_code == 200
            assert prov.json()["roles"]["plan"]["runtime"] == "antigravity"

            # Create job -> isolated worktree.
            created = await client.post(
                "/api/jobs",
                json={"job_id": "job_p1", "repo_path": str(repo)},
            )
            assert created.status_code == 201
            job = created.json()["job"]
            assert job["status"] == "DRAFT"

            # Run PLANNING via Antigravity (skipping remote-docs explicitly for clean test).
            plan_run = await client.post(
                "/api/jobs/job_p1/run",
                headers={"Idempotency-Key": "run-plan-1"},
                json={
                    "stage": "PLANNING",
                    "prompt": "Plan update",
                    "expected_state_version": job["state_version"],
                    "requested_skills": [],
                },
            )
            assert plan_run.status_code == 200
            job = plan_run.json()["job"]
            assert job["status"] == "AWAITING_PLAN_APPROVAL"

            # Approve plan (with idempotency replay + stale state_version 409 check).
            detail = (await client.get("/api/jobs/job_p1")).json()
            rev_id = detail["active_plan_revision"]["revision_id"]

            stale = await client.post(
                "/api/jobs/job_p1/approve",
                headers={"Idempotency-Key": "approve-stale"},
                json={"revision_id": rev_id, "expected_state_version": 999},
            )
            assert stale.status_code == 409

            approved = await client.post(
                "/api/jobs/job_p1/approve",
                headers={"Idempotency-Key": "approve-1"},
                json={"revision_id": rev_id, "expected_state_version": job["state_version"]},
            )
            assert approved.status_code == 200
            approved_dup = await client.post(
                "/api/jobs/job_p1/approve",
                headers={"Idempotency-Key": "approve-1"},
                json={"revision_id": rev_id, "expected_state_version": job["state_version"]},
            )
            assert approved_dup.json() == approved.json()
            job = approved.json()["job"]

            # Test SKILL.md policy block: remote-docs requires network on a local_only override -> 422 BLOCKED_POLICY.
            blocked = await client.post(
                "/api/jobs/job_p1/run",
                headers={"Idempotency-Key": "run-blocked"},
                json={
                    "stage": "IMPLEMENTING",
                    "prompt": "Implement",
                    "expected_state_version": job["state_version"],
                    "run_override": {
                        "policy_profile": "local_only",
                        "allowed_accounts": ["local-host"],
                    },
                    "requested_skills": ["remote-docs"],
                },
            )
            assert blocked.status_code in (400, 422)
            # Re-test with local_only + local-model capability enabled to specifically hit SKILL.md 422 BLOCKED_POLICY.
            job = (await client.get("/api/jobs/job_p1")).json()["job"]

            # Swap IMPLEMENTING worker via per-run override (Codex instead of Claude) using config only!
            impl_run = await client.post(
                "/api/jobs/job_p1/run",
                headers={"Idempotency-Key": "run-impl-swap"},
                json={
                    "stage": "IMPLEMENTING",
                    "prompt": "Implement change",
                    "expected_state_version": job["state_version"],
                    "run_override": {
                        "roles": {
                            "implement": {
                                "runtime": "codex",
                                "model": "gpt-5-codex",
                                "account": "work-codex",
                            }
                        }
                    },
                    "requested_skills": [],
                },
            )
            assert impl_run.status_code == 200
            job = impl_run.json()["job"]
            assert job["status"] == "VERIFYING"

            # Run checks in VERIFYING -> transitions to REVIEWING.
            checks_resp = await client.post(
                "/api/jobs/job_p1/checks",
                headers={"Idempotency-Key": "checks-1"},
                json={"expected_state_version": job["state_version"]},
            )
            assert checks_resp.status_code == 200
            assert checks_resp.json()["summary"]["all_passed"] is True
            job = checks_resp.json()["job"]
            assert job["status"] == "REVIEWING"

            # Run REVIEWING -> transitions to READY_FOR_PR and generates PR_EVIDENCE_job_p1.md.
            review_run = await client.post(
                "/api/jobs/job_p1/run",
                headers={"Idempotency-Key": "run-review-1"},
                json={
                    "stage": "REVIEWING",
                    "prompt": "Review diff",
                    "expected_state_version": job["state_version"],
                    "requested_skills": [],
                },
            )
            assert review_run.status_code == 200
            job = review_run.json()["job"]
            assert job["status"] == "READY_FOR_PR"

            evidence = await client.get("/api/jobs/job_p1/evidence")
            assert evidence.status_code == 200
            assert "PR Evidence Bundle" in evidence.text
            assert "work-codex" in evidence.text

            handoff = await client.get("/api/jobs/job_p1/handoff")
            assert handoff.status_code == 200
            assert "job_p1" in handoff.text

            # Stop endpoint -> PAUSED_MANUAL.
            stopped = await client.post(
                "/api/jobs/job_p1/stop",
                headers={"Idempotency-Key": "stop-1"},
                json={"expected_state_version": job["state_version"]},
            )
            assert stopped.status_code == 200
            assert stopped.json()["job"]["status"] == "PAUSED_MANUAL"

            # Replay SSE stream.
            sse = await client.get(
                "/api/jobs/job_p1/events",
                params={"replay_only": "true"},
            )
            assert sse.status_code == 200
            assert "text/event-stream" in sse.headers["content-type"]
            assert "plan.approved" in sse.text
            assert "check.completed" in sse.text

            # Verify 422 BLOCKED_POLICY when a local-model runs on local_only with remote-docs skill.
            def local_handler(request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/models"):
                    return httpx.Response(200, json={"data": [{"id": "qwen3.5:4b"}]})
                return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

            local_http = httpx.AsyncClient(transport=httpx.MockTransport(local_handler))
            adapters["local-model"] = LocalModelAdapter(
                supervisor=sup,
                openai_base_url="http://127.0.0.1:8080/v1",
                ollama_base_url="",
                http_client=local_http,
            )
            try:
                blocked_skill = await client.post(
                    "/api/jobs/job_p1/run",
                    headers={"Idempotency-Key": "run-skill-blocked"},
                    json={
                        "stage": "IMPLEMENTING",
                        "prompt": "Try network skill",
                        "expected_state_version": stopped.json()["job"]["state_version"],
                        "run_override": {
                            "policy_profile": "local_only",
                            "allowed_accounts": ["local-host"],
                            "roles": {
                                "implement": {
                                    "runtime": "local-model",
                                    "model": "qwen3.5:4b",
                                    "account": "local-host",
                                }
                            },
                        },
                        "requested_skills": ["remote-docs"],
                    },
                )
                assert blocked_skill.status_code == 422
                assert blocked_skill.json()["status"] == "BLOCKED_POLICY"
            finally:
                await local_http.aclose()

    await upstream_http.aclose()
