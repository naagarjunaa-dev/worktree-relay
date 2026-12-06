from __future__ import annotations

import hashlib
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Self

import httpx
import pytest
from relay_py.adapters import (
    AntigravityAdapter,
    AttemptContext,
    ClaudeAdapter,
    CodexAdapter,
    CommandCodeAdapter,
    LocalModelAdapter,
    RateLimitError,
    build_default_adapters,
)
from relay_py.adapters.antigravity import READ_ONLY_TOOLS, WRITE_TOOLS
from relay_py.db import RelayRepository
from relay_py.engine import (
    CgroupStatus,
    JobStateMachine,
    KillCgroupReceipt,
    compute_snapshot_sha,
    create_worktree,
)
from relay_py.routing import (
    LoopbackCredentialProxy,
    NoEligibleRouteError,
    build_generic_push_payload,
    check_route_policy,
    handle_limit_interception,
    resolve_policy,
    select_route,
)


class MockSupervisor:
    def __init__(self) -> None:
        self.commands: list[tuple[str, bool, list[str], dict[str, str], str | None]] = []
        self.killed: list[str] = []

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
        self.commands.append((attempt_id, read_only, cmd, env or {}, cli_auth_profile))
        yield {"type": "started", "cgroup_name": f"worktree-relay-attempt-{attempt_id}.scope"}
        yield {"type": "output", "stream": "stdout", "data": "done\n"}
        yield {"type": "exited", "exit_code": 0}


def _init_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "main.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    wt, base = create_worktree(repo, tmp_path / "worktrees" / "j1", "relay/j1")
    return repo, wt, base


def test_policy_precedence_and_budget_guard(tmp_path: Path) -> None:
    baseline = resolve_policy(personal_config_path=tmp_path / "missing.toml")
    assert baseline.roles == {}
    assert baseline.metered_allowance_usd == 0.0
    assert baseline.free_first is True

    personal = tmp_path / "personal.toml"
    personal.write_text(
        'policy_profile = "standard"\n'
        'allowed_accounts = ["work-agy", "work-claude"]\n'
        "[roles]\n"
        'plan = { runtime = "antigravity", model = "gemini-2.5-pro", account = "work-agy" }\n',
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".worktree-relay.toml").write_text(
        'policy_profile = "local_only"\n'
        'allowed_accounts = ["local-endpoint"]\n',
        encoding="utf-8",
    )

    resolved = resolve_policy(
        repo_path=repo,
        personal_config_path=personal,
        run_override={"metered_allowance_usd": 5.0},
    )
    assert resolved.policy_profile == "local_only"
    assert resolved.allowed_accounts == ("local-endpoint",)
    assert resolved.metered_allowance_usd == 5.0

    ok_local, _ = check_route_policy(resolved, account_id="local-endpoint", billing_mode="local")
    assert ok_local is True
    ok_hosted, reason = check_route_policy(
        resolved, account_id="local-endpoint", billing_mode="included"
    )
    assert ok_hosted is False and reason is not None

    zero_budget = resolve_policy(personal_config_path=None)
    ok_metered, reason_m = check_route_policy(
        zero_budget, account_id="any", billing_mode="metered"
    )
    assert ok_metered is False and "0.0" in (reason_m or "")


@pytest.mark.asyncio
async def test_loopback_credential_proxy_injects_secret_and_blocks_policy_violations() -> None:
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    upstream_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    proxy = LoopbackCredentialProxy(client=upstream_client)
    base_url = await proxy.start()
    try:
        std_policy = resolve_policy(
            personal_config_path=None,
            run_override={"allowed_accounts": ["work-claude"]},
        )
        token = proxy.register_grant(
            job_id="j1",
            attempt_id="a1",
            account_id="work-claude",
            upstream_base_url="https://api.anthropic.com",
            auth_header_name="x-api-key",
            auth_header_value="real-host-secret-never-in-sandbox",
            policy=std_policy,
        )

        async with httpx.AsyncClient() as caller:
            ok_resp = await caller.post(
                f"{base_url}/v1/messages",
                headers={"x-relay-proxy-token": token},
                json={"ping": 1},
            )
            assert ok_resp.status_code == 200
            assert seen_headers[0]["x-api-key"] == "real-host-secret-never-in-sandbox"
            assert "x-relay-proxy-token" not in seen_headers[0]

            # Local-only grant must be blocked with 403.
            local_token = proxy.register_grant(
                job_id="j2",
                attempt_id="a2",
                account_id="work-claude",
                upstream_base_url="https://api.anthropic.com",
                auth_header_name="x-api-key",
                auth_header_value="secret",
                policy=resolve_policy(
                    personal_config_path=None,
                    run_override={"policy_profile": "local_only", "allowed_accounts": ["work-claude"]},
                ),
            )
            blocked = await caller.post(
                f"{base_url}/v1/messages",
                headers={"x-relay-proxy-token": local_token},
                json={},
            )
            assert blocked.status_code == 403

            # Disallowed egress host must be blocked with 403.
            bad_host_token = proxy.register_grant(
                job_id="j3",
                attempt_id="a3",
                account_id="work-claude",
                upstream_base_url="https://evil.example.com",
                auth_header_name="x-api-key",
                auth_header_value="secret",
                policy=std_policy,
            )
            blocked_host = await caller.post(
                f"{base_url}/v1/messages",
                headers={"x-relay-proxy-token": bad_host_token},
                json={},
            )
            assert blocked_host.status_code == 403
    finally:
        await proxy.stop()
        await upstream_client.aclose()


@pytest.mark.asyncio
async def test_all_six_adapters_contracts_and_local_optional_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = MockSupervisor()
    adapters = build_default_adapters(sup)
    assert set(adapters.keys()) == {
        "antigravity",
        "claude",
        "codex",
        "command-code",
        "gemini",
        "local-model",
    }

    # LocalModelAdapter cleanly reports unavailable when no local server is running.
    offline_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: (_ for _ in ()).throw(httpx.ConnectError("down")))
    )
    local_offline = LocalModelAdapter(
        supervisor=sup,
        openai_base_url="http://127.0.0.1:8080/v1",
        ollama_base_url="http://127.0.0.1:11434",
        http_client=offline_client,
    )
    assert await local_offline.discover() == []
    ent = await local_offline.check_entitlement("local", resolve_policy(personal_config_path=None))
    assert ent.authorized is False and ent.billing_mode == "local"
    await offline_client.aclose()

    # LocalModelAdapter discovers OpenAI-compatible models and runs 1-turn tool-call probe.
    def local_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen3.5:4b"}]})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"tool_calls": [{"id": "c1", "function": {"name": "echo_probe"}}]}}
                ]
            },
        )

    local_client = httpx.AsyncClient(transport=httpx.MockTransport(local_handler))
    local_online = LocalModelAdapter(
        supervisor=sup,
        openai_base_url="http://127.0.0.1:8080/v1",
        ollama_base_url="",
        http_client=local_client,
    )
    caps = await local_online.discover()
    assert [c.model_id for c in caps] == ["qwen3.5:4b"]
    assert await local_online.probe_tool_call("http://127.0.0.1:8080/v1", "qwen3.5:4b") is True
    await local_client.aclose()

    # CommandCodeAdapter enforces --yolo only on write stages, never on read_only stages.
    monkeypatch.setattr("relay_py.adapters.command_code.which_binary", lambda _: "/usr/bin/cmd")
    cmd_adapter = CommandCodeAdapter(supervisor=sup)
    ro_ctx = AttemptContext(
        job_id="j1",
        attempt_id="att_ro",
        stage="REVIEWING",
        worktree_path=tmp_path,
        prompt="Review diff",
        model_id="default",
        account_id="work-cmd",
        policy_profile="standard",
        read_only=True,
        network_mode="standard",
    )
    _ = [ev async for ev in cmd_adapter.execute(ro_ctx)]
    assert "--yolo" not in sup.commands[-1][2]

    rw_ctx = AttemptContext(
        job_id="j1",
        attempt_id="att_rw",
        stage="IMPLEMENTING",
        worktree_path=tmp_path,
        prompt="Edit file",
        model_id="default",
        account_id="work-cmd",
        policy_profile="standard",
        read_only=False,
        network_mode="standard",
    )
    _ = [ev async for ev in cmd_adapter.execute(rw_ctx)]
    assert "--yolo" in sup.commands[-1][2]

    # AntigravityAdapter restricts BuiltinTools when read_only=True.
    captured_tools: list[Any] = []

    class FakeAgySession:
        def __init__(self, cfg: Any) -> None:
            captured_tools.append(cfg.capabilities.enabled_tools)

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def chat(self, prompt: str) -> AsyncIterator[str]:
            async def _gen() -> AsyncIterator[str]:
                yield "planned"

            return _gen()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    agy_adapter = AntigravityAdapter(supervisor=sup, mode="sdk", agent_factory=FakeAgySession)
    _ = [ev async for ev in agy_adapter.execute(ro_ctx)]
    _ = [ev async for ev in agy_adapter.execute(rw_ctx)]
    assert captured_tools[0] == READ_ONLY_TOOLS
    assert captured_tools[1] == WRITE_TOOLS


@pytest.mark.asyncio
async def test_dynamic_discovery_and_gemini_oauth_cli_without_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from relay_py.adapters import GeminiAdapter

    sup = MockSupervisor()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    # 1. Gemini CLI OAuth mode works with no GEMINI_API_KEY and passes cli_auth_profile='gemini'.
    monkeypatch.setattr("relay_py.adapters.gemini.which_binary", lambda _: "/usr/bin/gemini")
    gem = GeminiAdapter(supervisor=sup, mode="auto")
    ent = await gem.check_entitlement("personal-google", resolve_policy(personal_config_path=None))
    assert ent.authorized is True
    assert ent.billing_mode == "included"

    ro_ctx = AttemptContext(
        job_id="j_gem",
        attempt_id="att_gem_ro",
        stage="PLANNING",
        worktree_path=tmp_path,
        prompt="Plan",
        model_id="auto",
        account_id="personal-google",
        policy_profile="standard",
        read_only=True,
        network_mode="standard",
    )
    _ = [ev async for ev in gem.execute(ro_ctx)]
    _, _, cmd_ro, _, auth_ro = sup.commands[-1]
    assert "--approval-mode" in cmd_ro and "plan" in cmd_ro
    assert "-m" not in cmd_ro
    assert auth_ro == "gemini"

    rw_ctx = AttemptContext(
        job_id="j_gem",
        attempt_id="att_gem_rw",
        stage="IMPLEMENTING",
        worktree_path=tmp_path,
        prompt="Edit",
        model_id="pro",
        account_id="personal-google",
        policy_profile="standard",
        read_only=False,
        network_mode="standard",
    )
    _ = [ev async for ev in gem.execute(rw_ctx)]
    _, _, cmd_rw, _, auth_rw = sup.commands[-1]
    assert "--approval-mode" in cmd_rw and "yolo" in cmd_rw
    assert "-m" in cmd_rw and "pro" in cmd_rw
    assert auth_rw == "gemini"

    # 2. CodexAdapter reads ~/.codex/models_cache.json dynamically.
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    (codex_dir / "models_cache.json").write_text(
        '{"models": [{"slug": "gpt-5.4-codex", "display_name": "GPT 5.4 Codex"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr("relay_py.adapters.codex.which_binary", lambda _: "/usr/bin/codex")
    codex = CodexAdapter(supervisor=sup, mode="cli")
    codex_caps = await codex.discover()
    assert codex_caps[0].model_id == "gpt-5.4-codex"

    # 3. Router allows explicitly configured newer model IDs for enabled CLI runtimes.
    monkeypatch.setattr("relay_py.adapters.claude.which_binary", lambda _: "/usr/bin/claude")
    adapters = {"claude": ClaudeAdapter(supervisor=sup, mode="cli")}
    custom_policy = resolve_policy(
        personal_config_path=None,
        run_override={
            "roles": {
                "implement": {
                    "runtime": "claude",
                    "model": "claude-next-custom",
                    "account": "work-claude",
                }
            }
        },
    )
    selected = await select_route(stage="IMPLEMENTING", policy=custom_policy, adapters=adapters)
    assert selected.model_id == "claude-next-custom"

    # 4. Live API /models discovery when key is present.
    api_http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"data": [{"id": "claude-4.9-sonnet", "display_name": "Claude 4.9 Sonnet"}]},
            )
        )
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    claude_api = ClaudeAdapter(supervisor=sup, mode="api", http_client=api_http)
    live_caps = await claude_api.discover()
    assert [c.model_id for c in live_caps] == ["claude-4.9-sonnet"]
    await api_http.aclose()


@pytest.mark.asyncio
async def test_phase0_exit_gate_multi_runtime_429_handoff_and_generic_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phase 0 Exit Gate:
    Plan on Antigravity -> Approve -> Implement on Claude via loopback proxy ->
    Simulated 429 mid-edit -> Cgroup kill + HANDOFF.md -> Fallback to Codex/Local without losing edits.
    """
    repo, wt_path, base_commit = _init_repo(tmp_path)
    db = RelayRepository(tmp_path / "relay.sqlite")
    await db.initialize()
    sup = MockSupervisor()
    sm = JobStateMachine(db, sup)

    call_count = {"claude": 0, "codex": 0}

    def upstream_handler(request: httpx.Request) -> httpx.Response:
        if "/v1/messages" in request.url.path:
            call_count["claude"] += 1
            return httpx.Response(429, text="Rate limit exceeded")
        if "/v1/chat/completions" in request.url.path:
            call_count["codex"] += 1
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Resumed from HANDOFF.md"}}]},
            )
        return httpx.Response(404)

    upstream_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))
    proxy = LoopbackCredentialProxy(client=upstream_client)
    proxy_url = await proxy.start()

    try:
        monkeypatch.setenv("GEMINI_API_KEY", "host-gemini-secret")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "host-claude-secret")
        monkeypatch.setenv("OPENAI_API_KEY", "host-openai-secret")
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
                    yield "1. Edit main.py"

                return _gen()

        adapters = {
            "antigravity": AntigravityAdapter(supervisor=sup, mode="sdk", agent_factory=FakeAgy),
            "claude": ClaudeAdapter(supervisor=sup, mode="api", billing_mode="included"),
            "codex": CodexAdapter(supervisor=sup, mode="api", billing_mode="free"),
        }

        policy = resolve_policy(
            personal_config_path=None,
            run_override={
                "policy_profile": "standard",
                "allowed_accounts": ["work-agy", "work-claude", "work-codex"],
                "auto_fallback": True,
                "roles": {
                    "plan": {"runtime": "antigravity", "model": "gemini-2.5-pro", "account": "work-agy"},
                    "implement": {"runtime": "claude", "model": "claude-sonnet-4-6", "account": "work-claude"},
                },
                "fallbacks": {
                    "implement": [
                        {"runtime": "codex", "model": "gpt-5-codex", "account": "work-codex"}
                    ]
                },
            },
        )

        await db.register_device(
            device_id="phone_1",
            name="Phone",
            token_hash=hashlib.sha256(b"tok").hexdigest(),
            wireguard_ip="10.100.0.2",
            permissions=["read", "approve", "control"],
        )
        job = await db.create_job(
            job_id="104",
            repo_path=str(repo),
            base_commit=base_commit,
            worktree_path=str(wt_path),
            policy_profile=policy.policy_profile,
        )

        # 1. Plan on Runtime A (Antigravity).
        plan_route = await select_route(stage="PLANNING", policy=policy, adapters=adapters)
        assert plan_route.runtime_id == "antigravity"
        job, att_plan = await sm.start_stage_attempt(
            job_id="104",
            stage="PLANNING",
            runtime_id=plan_route.runtime_id,
            model_id=plan_route.model_id,
            account_id=plan_route.account_id,
            billing_mode=plan_route.billing_mode,
            routing_reason=plan_route.routing_reason,
            expected_state_version=job.state_version,
            attempt_id="att_plan",
        )
        plan_chunks = [
            ev.message
            async for ev in adapters["antigravity"].execute(
                AttemptContext(
                    job_id="104",
                    attempt_id="att_plan",
                    stage="PLANNING",
                    worktree_path=wt_path,
                    prompt="Create plan",
                    model_id=plan_route.model_id,
                    account_id=plan_route.account_id,
                    policy_profile=policy.policy_profile,
                    read_only=True,
                    network_mode="standard",
                )
            )
            if ev.event_type == "output"
        ]
        job, _ = await sm.finish_stage_attempt(
            job_id="104",
            attempt_id=att_plan.attempt_id,
            exit_reason="COMPLETED",
            new_job_status="AWAITING_PLAN_APPROVAL",
        )
        job, rev = await sm.submit_plan_revision(
            job_id="104",
            content_md="".join(plan_chunks),
            expected_state_version=job.state_version,
        )
        await sm.approve_plan(
            job_id="104",
            revision_id=rev.revision_id,
            device_id="phone_1",
            expected_state_version=job.state_version,
            idempotency_key="approve-104",
        )
        job = await db.get_job("104")

        # 2. Start Implement on Runtime B (Claude API through loopback proxy), make partial edit, hit 429.
        # Note: Free-first picks free Codex ahead of included Claude if both are evaluated;
        # test both explicit Claude start and Free-first fallback!
        claude_token = proxy.register_grant(
            job_id="104",
            attempt_id="att_impl_1",
            account_id="work-claude",
            upstream_base_url="https://api.anthropic.com",
            auth_header_name="x-api-key",
            auth_header_value="host-claude-secret",
            policy=policy,
        )
        job, att_impl_1 = await sm.start_stage_attempt(
            job_id="104",
            stage="IMPLEMENTING",
            runtime_id="claude",
            model_id="claude-sonnet-4-6",
            account_id="work-claude",
            billing_mode="included",
            routing_reason="primary",
            expected_state_version=job.state_version,
            attempt_id="att_impl_1",
        )
        (wt_path / "main.py").write_text("x = 2  # partial edit before 429\n", encoding="utf-8")

        with pytest.raises(RateLimitError) as exc_info:
            _ = [
                ev
                async for ev in adapters["claude"].execute(
                    AttemptContext(
                        job_id="104",
                        attempt_id="att_impl_1",
                        stage="IMPLEMENTING",
                        worktree_path=wt_path,
                        prompt="Implement change",
                        model_id="claude-sonnet-4-6",
                        account_id="work-claude",
                        policy_profile=policy.policy_profile,
                        read_only=False,
                        network_mode="standard",
                        proxy_url=proxy_url,
                        proxy_token=claude_token,
                    )
                )
            ]
        assert exc_info.value.reason == "RATE_LIMITED"

        handoff_file = tmp_path / "artifacts" / "HANDOFF.md"
        outcome = await handle_limit_interception(
            repo=db,
            state_machine=sm,
            job_id="104",
            attempt_id=att_impl_1.attempt_id,
            stage="IMPLEMENTING",
            exit_reason=exc_info.value.reason,
            policy=policy,
            adapters=adapters,
            handoff_output_path=handoff_file,
        )
        assert outcome.auto_fell_back is True
        assert outcome.next_route is not None
        assert outcome.next_route.runtime_id == "codex"
        assert "att_impl_1" in outcome.handoff_md
        assert "main.py" in outcome.handoff_md

        # 3. Finish stage on fallback route (Codex) using generated HANDOFF.md, preserving edits.
        job = await db.get_job("104")
        codex_token = proxy.register_grant(
            job_id="104",
            attempt_id="att_impl_2",
            account_id=outcome.next_route.account_id,
            upstream_base_url="https://api.openai.com",
            auth_header_name="Authorization",
            auth_header_value="Bearer host-openai-secret",
            policy=policy,
        )
        job, _att_impl_2 = await sm.start_stage_attempt(
            job_id="104",
            stage="IMPLEMENTING",
            runtime_id=outcome.next_route.runtime_id,
            model_id=outcome.next_route.model_id,
            account_id=outcome.next_route.account_id,
            billing_mode=outcome.next_route.billing_mode,
            routing_reason=outcome.next_route.routing_reason,
            expected_state_version=job.state_version,
            attempt_id="att_impl_2",
        )
        events = [
            ev
            async for ev in adapters["codex"].execute(
                AttemptContext(
                    job_id="104",
                    attempt_id="att_impl_2",
                    stage="IMPLEMENTING",
                    worktree_path=wt_path,
                    prompt="Finish implementation",
                    model_id=outcome.next_route.model_id,
                    account_id=outcome.next_route.account_id,
                    policy_profile=policy.policy_profile,
                    read_only=False,
                    network_mode="standard",
                    proxy_url=proxy_url,
                    proxy_token=codex_token,
                    handoff_md_path=handoff_file,
                )
            )
        ]
        assert any("Resumed from HANDOFF.md" in ev.message for ev in events)
        assert "partial edit" in (wt_path / "main.py").read_text(encoding="utf-8")
        snap = compute_snapshot_sha(wt_path)
        assert len(snap) == 40
        assert call_count == {"claude": 1, "codex": 1}

        # Verify generic push privacy rule when auto_fallback is disabled.
        push = build_generic_push_payload("104")
        assert "repo" not in push["body"].lower()
        assert str(wt_path) not in push["body"]
        assert "104" in push["body"]

        # Verify metered-only fallback raises NoEligibleRouteError when allowance is $0.
        metered_policy = resolve_policy(
            personal_config_path=None,
            run_override={
                "allowed_accounts": ["paid-codex"],
                "metered_allowance_usd": 0.0,
                "roles": {
                    "implement": {"runtime": "codex", "model": "gpt-5-codex", "account": "paid-codex"}
                },
            },
        )
        metered_adapters = {
            "codex": CodexAdapter(supervisor=sup, mode="api", billing_mode="metered")
        }
        with pytest.raises(NoEligibleRouteError):
            await select_route(
                stage="IMPLEMENTING", policy=metered_policy, adapters=metered_adapters
            )
    finally:
        await proxy.stop()
        await upstream_client.aclose()
        await db.close()
