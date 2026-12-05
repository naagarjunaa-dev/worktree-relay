use crate::cgroup::{
    AttemptCgroup, cgroup_v2_mounted, detect_backend, systemd_user_available, unit_name_for_attempt,
};
use crate::protocol::{
    CgroupStatusParams, CgroupStatusResult, KillCgroupParams, KillCgroupResult, PingResult,
    RpcNotification, RpcRequest, RpcResponse, RunSandboxedParams, RunSandboxedResult,
    WritePtyParams,
};
use crate::pty::{AttemptRegistry, StreamEvent, new_registry, spawn_attempt};
use crate::sandbox::bwrap_available;
use anyhow::{Context, Result};
use serde_json::{Value, json};
use std::io::Write;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{UnixListener, UnixStream};
use tokio::sync::mpsc;

const VERSION: &str = env!("CARGO_PKG_VERSION");

pub async fn run_server(sock_path: &Path) -> Result<()> {
    if let Some(parent) = sock_path.parent() {
        std::fs::create_dir_all(parent)
            .with_context(|| format!("create socket parent {}", parent.display()))?;
    }
    if sock_path.exists() {
        std::fs::remove_file(sock_path)
            .with_context(|| format!("remove stale socket {}", sock_path.display()))?;
    }

    let listener = UnixListener::bind(sock_path)
        .with_context(|| format!("bind unix socket {}", sock_path.display()))?;
    std::fs::set_permissions(sock_path, std::fs::Permissions::from_mode(0o600))
        .with_context(|| format!("chmod 0600 {}", sock_path.display()))?;

    let registry = new_registry();
    eprintln!("supervisor-rs listening on {}", sock_path.display());

    loop {
        tokio::select! {
            accepted = listener.accept() => {
                match accepted {
                    Ok((stream, _)) => {
                        let reg = registry.clone();
                        tokio::spawn(async move {
                            if let Err(err) = handle_connection(stream, reg).await {
                                eprintln!("client connection error: {err:#}");
                            }
                        });
                    }
                    Err(err) => {
                        eprintln!("accept error: {err:#}");
                    }
                }
            }
            _ = tokio::signal::ctrl_c() => {
                shutdown_all_attempts(&registry).await;
                let _ = std::fs::remove_file(sock_path);
                break;
            }
        }
    }

    Ok(())
}

pub async fn handle_connection(stream: UnixStream, registry: AttemptRegistry) -> Result<()> {
    let (reader, mut writer) = stream.into_split();
    let (out_tx, mut out_rx) = mpsc::unbounded_channel::<String>();

    let writer_task = tokio::spawn(async move {
        while let Some(line) = out_rx.recv().await {
            if writer.write_all(line.as_bytes()).await.is_err()
                || writer.write_all(b"\n").await.is_err()
                || writer.flush().await.is_err()
            {
                break;
            }
        }
    });

    let mut lines = BufReader::new(reader).lines();
    while let Some(line) = lines.next_line().await? {
        if line.trim().is_empty() {
            continue;
        }
        let req: RpcRequest = match serde_json::from_str(&line) {
            Ok(req) => req,
            Err(err) => {
                let resp = RpcResponse::err(Value::Null, -32700, format!("parse error: {err}"));
                let _ = out_tx.send(serde_json::to_string(&resp)?);
                continue;
            }
        };

        let reg = registry.clone();
        let tx = out_tx.clone();
        tokio::spawn(async move {
            let resp = dispatch_request(req, reg, tx.clone()).await;
            if let Ok(serialized) = serde_json::to_string(&resp) {
                let _ = tx.send(serialized);
            }
        });
    }

    drop(out_tx);
    let _ = writer_task.await;
    Ok(())
}

async fn shutdown_all_attempts(registry: &AttemptRegistry) {
    let cgroups: Vec<AttemptCgroup> = {
        let guard = registry.lock().await;
        guard.values().map(|a| a.cgroup.clone()).collect()
    };
    for mut cg in cgroups {
        let _ =
            tokio::task::spawn_blocking(move || cg.kill_and_verify(Duration::from_secs(2))).await;
    }
}

async fn dispatch_request(
    req: RpcRequest,
    registry: AttemptRegistry,
    conn_tx: mpsc::UnboundedSender<String>,
) -> RpcResponse {
    let id = req.id.unwrap_or(Value::Null);
    if req.jsonrpc != "2.0" {
        return RpcResponse::err(id, -32600, "invalid jsonrpc version");
    }

    match req.method.as_str() {
        "ping" => {
            let result = tokio::task::spawn_blocking(|| PingResult {
                service: "supervisor-rs",
                version: VERSION,
                bwrap_available: bwrap_available(),
                cgroup_v2_available: cgroup_v2_mounted(),
                systemd_user_available: systemd_user_available(),
            })
            .await;
            match result {
                Ok(res) => RpcResponse::ok(id, json!(res)),
                Err(err) => RpcResponse::err(id, -32603, err.to_string()),
            }
        }
        "run_sandboxed" => {
            let params: RunSandboxedParams = match serde_json::from_value(req.params) {
                Ok(p) => p,
                Err(err) => return RpcResponse::err(id, -32602, format!("invalid params: {err}")),
            };
            handle_run_sandboxed(id, params, registry, conn_tx).await
        }
        "kill_cgroup" => {
            let params: KillCgroupParams = match serde_json::from_value(req.params) {
                Ok(p) => p,
                Err(err) => return RpcResponse::err(id, -32602, format!("invalid params: {err}")),
            };
            handle_kill_cgroup(id, params, registry).await
        }
        "cgroup_status" => {
            let params: CgroupStatusParams = match serde_json::from_value(req.params) {
                Ok(p) => p,
                Err(err) => return RpcResponse::err(id, -32602, format!("invalid params: {err}")),
            };
            handle_cgroup_status(id, params, registry).await
        }
        "write_pty" => {
            let params: WritePtyParams = match serde_json::from_value(req.params) {
                Ok(p) => p,
                Err(err) => return RpcResponse::err(id, -32602, format!("invalid params: {err}")),
            };
            handle_write_pty(id, params, registry).await
        }
        other => RpcResponse::err(id, -32601, format!("method not found: {other}")),
    }
}

async fn handle_run_sandboxed(
    id: Value,
    params: RunSandboxedParams,
    registry: AttemptRegistry,
    conn_tx: mpsc::UnboundedSender<String>,
) -> RpcResponse {
    let wait = params.wait;
    let stream_output = params.stream_output;
    let attempt_id = params.attempt_id.clone();

    let (ev_tx, mut ev_rx) = mpsc::unbounded_channel::<StreamEvent>();
    let spawned = match spawn_attempt(params, registry, Some(ev_tx)).await {
        Ok(s) => s,
        Err(err) => return RpcResponse::err(id, -32000, format!("{err:#}")),
    };

    if wait {
        let collector = tokio::spawn(async move {
            let mut combined_output = String::new();
            while let Some(ev) = ev_rx.recv().await {
                match ev {
                    StreamEvent::Output(out) => {
                        combined_output.push_str(&out.data);
                        if stream_output {
                            send_notification(&conn_tx, "attempt.output", json!(out));
                        }
                    }
                    StreamEvent::Exited(exited) => {
                        if stream_output {
                            send_notification(&conn_tx, "attempt.exited", json!(exited));
                        }
                        break;
                    }
                }
            }
            combined_output
        });

        let exit_code = spawned.join.await.ok().flatten();
        let output = collector.await.unwrap_or_default();

        return RpcResponse::ok(
            id,
            json!(RunSandboxedResult {
                attempt_id,
                cgroup_name: spawned.unit_name,
                cgroup_mode: spawned.backend.as_str().to_owned(),
                pid: spawned.pid,
                exit_code,
                output: Some(output),
            }),
        );
    }

    tokio::spawn(async move {
        while let Some(ev) = ev_rx.recv().await {
            if !stream_output {
                continue;
            }
            let (method, payload) = match ev {
                StreamEvent::Output(out) => ("attempt.output", json!(out)),
                StreamEvent::Exited(exited) => ("attempt.exited", json!(exited)),
            };
            if !send_notification(&conn_tx, method, payload) {
                break;
            }
        }
    });

    RpcResponse::ok(
        id,
        json!(RunSandboxedResult {
            attempt_id,
            cgroup_name: spawned.unit_name,
            cgroup_mode: spawned.backend.as_str().to_owned(),
            pid: spawned.pid,
            exit_code: None,
            output: None,
        }),
    )
}

fn send_notification(tx: &mpsc::UnboundedSender<String>, method: &str, payload: Value) -> bool {
    let notif = RpcNotification::new(method, payload);
    serde_json::to_string(&notif)
        .map(|line| tx.send(line).is_ok())
        .unwrap_or(false)
}

async fn handle_kill_cgroup(
    id: Value,
    params: KillCgroupParams,
    registry: AttemptRegistry,
) -> RpcResponse {
    let maybe_cgroup = {
        let guard = registry.lock().await;
        guard.get(&params.attempt_id).map(|a| a.cgroup.clone())
    };

    let mut cgroup = maybe_cgroup.unwrap_or_else(|| AttemptCgroup {
        attempt_id: params.attempt_id.clone(),
        unit_name: unit_name_for_attempt(&params.attempt_id),
        backend: detect_backend(),
        cgroup_dir: None,
        root_pid: None,
    });

    let timeout = Duration::from_millis(params.timeout_ms);
    let unit_name = cgroup.unit_name.clone();

    let res = tokio::task::spawn_blocking(move || cgroup.kill_and_verify(timeout)).await;
    match res {
        Ok(Ok((killed, surviving_pids, method))) => {
            if killed {
                let mut guard = registry.lock().await;
                if let Some(entry) = guard.get_mut(&params.attempt_id) {
                    entry.finished = true;
                }
            }
            RpcResponse::ok(
                id,
                json!(KillCgroupResult {
                    attempt_id: params.attempt_id,
                    cgroup_name: unit_name,
                    killed,
                    surviving_pids,
                    method: method.to_owned(),
                }),
            )
        }
        Ok(Err(err)) => RpcResponse::err(id, -32000, format!("{err:#}")),
        Err(err) => RpcResponse::err(id, -32603, err.to_string()),
    }
}

async fn handle_cgroup_status(
    id: Value,
    params: CgroupStatusParams,
    registry: AttemptRegistry,
) -> RpcResponse {
    let maybe_cgroup = {
        let guard = registry.lock().await;
        guard.get(&params.attempt_id).map(|a| a.cgroup.clone())
    };

    let cgroup = maybe_cgroup.unwrap_or_else(|| AttemptCgroup {
        attempt_id: params.attempt_id.clone(),
        unit_name: unit_name_for_attempt(&params.attempt_id),
        backend: detect_backend(),
        cgroup_dir: None,
        root_pid: None,
    });

    let unit_name = cgroup.unit_name.clone();
    let pids = tokio::task::spawn_blocking(move || cgroup.live_pids())
        .await
        .unwrap_or_default();

    RpcResponse::ok(
        id,
        json!(CgroupStatusResult {
            attempt_id: params.attempt_id,
            cgroup_name: unit_name,
            running: !pids.is_empty(),
            pids,
        }),
    )
}

async fn handle_write_pty(
    id: Value,
    params: WritePtyParams,
    registry: AttemptRegistry,
) -> RpcResponse {
    let maybe_writer = {
        let guard = registry.lock().await;
        guard
            .get(&params.attempt_id)
            .and_then(|a| a.pty_writer.clone())
    };
    let Some(writer) = maybe_writer else {
        return RpcResponse::err(id, -32004, "no active PTY for attempt_id");
    };

    let data = params.data;
    let res = tokio::task::spawn_blocking(move || -> Result<usize> {
        let mut guard = writer
            .lock()
            .map_err(|_| anyhow::anyhow!("pty writer lock poisoned"))?;
        let bytes = data.as_bytes();
        guard.write_all(bytes)?;
        guard.flush()?;
        Ok(bytes.len())
    })
    .await;

    match res {
        Ok(Ok(bytes_written)) => RpcResponse::ok(id, json!({ "bytes_written": bytes_written })),
        Ok(Err(err)) => RpcResponse::err(id, -32000, format!("{err:#}")),
        Err(err) => RpcResponse::err(id, -32603, err.to_string()),
    }
}
