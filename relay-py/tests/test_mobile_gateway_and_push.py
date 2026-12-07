from __future__ import annotations

import json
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


class Phase2MockSupervisor:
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
        yield {"type": "exited", "exit_code": 0}


def _create_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "secret_repo_name"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / ".worktree-relay.toml").write_text(
        'policy_profile = "standard"\n'
        'allowed_accounts = ["work-claude", "work-codex"]\n'
        "auto_fallback = false\n"
        "[roles]\n"
        'implement = { runtime = "claude", model = "claude-sonnet-4-6", account = "work-claude" }\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


@pytest.mark.asyncio
async def test_mobile_pairing_revocation_wireguard_ip_diff_and_generic_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _create_repo(tmp_path)
    sup = Phase2MockSupervisor()
    sent_pushes: list[dict[str, Any]] = []

    def fake_push_transport(
        sub: dict[str, Any],
        data: str,
        _vapid: Any,
        _claims: dict[str, str | int],
    ) -> None:
        sent_pushes.append({"endpoint": sub.get("endpoint"), "payload": json.loads(data)})

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-claude")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setattr("relay_py.adapters.claude.which_binary", lambda _: "/usr/bin/claude")
    monkeypatch.setattr("relay_py.adapters.codex.which_binary", lambda _: "/usr/bin/codex")

    def upstream_handler(request: httpx.Request) -> httpx.Response:
        if "/v1/messages" in request.url.path:
            return httpx.Response(429, text="Sensitive error: secret_repo_name /tmp/key.pem")
        return httpx.Response(200, json={"choices": [{"message": {"content": "done"}}]})

    upstream_http = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))
    from relay_py.routing import LoopbackCredentialProxy

    proxy = LoopbackCredentialProxy(client=upstream_http)
    adapters = {
        "claude": ClaudeAdapter(supervisor=sup, mode="api", billing_mode="included"),
        "codex": CodexAdapter(supervisor=sup, mode="api", billing_mode="free"),
    }
    settings = RelaySettings(
        data_dir=tmp_path / "data",
        personal_config_path=tmp_path / "none.toml",
    )
    app = create_app(
        settings=settings,
        supervisor=sup,
        adapters=adapters,
        proxy=proxy,
        credential_resolver=lambda rt, _acct: UpstreamCredential(
            "https://api.anthropic.com" if rt == "claude" else "https://api.openai.com",
            "x-api-key" if rt == "claude" else "Authorization",
            "sec" if rt == "claude" else "Bearer sec",
        ),
        push_transport=fake_push_transport,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://10.100.0.1",
        ) as client,
    ):
        # 1. Start pairing from local desktop.
        pair_start = await client.post(
            "/api/devices/pair/start",
            json={
                "name": "Pixel 9",
                "wireguard_ip": "10.100.0.2",
                "permissions": ["read", "approve", "control"],
            },
        )
        assert pair_start.status_code == 201
        pair_code = pair_start.json()["pair_code"]

        # Wrong WireGuard IP is rejected with 403.
        wrong_ip = await client.post(
            "/api/devices/pair/complete",
            headers={"X-Forwarded-For": "10.100.0.99"},
            json={"pair_code": pair_code},
        )
        assert wrong_ip.status_code == 403

        # Matching WireGuard IP completes pairing and receives bearer token once.
        pair_done = await client.post(
            "/api/devices/pair/complete",
            headers={"X-Forwarded-For": "10.100.0.2"},
            json={"pair_code": pair_code},
        )
        assert pair_done.status_code == 201
        phone_dev = pair_done.json()["device"]
        phone_token = pair_done.json()["bearer_token"]
        phone_headers = {
            "Authorization": f"Bearer {phone_token}",
            "X-Forwarded-For": "10.100.0.2",
        }

        # Pairing code cannot be reused.
        replay_pair = await client.post(
            "/api/devices/pair/complete",
            headers={"X-Forwarded-For": "10.100.0.2"},
            json={"pair_code": pair_code},
        )
        assert replay_pair.status_code == 401

        # Subscribe phone to Web Push.
        vapid_resp = await client.get("/api/devices/vapid-public-key")
        assert vapid_resp.status_code == 200
        assert len(vapid_resp.json()["public_key"]) > 20

        sub_resp = await client.post(
            "/api/devices/push-subscribe",
            headers=phone_headers,
            json={"subscription": {"endpoint": "https://push.example/sub1", "keys": {}}},
        )
        assert sub_resp.status_code == 200
        assert sub_resp.json()["device"]["has_push_subscription"] is True

        # Create job, submit plan, approve plan from mobile over WireGuard IP.
        created = await client.post(
            "/api/jobs",
            headers=phone_headers,
            json={"job_id": "204", "repo_path": str(repo)},
        )
        assert created.status_code == 201
        job = created.json()["job"]
        wt = Path(job["worktree_path"])
        (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
        (wt / "new_file.py").write_text("y = 3\n", encoding="utf-8")

        diff_resp = await client.get("/api/jobs/204/diff", headers=phone_headers)
        assert diff_resp.status_code == 200
        assert "+x = 2" in diff_resp.json()["diff"]
        assert "new_file.py" in diff_resp.json()["diff"]

        plan_resp = await client.post(
            "/api/jobs/204/plan",
            headers={**phone_headers, "Idempotency-Key": "m-plan-1"},
            json={"content_md": "1. Update app", "expected_state_version": job["state_version"]},
        )
        assert plan_resp.status_code == 200
        job, rev = plan_resp.json()["job"], plan_resp.json()["plan_revision"]

        approved = await client.post(
            "/api/jobs/204/approve",
            headers={**phone_headers, "Idempotency-Key": "m-approve-1"},
            json={"revision_id": rev["revision_id"], "expected_state_version": job["state_version"]},
        )
        assert approved.status_code == 200
        job = approved.json()["job"]

        # Phone without `switch_account` permission cannot override roles.
        no_switch = await client.post(
            "/api/jobs/204/run",
            headers={**phone_headers, "Idempotency-Key": "m-switch-deny"},
            json={
                "stage": "IMPLEMENTING",
                "prompt": "Run",
                "expected_state_version": job["state_version"],
                "run_override": {
                    "roles": {"implement": {"runtime": "codex", "model": "gpt-5-codex", "account": "work-codex"}}
                },
            },
        )
        assert no_switch.status_code == 403

        # Simulate 429 during IMPLEMENTING -> PAUSED_QUOTA + generic push alert without secrets.
        quota_run = await client.post(
            "/api/jobs/204/run",
            headers={**phone_headers, "Idempotency-Key": "m-run-429"},
            json={
                "stage": "IMPLEMENTING",
                "prompt": "Implement",
                "expected_state_version": job["state_version"],
            },
        )
        assert quota_run.status_code == 200
        assert quota_run.json()["job"]["status"] == "PAUSED_QUOTA"
        assert len(sent_pushes) >= 1
        push_body = sent_pushes[-1]["payload"]["body"]
        assert "204" in push_body
        assert "secret_repo_name" not in push_body
        assert "key.pem" not in push_body
        assert str(wt) not in push_body

        # Revoke phone from local desktop -> phone is immediately blocked with 403.
        revoked = await client.post(
            f"/api/devices/{phone_dev['device_id']}/revoke",
            headers={"Idempotency-Key": "revoke-phone-1"},
        )
        assert revoked.status_code == 200
        assert revoked.json()["device"]["revoked_at"] is not None

        blocked_phone = await client.get("/api/jobs/204", headers=phone_headers)
        assert blocked_phone.status_code == 403

        # Compiled PWA static files are served alongside API when web/dist exists.
        pwa_index = await client.get("/")
        if pwa_index.status_code == 200:
            assert "Worktree Relay" in pwa_index.text
            sw_resp = await client.get("/sw.js")
            assert sw_resp.status_code == 200
            manifest_resp = await client.get("/manifest.webmanifest")
            assert manifest_resp.status_code == 200

        # 1-Click Inbound Pairing Request (no manual IP entry on host):
        inbound = await client.post(
            "/api/devices/pair/request",
            headers={"X-Forwarded-For": "192.168.31.77"},
            json={"name": "LAN Phone"},
        )
        assert inbound.status_code == 201
        req_id = inbound.json()["request_id"]
        req_secret = inbound.json()["request_secret"]
        assert inbound.json()["source_ip"] == "192.168.31.77"

        listed_reqs = await client.get("/api/devices/pair/requests")
        assert listed_reqs.status_code == 200
        assert any(r["request_id"] == req_id for r in listed_reqs.json()["requests"])

        approved_inbound = await client.post(
            f"/api/devices/pair/requests/{req_id}/approve",
            json={"bind_ip": False},
        )
        assert approved_inbound.status_code == 200

        polled = await client.get(
            f"/api/devices/pair/request/{req_id}",
            headers={"X-Pair-Secret": req_secret},
        )
        assert polled.status_code == 200
        assert polled.json()["status"] == "approved"
        roaming_token = polled.json()["bearer_token"]

        # Roaming ("any" IP) token works even when phone switches IP (e.g. Wi-Fi -> cellular).
        me_roam = await client.get(
            "/api/devices/me",
            headers={
                "Authorization": f"Bearer {roaming_token}",
                "X-Forwarded-For": "10.100.0.99",
            },
        )
        assert me_roam.status_code == 200

    await upstream_http.aclose()
