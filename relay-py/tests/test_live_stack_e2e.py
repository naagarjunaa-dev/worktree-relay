from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from py_vapid import Vapid02
from relay_py.adapters import CodexAdapter
from relay_py.config import RelaySettings
from relay_py.engine import UnixSupervisorClient
from relay_py.engine.orchestrator import UpstreamCredential
from relay_py.main import create_app
from relay_py.routing import LoopbackCredentialProxy


def _host_bwrap_supported() -> bool:
    proc = subprocess.run(
        [
            "bwrap",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--unshare-net",
            "--unshare-pid",
            "--die-with-parent",
            "/bin/true",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


def _commit_all(repo: Path, msg: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)


class RecordingPushTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def __call__(
        self,
        subscription: dict[str, Any],
        data: str,
        vapid: Vapid02,
        claims: dict[str, str | int],
    ) -> None:
        self.sent.append(
            {
                "endpoint": subscription.get("endpoint"),
                "payload": json.loads(data),
                "sub": claims.get("sub"),
                "has_vapid": bool(vapid),
            }
        )


@pytest.mark.asyncio
async def test_live_rust_supervisor_bwrap_and_full_workspace_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor_bin = (
        Path(__file__).resolve().parents[2]
        / "supervisor-rs"
        / "target"
        / "debug"
        / "supervisor-rs"
    )
    if not supervisor_bin.is_file():
        pytest.skip(f"supervisor-rs debug binary not built at {supervisor_bin}")
    if not _host_bwrap_supported():
        pytest.skip("bwrap user namespaces disabled in nested container sandbox; run on host")

    sock_path = tmp_path / "supervisor.sock"
    sup_proc = await asyncio.create_subprocess_exec(
        str(supervisor_bin),
        "--socket",
        str(sock_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        for _ in range(60):
            if sock_path.exists():
                break
            await asyncio.sleep(0.05)
        assert sock_path.exists(), "supervisor-rs did not bind Unix socket"

        client = UnixSupervisorClient(sock_path)
        pong = await client.ping()
        assert pong["service"] == "supervisor-rs"
        assert pong["bwrap_available"] is True

        projects_dir = tmp_path / "projects"
        projects_dir.mkdir()
        data_dir = tmp_path / "relay-data"

        monkeypatch.setenv("OPENAI_API_KEY", "sk-live-secret-never-leak-9876")
        monkeypatch.setattr("relay_py.adapters.codex.which_binary", lambda _: "/usr/bin/codex")

        def upstream_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Completed step cleanly"}}]},
            )

        upstream_http = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))
        proxy = LoopbackCredentialProxy(client=upstream_http)
        codex = CodexAdapter(supervisor=client, mode="api", billing_mode="free")
        push_transport = RecordingPushTransport()
        settings = RelaySettings(
            data_dir=data_dir,
            projects_dir=projects_dir,
            supervisor_socket=sock_path,
            personal_config_path=tmp_path / "none.toml",
        )
        app = create_app(
            settings=settings,
            supervisor=client,
            adapters={"codex": codex},
            proxy=proxy,
            credential_resolver=lambda _rt, _acc: UpstreamCredential(
                "https://api.openai.com",
                "Authorization",
                "Bearer sk-live-secret-never-leak-9876",
            ),
            push_transport=push_transport,
        )

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http:
                # 1. Verify PWA index.html & sw.js cache headers if web/dist exists
                web_dist = Path(__file__).resolve().parents[2] / "web" / "dist"
                if (web_dist / "index.html").is_file():
                    root_resp = await http.get("/")
                    assert root_resp.status_code == 200
                    assert "no-cache" in root_resp.headers.get("cache-control", "")
                    assert "Worktree Relay" in root_resp.text

                    sw_resp = await http.get("/sw.js")
                    assert sw_resp.status_code == 200
                    assert "no-cache" in sw_resp.headers.get("cache-control", "")
                    assert "skipWaiting" in sw_resp.text

                # 2. Create Git project with sandboxed verification check (stripping host API keys)
                check_cmd = (
                    "python3 -c \"import os; assert 'OPENAI_API_KEY' not in os.environ; "
                    "print('CHECK_OK')\""
                )
                create_proj = await http.post(
                    "/api/projects",
                    json={
                        "name": "e2e-live-repo",
                        "init_git": True,
                        "policy_profile": "standard",
                        "check_commands": [check_cmd],
                    },
                )
                assert create_proj.status_code == 201
                proj_path = Path(create_proj.json()["project"]["path"])

                # Seed a repo-local SKILL.md that matches prompt tokens
                skill_dir = proj_path / ".agents" / "skills" / "python"
                skill_dir.mkdir(parents=True)
                (skill_dir / "SKILL.md").write_text(
                    "---\nname: python\nrequires_network: false\nmin_role_access: read_only\n---\n# Python Skill\nUse typed Python.\n",
                    encoding="utf-8",
                )
                await asyncio.to_thread(_commit_all, proj_path, "add python skill")

                # Configure Feature workflow to use codex planner/implementer
                wf_resp = await http.get("/api/projects/e2e-live-repo/workflows")
                assert wf_resp.status_code == 200
                workflows = wf_resp.json()
                for node in workflows["workflows"]["feature"]["nodes"]:
                    if node["type"] == "task":
                        node["config"]["runtime"] = "codex"
                        node["config"]["model"] = "gpt-5-codex"
                put_wf = await http.put("/api/projects/e2e-live-repo/workflows", json=workflows)
                assert put_wf.status_code == 200

                # 3. Pair mobile phone over WireGuard IP 10.100.0.2 + subscribe push
                pair_start = await http.post(
                    "/api/devices/pair/start",
                    json={
                        "name": "Pixel 9",
                        "wireguard_ip": "10.100.0.2",
                        "permissions": ["read", "approve", "control", "switch_account"],
                    },
                )
                assert pair_start.status_code in {200, 201}
                pair_code = pair_start.json()["pair_code"]

                pair_done = await http.post(
                    "/api/devices/pair/complete",
                    json={"pair_code": pair_code},
                )
                assert pair_done.status_code in {200, 201}
                phone_token = pair_done.json()["bearer_token"]
                phone_id = pair_done.json()["device"]["device_id"]
                phone_headers = {
                    "Authorization": f"Bearer {phone_token}",
                    "X-Forwarded-For": "10.100.0.2",
                }

                sub_resp = await http.post(
                    "/api/devices/push-subscribe",
                    headers=phone_headers,
                    json={
                        "subscription": {
                            "endpoint": "https://push.example.test/pixel9",
                            "keys": {"p256dh": "k1", "auth": "k2"},
                        }
                    },
                )
                assert sub_resp.status_code == 200

                # 4. Create Feature Chat Thread and send message -> pauses at approval gate
                thr_resp = await http.post(
                    "/api/projects/e2e-live-repo/threads",
                    json={"title": "Add health endpoint", "workflow_name": "feature"},
                )
                assert thr_resp.status_code in {200, 201}
                thread_id = thr_resp.json()["thread"]["thread_id"]
                job_id = thr_resp.json()["job"]["job_id"]
                state_ver = thr_resp.json()["job"]["state_version"]
                wt_path = Path(thr_resp.json()["job"]["worktree_path"])

                msg_resp = await http.post(
                    f"/api/threads/{thread_id}/messages",
                    headers={"Idempotency-Key": "e2e-msg-1"},
                    json={
                        "prompt": "Fix crash bug and implement python health module",
                        "expected_state_version": state_ver,
                    },
                )
                assert msg_resp.status_code == 200, msg_resp.text
                msg_data = msg_resp.json()
                assert msg_data["job"]["status"] == "AWAITING_PLAN_APPROVAL"
                assert msg_data["suggest_bugfix_workflow"] is True
                assert any(
                    s["name"] == "python"
                    for m in msg_data["messages"]
                    for s in m.get("matched_skills", [])
                )

                # Simulate code edit in the isolated worktree before phone approves
                (wt_path / "health.py").write_text("def ok() -> bool:\n    return True\n", encoding="utf-8")

                # 5. Approve from paired phone over WireGuard IP -> runs real bwrap check inside supervisor-rs
                approve_resp = await http.post(
                    f"/api/threads/{thread_id}/continue",
                    headers={**phone_headers, "Idempotency-Key": "e2e-phone-approve"},
                    json={
                        "expected_state_version": msg_data["job"]["state_version"],
                        "approve_active_plan": True,
                    },
                )
                assert approve_resp.status_code == 200

                detail_resp = await http.get(f"/api/threads/{thread_id}", headers=phone_headers)
                assert detail_resp.status_code == 200
                detail = detail_resp.json()
                assert detail["job"]["status"] == "READY_FOR_PR"
                assert len(detail["check_results"]) >= 1
                assert detail["check_results"][-1]["passed"] is True
                assert detail["check_results"][-1]["snapshot_sha"] == detail["current_snapshot_sha"]

                # Verify diff & evidence artifacts over HTTP
                diff_resp = await http.get(f"/api/jobs/{job_id}/diff", headers=phone_headers)
                assert diff_resp.status_code == 200
                assert "health.py" in diff_resp.json()["diff"]

                ev_resp = await http.get(f"/api/jobs/{job_id}/evidence", headers=phone_headers)
                assert ev_resp.status_code == 200
                assert detail["current_snapshot_sha"] in ev_resp.text

                # 6. Merge isolated worktree into main
                merge_resp = await http.post(
                    f"/api/threads/{thread_id}/merge",
                    headers={"Idempotency-Key": "e2e-merge-1"},
                    json={"target_branch": "main"},
                )
                assert merge_resp.status_code == 200
                assert (proj_path / "health.py").is_file()

                # 7. Verify generic push notification (zero secret/path/code leakage)
                assert len(push_transport.sent) >= 1
                for item in push_transport.sent:
                    serialized = json.dumps(item["payload"])
                    assert "e2e-live-repo" not in serialized
                    assert "sk-live-secret" not in serialized
                    assert "health.py" not in serialized

                # 8. Revoke phone device and verify instant 403 block
                rev_resp = await http.post(
                    f"/api/devices/{phone_id}/revoke",
                    headers={"Idempotency-Key": "e2e-revoke-1"},
                )
                assert rev_resp.status_code == 200
                blocked = await http.get("/api/projects", headers=phone_headers)
                assert blocked.status_code == 403

                # 9. Verify real supervisor cgroup cleanup leaves 0 surviving PIDs
                chk_id = detail["check_results"][-1]["check_id"]
                status_after = await client.cgroup_status(f"chk_{chk_id[4:]}")
                assert status_after.running is False
                assert status_after.pids == []

                # 10. Verify local_only bwrap --unshare-net genuinely blocks outbound networking
                net_exit = None
                net_out: list[str] = []
                async for ev in client.run_sandboxed_stream(
                    attempt_id="e2e_unshare_net_probe",
                    worktree_path=proj_path,
                    network_mode="local_only",
                    read_only=True,
                    cmd=[
                        "python3",
                        "-c",
                        "import socket; s = socket.socket(); s.settimeout(1.0); s.connect(('1.1.1.1', 443))",
                    ],
                ):
                    if ev.get("type") == "output":
                        net_out.append(str(ev.get("data", "")))
                    elif ev.get("type") == "exited":
                        net_exit = ev.get("exit_code")
                assert net_exit is not None and net_exit != 0
                assert any(
                    msg in "".join(net_out).lower()
                    for msg in ("unreachable", "timed out", "error", "errno")
                )
    finally:
        sup_proc.terminate()
        await asyncio.wait_for(sup_proc.wait(), timeout=5.0)
