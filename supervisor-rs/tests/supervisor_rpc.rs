use serde_json::{Value, json};
use std::path::PathBuf;
use std::time::Duration;
use supervisor_rs::pty::new_registry;
use supervisor_rs::server::handle_connection;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{UnixListener, UnixStream};

struct TestServer {
    sock_path: PathBuf,
    work_dir: PathBuf,
    _task: tokio::task::JoinHandle<()>,
}

impl Drop for TestServer {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.sock_path);
        let _ = std::fs::remove_dir_all(&self.work_dir);
    }
}

async fn start_test_server(name: &str) -> TestServer {
    let base = std::env::temp_dir().join(format!(
        "wr-test-{name}-{}",
        std::process::id()
    ));
    let _ = std::fs::remove_dir_all(&base);
    std::fs::create_dir_all(&base).expect("create test work_dir");
    let sock_path = base.join("supervisor.sock");
    let listener = UnixListener::bind(&sock_path).expect("bind test socket");
    let registry = new_registry();

    let task = tokio::spawn(async move {
        while let Ok((stream, _)) = listener.accept().await {
            let reg = registry.clone();
            tokio::spawn(async move {
                let _ = handle_connection(stream, reg).await;
            });
        }
    });

    TestServer {
        sock_path,
        work_dir: base,
        _task: task,
    }
}

async fn rpc_call(
    writer: &mut tokio::net::unix::OwnedWriteHalf,
    lines: &mut tokio::io::Lines<BufReader<tokio::net::unix::OwnedReadHalf>>,
    id: u64,
    method: &str,
    params: Value,
) -> (Value, Vec<Value>) {
    let req = json!({
        "jsonrpc": "2.0",
        "id": id,
        "method": method,
        "params": params,
    });
    writer
        .write_all(format!("{req}\n").as_bytes())
        .await
        .expect("write rpc request");
    writer.flush().await.expect("flush rpc request");

    let mut notifications = Vec::new();
    loop {
        let line = lines
            .next_line()
            .await
            .expect("read rpc line")
            .expect("unexpected EOF");
        let msg: Value = serde_json::from_str(&line).expect("parse rpc json");
        if msg.get("id").is_some() {
            return (msg, notifications);
        }
        notifications.push(msg);
    }
}

#[tokio::test]
async fn ping_and_redacted_run_over_unix_socket() {
    let srv = start_test_server("ping-redact").await;
    let stream = UnixStream::connect(&srv.sock_path)
        .await
        .expect("connect to unix socket");
    let (reader, mut writer) = stream.into_split();
    let mut lines = BufReader::new(reader).lines();

    let (ping_resp, _) = rpc_call(&mut writer, &mut lines, 1, "ping", json!({})).await;
    assert_eq!(ping_resp["result"]["service"], "supervisor-rs");

    let (run_resp, notifications) = rpc_call(
        &mut writer,
        &mut lines,
        2,
        "run_sandboxed",
        json!({
            "attempt_id": "test_redact_1",
            "worktree_path": srv.work_dir,
            "network_mode": "local_only",
            "read_only": false,
            "cmd": ["sh", "-c", "echo secret=top-secret-token-999 && echo sk-proj-abcdef1234567890abcdef"],
            "env": {
                "ANTHROPIC_API_KEY": "should-never-appear",
                "SAFE_PROXY_URL": "http://127.0.0.1:19001"
            },
            "secret_values": ["top-secret-token-999"],
            "stream_output": true,
            "wait": true,
            "use_bwrap": false
        }),
    )
    .await;

    assert_eq!(run_resp["result"]["exit_code"], 0);
    let output = run_resp["result"]["output"].as_str().expect("output string");
    assert!(!output.contains("top-secret-token-999"));
    assert!(!output.contains("sk-proj-abcdef1234567890abcdef"));
    assert!(output.contains("[REDACTED]"));
    assert!(
        notifications
            .iter()
            .any(|n| n["method"] == "attempt.exited" && n["params"]["exit_code"] == 0)
    );
}

#[tokio::test]
async fn kill_cgroup_terminates_nested_children_with_zero_survivors() {
    let srv = start_test_server("nested-kill").await;
    let pid_file = srv.work_dir.join("child_pids.txt");

    let stream = UnixStream::connect(&srv.sock_path)
        .await
        .expect("connect to unix socket");
    let (reader, mut writer) = stream.into_split();
    let mut lines = BufReader::new(reader).lines();

    let script = format!(
        "sleep 60 & echo $! >> '{0}'; sleep 60 & echo $! >> '{0}'; wait",
        pid_file.display()
    );

    let (spawn_resp, _) = rpc_call(
        &mut writer,
        &mut lines,
        1,
        "run_sandboxed",
        json!({
            "attempt_id": "test_nested_kill",
            "worktree_path": srv.work_dir,
            "network_mode": "local_only",
            "read_only": false,
            "cmd": ["sh", "-c", script],
            "stream_output": false,
            "wait": false,
            "use_bwrap": false
        }),
    )
    .await;
    assert!(spawn_resp["error"].is_null(), "unexpected error: {spawn_resp}");

    // Wait briefly until both background child PIDs are recorded.
    let mut child_pids = Vec::new();
    for _ in 0..40 {
        if let Ok(text) = std::fs::read_to_string(&pid_file) {
            child_pids = text
                .lines()
                .filter_map(|l| l.trim().parse::<u32>().ok())
                .collect();
            if child_pids.len() >= 2 {
                break;
            }
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    assert_eq!(child_pids.len(), 2, "expected 2 spawned child PIDs");

    let (kill_resp, _) = rpc_call(
        &mut writer,
        &mut lines,
        2,
        "kill_cgroup",
        json!({
            "attempt_id": "test_nested_kill",
            "timeout_ms": 3000
        }),
    )
    .await;

    assert_eq!(
        kill_resp["result"]["killed"], true,
        "kill_cgroup failed: {kill_resp}"
    );
    assert_eq!(
        kill_resp["result"]["surviving_pids"].as_array().map(Vec::len),
        Some(0)
    );

    let (status_resp, _) = rpc_call(
        &mut writer,
        &mut lines,
        3,
        "cgroup_status",
        json!({ "attempt_id": "test_nested_kill" }),
    )
    .await;
    assert_eq!(status_resp["result"]["running"], false);

    // Independently verify no recorded child PID remains alive (and none became a zombie/survivor).
    for pid in child_pids {
        let proc_dir = PathBuf::from(format!("/proc/{pid}"));
        let alive_non_zombie = if proc_dir.exists() {
            std::fs::read_to_string(proc_dir.join("stat"))
                .map(|s| !s.contains(") Z "))
                .unwrap_or(false)
        } else {
            false
        };
        assert!(!alive_non_zombie, "child pid {pid} survived kill_cgroup");
    }
}

#[tokio::test]
async fn pty_interactive_session_and_write_pty() {
    let srv = start_test_server("pty-io").await;
    let stream = UnixStream::connect(&srv.sock_path)
        .await
        .expect("connect to unix socket");
    let (reader, mut writer) = stream.into_split();
    let mut lines = BufReader::new(reader).lines();

    let (spawn_resp, _) = rpc_call(
        &mut writer,
        &mut lines,
        1,
        "run_sandboxed",
        json!({
            "attempt_id": "test_pty_1",
            "worktree_path": srv.work_dir,
            "network_mode": "local_only",
            "read_only": false,
            "cmd": ["sh", "-c", "read line && echo \"GOT:$line\""],
            "use_pty": true,
            "stream_output": true,
            "wait": false,
            "use_bwrap": false
        }),
    )
    .await;
    assert!(spawn_resp["error"].is_null(), "unexpected error: {spawn_resp}");

    let (write_resp, _) = rpc_call(
        &mut writer,
        &mut lines,
        2,
        "write_pty",
        json!({
            "attempt_id": "test_pty_1",
            "data": "hello-relay\n"
        }),
    )
    .await;
    assert!(write_resp["result"]["bytes_written"].as_u64().unwrap_or(0) > 0);

    let mut saw_echo = false;
    let mut saw_exit = false;
    for _ in 0..20 {
        let line = tokio::time::timeout(Duration::from_secs(3), lines.next_line())
            .await
            .expect("timeout waiting for pty event")
            .expect("read line")
            .expect("eof");
        let msg: Value = serde_json::from_str(&line).expect("json");
        if msg["method"] == "attempt.output"
            && msg["params"]["data"]
                .as_str()
                .is_some_and(|d| d.contains("GOT:hello-relay"))
        {
            saw_echo = true;
        }
        if msg["method"] == "attempt.exited" {
            saw_exit = true;
            break;
        }
    }
    assert!(saw_echo, "expected echoed PTY output");
    assert!(saw_exit, "expected attempt.exited notification");
}
