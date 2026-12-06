from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from relay_py.adapters import CodexAdapter
from relay_py.config import RelaySettings
from relay_py.engine import CgroupStatus, KillCgroupReceipt
from relay_py.engine.orchestrator import UpstreamCredential
from relay_py.main import create_app


def _commit_all(repo: Path, msg: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)


class ThreadMockSupervisor:
    def __init__(self, *, fail_first_check: bool = False) -> None:
        self.fail_first_check = fail_first_check
        self.check_calls = 0

    async def ping(self) -> dict[str, Any]:
        return {"service": "supervisor-rs", "version": "0.1.0"}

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
        self.check_calls += 1
        code = 1 if (self.fail_first_check and self.check_calls == 1) else 0
        yield {"type": "started", "cgroup_name": f"worktree-relay-attempt-{attempt_id}.scope"}
        yield {
            "type": "output",
            "stream": "stdout",
            "data": "failed\n" if code else "passed\n",
        }
        yield {"type": "exited", "exit_code": code}


@pytest.mark.asyncio
async def test_projects_scanner_auto_skills_bpmn_workflows_and_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    existing_dir = projects_dir / "existing-rust-app"
    existing_dir.mkdir()
    (existing_dir / "Cargo.toml").write_text('[package]\nname="demo"\n', encoding="utf-8")

    sup = ThreadMockSupervisor(fail_first_check=True)
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setattr("relay_py.adapters.codex.which_binary", lambda _: "/usr/bin/codex")

    seen_prompts: list[str] = []

    def upstream_handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode("utf-8")
        seen_prompts.append(body)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Completed BPMN task step"}}]},
        )

    upstream_http = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))
    from relay_py.routing import LoopbackCredentialProxy

    proxy = LoopbackCredentialProxy(client=upstream_http)
    adapters = {
        "codex": CodexAdapter(supervisor=sup, mode="api", billing_mode="free"),
    }
    settings = RelaySettings(
        data_dir=tmp_path / "data",
        projects_dir=projects_dir,
        personal_config_path=tmp_path / "none.toml",
    )
    app = create_app(
        settings=settings,
        supervisor=sup,
        adapters=adapters,
        proxy=proxy,
        credential_resolver=lambda _rt, _acct: UpstreamCredential(
            "https://api.openai.com", "Authorization", "Bearer test"
        ),
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as client,
    ):
        # 1. Scanner finds existing folder with detected rust stack.
        listed = await client.get("/api/projects")
        assert listed.status_code == 200
        assert listed.json()["projects"][0]["slug"] == "existing-rust-app"
        assert "rust" in listed.json()["projects"][0]["detected_stack"]

        # 2. Create a new project under projects_dir with starter workflows.
        created = await client.post(
            "/api/projects",
            json={
                "name": "payments-api",
                "init_git": True,
                "policy_profile": "standard",
                "allowed_accounts": ["work-codex"],
                "check_commands": ["echo check-ok"],
            },
        )
        assert created.status_code == 201
        proj_path = Path(created.json()["project"]["path"])
        assert (proj_path / ".git").is_dir()
        assert (proj_path / ".worktree-relay" / "workflows.json").is_file()

        # Add project-local skills to test deterministic auto-picking.
        sk_py = proj_path / ".agents" / "skills" / "fastapi-endpoints"
        sk_py.mkdir(parents=True)
        (sk_py / "SKILL.md").write_text(
            "---\n"
            "name: fastapi-endpoints\n"
            "description: Build FastAPI routes and Pydantic validation\n"
            "tags: [python, fastapi]\n"
            "requires_network: false\n"
            "min_role_access: read_only\n"
            "---\n"
            "Use typed FastAPI routes.\n",
            encoding="utf-8",
        )
        sk_net = proj_path / ".agents" / "skills" / "cloud-search"
        sk_net.mkdir(parents=True)
        (sk_net / "SKILL.md").write_text(
            "---\n"
            "name: cloud-search\n"
            "description: Search cloud docs\n"
            "requires_network: true\n"
            "---\n"
            "Search docs.\n",
            encoding="utf-8",
        )
        _commit_all(proj_path, "add skills")

        # 3. Configure Feature & Bugfix BPMN workflows via PUT /workflows.
        wf_doc = created.json()["workflows"]
        for wf_key in ("feature", "bugfix"):
            for node in wf_doc["workflows"][wf_key]["nodes"]:
                if node["type"] == "task":
                    node["config"]["runtime"] = "codex"
                    node["config"]["model"] = "gpt-5-codex"
                    node["config"]["account"] = "work-codex"
        saved_wf = await client.put("/api/projects/payments-api/workflows", json=wf_doc)
        assert saved_wf.status_code == 200

        # 4. Create a Feature chat thread -> sends bug-like message -> pauses at Approval & suggests Bugfix.
        thr_resp = await client.post(
            "/api/projects/payments-api/threads",
            json={"title": "Fix checkout route", "workflow_name": "feature"},
        )
        assert thr_resp.status_code == 201
        thread = thr_resp.json()["thread"]
        job = thr_resp.json()["job"]

        msg_resp = await client.post(
            f"/api/threads/{thread['thread_id']}/messages",
            headers={"Idempotency-Key": "msg-1"},
            json={
                "prompt": "Fix fastapi endpoint bug in checkout",
                "expected_state_version": job["state_version"],
            },
        )
        assert msg_resp.status_code == 200
        payload = msg_resp.json()
        assert payload["suggest_bugfix_workflow"] is True
        assert payload["job"]["status"] == "AWAITING_PLAN_APPROVAL"
        assert payload["thread"]["active_node_id"] == "approve"
        # Auto-picker matched fastapi-endpoints automatically and injected into prompt!
        assert any("fastapi-endpoints" in p for p in seen_prompts)
        assert any(
            any(s["name"] == "fastapi-endpoints" for s in m.get("matched_skills", []))
            for m in payload["messages"]
        )

        # 5. Approve & continue BPMN workflow -> Check fails once, retries implement, passes on 2nd check, ends READY_FOR_PR!
        cont_resp = await client.post(
            f"/api/threads/{thread['thread_id']}/continue",
            headers={"Idempotency-Key": "cont-1"},
            json={
                "expected_state_version": payload["job"]["state_version"],
                "approve_active_plan": True,
            },
        )
        assert cont_resp.status_code == 200
        assert cont_resp.json()["job"]["status"] == "READY_FOR_PR"
        assert sup.check_calls == 2

        # 6. Create a second thread in Direct mode (Workflow OFF), write a file, and 1-click Merge to main.
        direct_thr = await client.post(
            "/api/projects/payments-api/threads",
            json={"title": "Quick typo fix", "workflow_name": None},
        )
        assert direct_thr.status_code == 201
        d_thread = direct_thr.json()["thread"]
        d_job = direct_thr.json()["job"]

        d_msg = await client.post(
            f"/api/threads/{d_thread['thread_id']}/messages",
            headers={"Idempotency-Key": "direct-1"},
            json={
                "prompt": "Quick fix fastapi docstring",
                "expected_state_version": d_job["state_version"],
            },
        )
        assert d_msg.status_code == 200
        wt = Path(d_msg.json()["job"]["worktree_path"])
        (wt / "hotfix.txt").write_text("fixed\n", encoding="utf-8")

        merged = await client.post(
            f"/api/threads/{d_thread['thread_id']}/merge",
            headers={"Idempotency-Key": "merge-1"},
            json={
                "commit_message": "Apply hotfix",
                "allow_without_checks": True,
                "archive_worktree": True,
            },
        )
        assert merged.status_code == 200
        assert merged.json()["job"]["status"] == "COMPLETED"
        assert (proj_path / "hotfix.txt").read_text(encoding="utf-8") == "fixed\n"
        assert not wt.exists()

    await upstream_http.aclose()
