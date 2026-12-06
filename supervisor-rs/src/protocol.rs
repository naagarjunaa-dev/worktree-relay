use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::path::PathBuf;

pub const JSONRPC_VERSION: &str = "2.0";

#[derive(Debug, Clone, Deserialize)]
pub struct RpcRequest {
    pub jsonrpc: String,
    #[serde(default)]
    pub id: Option<Value>,
    pub method: String,
    #[serde(default)]
    pub params: Value,
}

#[derive(Debug, Clone, Serialize)]
pub struct RpcResponse {
    pub jsonrpc: &'static str,
    pub id: Value,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<RpcError>,
}

impl RpcResponse {
    pub fn ok(id: Value, result: Value) -> Self {
        Self {
            jsonrpc: JSONRPC_VERSION,
            id,
            result: Some(result),
            error: None,
        }
    }

    pub fn err(id: Value, code: i32, message: impl Into<String>) -> Self {
        Self {
            jsonrpc: JSONRPC_VERSION,
            id,
            result: None,
            error: Some(RpcError {
                code,
                message: message.into(),
                data: None,
            }),
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct RpcNotification {
    pub jsonrpc: &'static str,
    pub method: String,
    pub params: Value,
}

impl RpcNotification {
    pub fn new(method: impl Into<String>, params: Value) -> Self {
        Self {
            jsonrpc: JSONRPC_VERSION,
            method: method.into(),
            params,
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct RpcError {
    pub code: i32,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub data: Option<Value>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum NetworkMode {
    LocalOnly,
    Standard,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CliAuthProfile {
    Antigravity,
    Claude,
    Codex,
    CommandCode,
    Gemini,
}

#[derive(Debug, Clone, Deserialize)]
pub struct RunSandboxedParams {
    pub attempt_id: String,
    pub worktree_path: PathBuf,
    pub network_mode: NetworkMode,
    #[serde(default)]
    pub read_only: bool,
    pub cmd: Vec<String>,
    #[serde(default)]
    pub env: BTreeMap<String, String>,
    #[serde(default)]
    pub use_pty: bool,
    #[serde(default = "default_pty_cols")]
    pub pty_cols: u16,
    #[serde(default = "default_pty_rows")]
    pub pty_rows: u16,
    #[serde(default)]
    pub secret_values: Vec<String>,
    #[serde(default = "default_true")]
    pub stream_output: bool,
    #[serde(default)]
    pub wait: bool,
    #[serde(default)]
    pub use_bwrap: Option<bool>,
    #[serde(default)]
    pub cli_auth_profile: Option<CliAuthProfile>,
}

fn default_pty_cols() -> u16 {
    120
}

fn default_pty_rows() -> u16 {
    40
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RunSandboxedResult {
    pub attempt_id: String,
    pub cgroup_name: String,
    pub cgroup_mode: String,
    pub pid: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub exit_code: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub output: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct KillCgroupParams {
    pub attempt_id: String,
    #[serde(default = "default_kill_timeout_ms")]
    pub timeout_ms: u64,
}

fn default_kill_timeout_ms() -> u64 {
    3000
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct KillCgroupResult {
    pub attempt_id: String,
    pub cgroup_name: String,
    pub killed: bool,
    pub surviving_pids: Vec<u32>,
    pub method: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct CgroupStatusParams {
    pub attempt_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CgroupStatusResult {
    pub attempt_id: String,
    pub cgroup_name: String,
    pub running: bool,
    pub pids: Vec<u32>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct WritePtyParams {
    pub attempt_id: String,
    pub data: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PingResult {
    pub service: &'static str,
    pub version: &'static str,
    pub bwrap_available: bool,
    pub cgroup_v2_available: bool,
    pub systemd_user_available: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AttemptOutputEvent {
    pub attempt_id: String,
    pub stream: String,
    pub data: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AttemptExitedEvent {
    pub attempt_id: String,
    pub exit_code: Option<i32>,
    pub killed: bool,
    pub surviving_pids: usize,
}
