use crate::cgroup::{
    AttemptCgroup, CgroupBackend, attach_pid_to_cgroup, create_direct_cgroup_dir, detect_backend,
    resolve_systemd_cgroup_dir, unit_name_for_attempt, wrap_with_systemd_scope,
};
use crate::protocol::{AttemptExitedEvent, AttemptOutputEvent, RunSandboxedParams};
use crate::redactor::{SecretRedactor, StreamingRedactor};
use crate::sandbox::build_sandbox_command;
use anyhow::{Context, Result};
use nix::unistd::setsid;
use portable_pty::{CommandBuilder, MasterPty, PtySize, native_pty_system};
use std::collections::HashMap;
use std::io::{Read, Write};
use std::os::unix::process::CommandExt;
use std::sync::Arc;
use std::time::Duration;
use tokio::io::{AsyncRead, AsyncReadExt};
use tokio::process::Command;
use tokio::sync::{Mutex, mpsc};

#[derive(Debug, Clone)]
pub enum StreamEvent {
    Output(AttemptOutputEvent),
    Exited(AttemptExitedEvent),
}

pub struct RunningAttempt {
    pub cgroup: AttemptCgroup,
    pub pty_writer: Option<Arc<std::sync::Mutex<Box<dyn Write + Send>>>>,
    pub _pty_master: Option<Box<dyn MasterPty + Send>>,
    pub finished: bool,
    pub exit_code: Option<i32>,
}

pub type AttemptRegistry = Arc<Mutex<HashMap<String, RunningAttempt>>>;

pub fn new_registry() -> AttemptRegistry {
    Arc::new(Mutex::new(HashMap::new()))
}

pub struct SpawnedAttempt {
    pub pid: u32,
    pub unit_name: String,
    pub backend: CgroupBackend,
    pub join: tokio::task::JoinHandle<Option<i32>>,
}

pub async fn spawn_attempt(
    params: RunSandboxedParams,
    registry: AttemptRegistry,
    events_tx: Option<mpsc::UnboundedSender<StreamEvent>>,
) -> Result<SpawnedAttempt> {
    let built = build_sandbox_command(&params)?;
    let backend = detect_backend();
    let unit_name = unit_name_for_attempt(&params.attempt_id);
    let redactor = SecretRedactor::new(params.secret_values.clone());

    if params.use_pty {
        spawn_pty_attempt(
            params,
            built.program,
            built.args,
            built.env,
            built.cwd,
            backend,
            unit_name,
            redactor,
            registry,
            events_tx,
        )
        .await
    } else {
        spawn_piped_attempt(
            params,
            built.program,
            built.args,
            built.env,
            built.cwd,
            backend,
            unit_name,
            redactor,
            registry,
            events_tx,
        )
        .await
    }
}

#[allow(clippy::too_many_arguments)]
async fn spawn_piped_attempt(
    params: RunSandboxedParams,
    program: String,
    args: Vec<String>,
    env: std::collections::BTreeMap<String, String>,
    cwd: std::path::PathBuf,
    backend: CgroupBackend,
    unit_name: String,
    redactor: SecretRedactor,
    registry: AttemptRegistry,
    events_tx: Option<mpsc::UnboundedSender<StreamEvent>>,
) -> Result<SpawnedAttempt> {
    let (launch_prog, launch_args) = match backend {
        CgroupBackend::SystemdUser => wrap_with_systemd_scope(&unit_name, &program, &args),
        CgroupBackend::DirectCgroupV2 | CgroupBackend::ProcessGroupFallback => (program, args),
    };

    let mut std_cmd = std::process::Command::new(&launch_prog);
    std_cmd
        .args(&launch_args)
        .current_dir(&cwd)
        .env_clear()
        .envs(&env)
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped());

    if backend == CgroupBackend::SystemdUser {
        for var in ["DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"] {
            if let Some(val) = std::env::var_os(var) {
                std_cmd.env(var, val);
            }
        }
    }

    if backend == CgroupBackend::ProcessGroupFallback {
        // SAFETY: setsid() is async-signal-safe and isolates the child in its own session/pgid.
        unsafe {
            std_cmd.pre_exec(|| {
                setsid().map_err(std::io::Error::other)?;
                Ok(())
            });
        }
    }

    let mut cmd = Command::from(std_cmd);
    let mut child = cmd
        .spawn()
        .with_context(|| format!("spawn {launch_prog}"))?;

    let pid = child.id().context("spawned child missing pid")?;
    let cgroup_dir = match backend {
        CgroupBackend::DirectCgroupV2 => {
            let dir = create_direct_cgroup_dir(&unit_name)?;
            attach_pid_to_cgroup(&dir, pid)?;
            Some(dir)
        }
        CgroupBackend::SystemdUser => resolve_systemd_cgroup_dir(&unit_name),
        CgroupBackend::ProcessGroupFallback => None,
    };

    let attempt_cgroup = AttemptCgroup {
        attempt_id: params.attempt_id.clone(),
        unit_name: unit_name.clone(),
        backend,
        cgroup_dir,
        root_pid: Some(pid),
    };

    {
        let mut guard = registry.lock().await;
        guard.insert(
            params.attempt_id.clone(),
            RunningAttempt {
                cgroup: attempt_cgroup,
                pty_writer: None,
                _pty_master: None,
                finished: false,
                exit_code: None,
            },
        );
    }

    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let attempt_id = params.attempt_id.clone();

    let join = tokio::spawn(async move {
        let out_tx = events_tx.clone();
        let err_tx = events_tx.clone();
        let out_id = attempt_id.clone();
        let err_id = attempt_id.clone();
        let out_redactor = redactor.clone();
        let err_redactor = redactor;

        let out_task = tokio::spawn(async move {
            if let Some(reader) = stdout {
                pump_async_stream(reader, out_id, "stdout", out_redactor, out_tx).await;
            }
        });
        let err_task = tokio::spawn(async move {
            if let Some(reader) = stderr {
                pump_async_stream(reader, err_id, "stderr", err_redactor, err_tx).await;
            }
        });

        let status = child.wait().await.ok();
        let _ = tokio::join!(out_task, err_task);
        let exit_code = status.and_then(|s| s.code());
        let surviving_pids = finalize_attempt(&registry, &attempt_id, exit_code).await;

        if let Some(tx) = events_tx {
            let _ = tx.send(StreamEvent::Exited(AttemptExitedEvent {
                attempt_id,
                exit_code,
                killed: false,
                surviving_pids,
            }));
        }
        exit_code
    });

    Ok(SpawnedAttempt {
        pid,
        unit_name,
        backend,
        join,
    })
}

async fn finalize_attempt(
    registry: &AttemptRegistry,
    attempt_id: &str,
    exit_code: Option<i32>,
) -> usize {
    let maybe_cgroup = {
        let mut guard = registry.lock().await;
        guard.get_mut(attempt_id).map(|entry| {
            entry.finished = true;
            entry.exit_code = exit_code;
            entry.cgroup.clone()
        })
    };

    let Some(mut cgroup) = maybe_cgroup else {
        return 0;
    };

    tokio::task::spawn_blocking(move || {
        let _ = cgroup.kill_and_verify(Duration::from_millis(500));
        cgroup.live_pids().len()
    })
    .await
    .unwrap_or(0)
}

async fn pump_async_stream<R: AsyncRead + Unpin>(
    mut reader: R,
    attempt_id: String,
    stream: &str,
    redactor: SecretRedactor,
    tx: Option<mpsc::UnboundedSender<StreamEvent>>,
) {
    let mut stream_redactor = StreamingRedactor::new(redactor);
    let mut buf = [0u8; 4096];
    loop {
        match reader.read(&mut buf).await {
            Ok(0) | Err(_) => break,
            Ok(n) => {
                let text = String::from_utf8_lossy(&buf[..n]);
                if let Some(scrubbed) = stream_redactor.push_chunk(&text)
                    && let Some(sender) = &tx
                {
                    let _ = sender.send(StreamEvent::Output(AttemptOutputEvent {
                        attempt_id: attempt_id.clone(),
                        stream: stream.to_owned(),
                        data: scrubbed,
                    }));
                }
            }
        }
    }
    if let Some(tail) = stream_redactor.finish()
        && let Some(sender) = tx
    {
        let _ = sender.send(StreamEvent::Output(AttemptOutputEvent {
            attempt_id,
            stream: stream.to_owned(),
            data: tail,
        }));
    }
}

#[allow(clippy::too_many_arguments)]
async fn spawn_pty_attempt(
    params: RunSandboxedParams,
    program: String,
    args: Vec<String>,
    env: std::collections::BTreeMap<String, String>,
    cwd: std::path::PathBuf,
    backend: CgroupBackend,
    unit_name: String,
    redactor: SecretRedactor,
    registry: AttemptRegistry,
    events_tx: Option<mpsc::UnboundedSender<StreamEvent>>,
) -> Result<SpawnedAttempt> {
    let pty_system = native_pty_system();
    let pair = pty_system.openpty(PtySize {
        rows: params.pty_rows,
        cols: params.pty_cols,
        pixel_width: 0,
        pixel_height: 0,
    })?;

    let (launch_prog, launch_args) = match backend {
        CgroupBackend::SystemdUser => wrap_with_systemd_scope(&unit_name, &program, &args),
        CgroupBackend::DirectCgroupV2 | CgroupBackend::ProcessGroupFallback => (program, args),
    };

    let mut cmd = CommandBuilder::new(&launch_prog);
    cmd.args(&launch_args);
    cmd.cwd(&cwd);
    cmd.env_clear();
    for (k, v) in &env {
        cmd.env(k, v);
    }
    if backend == CgroupBackend::SystemdUser {
        for var in ["DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"] {
            if let Some(val) = std::env::var_os(var) {
                cmd.env(var, val);
            }
        }
    }

    let mut child = pair.slave.spawn_command(cmd)?;
    drop(pair.slave);

    let pid = child.process_id().unwrap_or(0);
    let cgroup_dir = match backend {
        CgroupBackend::DirectCgroupV2 if pid > 0 => {
            let dir = create_direct_cgroup_dir(&unit_name)?;
            attach_pid_to_cgroup(&dir, pid)?;
            Some(dir)
        }
        CgroupBackend::SystemdUser => resolve_systemd_cgroup_dir(&unit_name),
        _ => None,
    };

    let mut reader = pair.master.try_clone_reader()?;
    let writer = Arc::new(std::sync::Mutex::new(pair.master.take_writer()?));

    {
        let mut guard = registry.lock().await;
        guard.insert(
            params.attempt_id.clone(),
            RunningAttempt {
                cgroup: AttemptCgroup {
                    attempt_id: params.attempt_id.clone(),
                    unit_name: unit_name.clone(),
                    backend,
                    cgroup_dir,
                    root_pid: (pid > 0).then_some(pid),
                },
                pty_writer: Some(writer),
                _pty_master: Some(pair.master),
                finished: false,
                exit_code: None,
            },
        );
    }

    let attempt_id = params.attempt_id.clone();
    let tx_clone = events_tx.clone();
    let reader_id = attempt_id.clone();

    let read_handle = tokio::task::spawn_blocking(move || {
        let mut stream_redactor = StreamingRedactor::new(redactor);
        let mut buf = [0u8; 4096];
        loop {
            match reader.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    let text = String::from_utf8_lossy(&buf[..n]);
                    if let Some(scrubbed) = stream_redactor.push_chunk(&text)
                        && let Some(sender) = &tx_clone
                    {
                        let _ = sender.send(StreamEvent::Output(AttemptOutputEvent {
                            attempt_id: reader_id.clone(),
                            stream: "pty".to_owned(),
                            data: scrubbed,
                        }));
                    }
                }
            }
        }
        if let Some(tail) = stream_redactor.finish()
            && let Some(sender) = tx_clone
        {
            let _ = sender.send(StreamEvent::Output(AttemptOutputEvent {
                attempt_id: reader_id,
                stream: "pty".to_owned(),
                data: tail,
            }));
        }
    });

    let join = tokio::spawn(async move {
        let exit_status = tokio::task::spawn_blocking(move || child.wait())
            .await
            .ok()
            .and_then(|r| r.ok());
        let _ = read_handle.await;
        let exit_code = exit_status.map(|s| s.exit_code() as i32);
        let surviving_pids = finalize_attempt(&registry, &attempt_id, exit_code).await;

        if let Some(tx) = events_tx {
            let _ = tx.send(StreamEvent::Exited(AttemptExitedEvent {
                attempt_id,
                exit_code,
                killed: false,
                surviving_pids,
            }));
        }
        exit_code
    });

    Ok(SpawnedAttempt {
        pid,
        unit_name,
        backend,
        join,
    })
}
