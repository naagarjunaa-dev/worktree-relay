from __future__ import annotations

import asyncio
import base64
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from relay_py.adapters import ClaudeAdapter, CodexAdapter
from relay_py.config import RelaySettings
from relay_py.engine import CgroupStatus, KillCgroupReceipt
from relay_py.engine.orchestrator import UpstreamCredential
from relay_py.main import create_app
from relay_py.routing import LoopbackCredentialProxy

# Valid 1x1 transparent PNG bytes.
PNG_1X1_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


class Phase3MockSupervisor:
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
        yield {"type": "started", "cgroup_name": f"worktree-relay-attempt-{attempt_id}.scope"}
        yield {"type": "output", "stream": "stdout", "data": "all ui & unit checks ok\n"}
        yield {"type": "exited", "exit_code": 0}


def _commit_all(repo: Path, msg: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)


@pytest.mark.asyncio
async def test_phase3_ownership_opt_in_auto_fallback_screenshots_and_pr_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-claude")
    monkeypatch.setenv("OPENAI_API_KEY", "test-codex")
    monkeypatch.setattr("relay_py.adapters.claude.which_binary", lambda _: "/usr/bin/claude")
    monkeypatch.setattr("relay_py.adapters.codex.which_binary", lambda _: "/usr/bin/codex")

    call_log: list[str] = []

    def upstream_handler(request: httpx.Request) -> httpx.Response:
        call_log.append(request.url.path)
        if "/v1/messages" in request.url.path:
            return httpx.Response(429, text="rate_limit_exceeded")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Implemented UI fix on fallback route"}}]},
        )

    upstream_http = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))
    proxy = LoopbackCredentialProxy(client=upstream_http)
    sup = Phase3MockSupervisor()
    adapters = {
        "claude": ClaudeAdapter(supervisor=sup, mode="api", billing_mode="free"),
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
        credential_resolver=lambda rt, _acct: (
            UpstreamCredential("https://api.anthropic.com", "x-api-key", "test-claude")
            if rt == "claude"
            else UpstreamCredential("https://api.openai.com", "Authorization", "Bearer test-codex")
        ),
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as client,
    ):
        # 1. Create Git repo with CODEOWNERS + checks + fallback chain
        created = await client.post(
            "/api/projects",
            json={
                "name": "team-ui-app",
                "init_git": True,
                "policy_profile": "standard",
                "allowed_accounts": ["team-claude", "free-codex"],
                "check_commands": ["pytest -q"],
            },
        )
        assert created.status_code == 201
        repo_path = Path(created.json()["project"]["path"])

        (repo_path / ".github").mkdir(parents=True)
        (repo_path / ".github" / "CODEOWNERS").write_text(
            "ui/** @design-lead @ui-team\n",
            encoding="utf-8",
        )
        (repo_path / ".worktree-relay.toml").write_text(
            'policy_profile = "standard"\n'
            'allowed_accounts = ["team-claude", "free-codex"]\n'
            "free_first = true\n"
            "metered_allowance_usd = 0.0\n"
            "auto_fallback = false\n"
            "[roles]\n"
            'plan = { runtime = "codex", model = "gpt-5-codex", account = "free-codex" }\n'
            'implement = { runtime = "claude", model = "claude-sonnet-4-6", account = "team-claude" }\n'
            'review = { runtime = "codex", model = "gpt-5-codex", account = "free-codex" }\n'
            "[fallbacks]\n"
            'implement = [{ runtime = "codex", model = "gpt-5-codex", account = "free-codex" }]\n'
            "[checks]\n"
            'commands = ["pytest -q"]\n'
            "[ownership]\n"
            "codeowners_enabled = true\n"
            "require_codeowners_signoff = true\n",
            encoding="utf-8",
        )
        await asyncio.to_thread(_commit_all, repo_path, "configure team ownership and fallbacks")

        # Opt-in to auto_fallback via PATCH /api/projects/{slug}/policy
        pol_get = await client.get("/api/projects/team-ui-app/policy")
        assert pol_get.status_code == 200
        assert pol_get.json()["auto_fallback"] is False
        assert pol_get.json()["require_codeowners_signoff"] is True

        pol_patch = await client.patch(
            "/api/projects/team-ui-app/policy",
            json={
                "auto_fallback": True,
                "ownership_rules": [
                    {
                        "pattern": "infra/**",
                        "owners": ["@ops-lead"],
                        "require_explicit_signoff": True,
                    }
                ],
            },
        )
        assert pol_patch.status_code == 200
        assert pol_patch.json()["auto_fallback"] is True
        # Fallbacks table must still be preserved after policy update.
        assert len(pol_patch.json()["fallbacks"]["implement"]) == 1

        # 2. Start Feature Chat thread & approve plan
        thr = await client.post(
            "/api/projects/team-ui-app/threads",
            json={"title": "Polish checkout button", "workflow_name": "feature"},
        )
        assert thr.status_code in {200, 201}
        thread_id = thr.json()["thread"]["thread_id"]
        job_id = thr.json()["job"]["job_id"]
        state_ver = thr.json()["job"]["state_version"]
        wt_path = Path(thr.json()["job"]["worktree_path"])

        # Capture "before" UI screenshot on initial snapshot
        bad_shot = await client.post(
            f"/api/jobs/{job_id}/screenshots/upload",
            json={
                "phase": "before",
                "label": "Broken button",
                "image_base64": base64.b64encode(b"not-an-image-at-all").decode("ascii"),
            },
        )
        assert bad_shot.status_code == 400

        before_shot = await client.post(
            f"/api/jobs/{job_id}/screenshots/upload",
            json={
                "phase": "before",
                "label": "Checkout before fix",
                "viewport": "390x844",
                "image_base64": base64.b64encode(PNG_1X1_BYTES).decode("ascii"),
            },
        )
        assert before_shot.status_code == 201
        before_id = before_shot.json()["screenshot"]["screenshot_id"]

        # Send initial prompt -> pauses at approval gate
        msg = await client.post(
            f"/api/threads/{thread_id}/messages",
            headers={"Idempotency-Key": "p3-msg-1"},
            json={"prompt": "Fix mobile checkout button layout", "expected_state_version": state_ver},
        )
        assert msg.status_code == 200
        assert msg.json()["job"]["status"] == "AWAITING_PLAN_APPROVAL"

        # Simulate agent editing protected UI file (`ui/Button.tsx` matching CODEOWNERS)
        (wt_path / "ui").mkdir(parents=True, exist_ok=True)
        (wt_path / "ui" / "Button.tsx").write_text("export const Button = () => <button />;\n")

        # 3. Approve plan -> IMPLEMENTING hits 429 on Claude -> auto_fallback switches to Free Codex
        cont = await client.post(
            f"/api/threads/{thread_id}/continue",
            headers={"Idempotency-Key": "p3-cont-1"},
            json={
                "expected_state_version": msg.json()["job"]["state_version"],
                "approve_active_plan": True,
            },
        )
        assert cont.status_code == 200
        detail = (await client.get(f"/api/threads/{thread_id}")).json()
        assert detail["job"]["status"] == "READY_FOR_PR"
        assert any(a["runtime_id"] == "claude" and a["exit_reason"] == "RATE_LIMITED" for a in detail["attempts"])
        assert any(a["runtime_id"] == "codex" and a["billing_mode"] == "free" for a in detail["attempts"])

        # Upload "after" screenshot bound to current SNAPSHOT_SHA
        after_shot = await client.post(
            f"/api/jobs/{job_id}/screenshots/upload",
            json={
                "phase": "after",
                "label": "Checkout after fix",
                "viewport": "390x844",
                "image_base64": base64.b64encode(PNG_1X1_BYTES).decode("ascii"),
            },
        )
        assert after_shot.status_code == 201
        assert after_shot.json()["screenshot"]["fresh"] is True

        # Verify image serving endpoint works
        img_resp = await client.get(f"/api/jobs/{job_id}/screenshots/{before_id}/image")
        assert img_resp.status_code == 200
        assert img_resp.headers["content-type"].startswith("image/png")

        # 4. Ownership gate must block merge until a matched CODEOWNER signs off
        own = (await client.get(f"/api/jobs/{job_id}/ownership")).json()
        assert own["signoff_required"] is True
        assert own["satisfied"] is False
        assert "@design-lead" in own["missing_owners"]

        blocked_merge = await client.post(
            f"/api/threads/{thread_id}/merge",
            headers={"Idempotency-Key": "p3-merge-blocked"},
            json={"target_branch": "main"},
        )
        assert blocked_merge.status_code == 409

        # Record owner sign-off -> satisfies CODEOWNERS gate
        signed = await client.post(
            f"/api/jobs/{job_id}/ownership/signoff",
            headers={"Idempotency-Key": "p3-signoff-1"},
            json={"owner_handle": "@design-lead", "note": "Looks crisp on mobile 390x844"},
        )
        assert signed.status_code == 200
        assert signed.json()["ownership"]["satisfied"] is True

        # 5. Editing ui/Button.tsx after signoff invalidates signoff (must re-check & re-sign)!
        (wt_path / "ui" / "Button.tsx").write_text("export const Button = () => <button>Pay</button>;\n")
        stale_own = (await client.get(f"/api/jobs/{job_id}/ownership")).json()
        assert stale_own["satisfied"] is False

        # Re-run checks + re-sign on new SNAPSHOT_SHA
        latest_ver = (await client.get(f"/api/jobs/{job_id}")).json()["job"]["state_version"]
        chk = await client.post(
            f"/api/jobs/{job_id}/checks",
            headers={"Idempotency-Key": "p3-recheck"},
            json={"expected_state_version": latest_ver},
        )
        assert chk.status_code == 200

        resign = await client.post(
            f"/api/jobs/{job_id}/ownership/signoff",
            headers={"Idempotency-Key": "p3-signoff-2"},
            json={"owner_handle": "@design-lead", "note": "Re-approved updated label"},
        )
        assert resign.status_code == 200
        assert resign.json()["ownership"]["satisfied"] is True

        ready = await client.post(
            f"/api/jobs/{job_id}/transition",
            headers={"Idempotency-Key": "p3-ready-again"},
            json={
                "target_status": "READY_FOR_PR",
                "expected_state_version": chk.json()["job"]["state_version"],
            },
        )
        assert ready.status_code == 200
        assert ready.json()["job"]["status"] == "READY_FOR_PR"

        # 6. PR Evidence bundle includes plan, ownership signoff, before/after screenshots, checks, and fallback audit
        ev_resp = await client.get(f"/api/jobs/{job_id}/evidence")
        assert ev_resp.status_code == 200
        ev_text = ev_resp.text
        assert "Ownership & Sign-Off Verification" in ev_text
        assert "@design-lead" in ev_text
        assert "UI Before / After Screenshots" in ev_text
        assert "Checkout before fix" in ev_text
        assert "Checkout after fix" in ev_text
        assert "RATE_LIMITED" in ev_text
        assert "free-codex" in ev_text

        # 7. Final Merge succeeds now that checks & ownership signoff are fresh!
        merged = await client.post(
            f"/api/threads/{thread_id}/merge",
            headers={"Idempotency-Key": "p3-merge-ok"},
            json={"target_branch": "main", "allow_without_checks": True},
        )
        assert merged.status_code == 200
        assert (repo_path / "ui" / "Button.tsx").is_file()

    await upstream_http.aclose()
