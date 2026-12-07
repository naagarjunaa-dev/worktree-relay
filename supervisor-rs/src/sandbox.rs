use crate::protocol::{CliAuthProfile, NetworkMode, RunSandboxedParams};
use anyhow::{Context, Result, bail};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

const BLOCKED_ENV_KEYS: &[&str] = &[
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "GH_TOKEN",
    "GITHUB_TOKEN",
];

const SANDBOX_PATH: &str = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin";
const SANDBOX_HOME: &str = "/home/sandbox";
const SANDBOX_WORKDIR: &str = "/worktree";

#[derive(Debug, Clone)]
pub struct SandboxCommand {
    pub program: String,
    pub args: Vec<String>,
    pub env: BTreeMap<String, String>,
    pub cwd: PathBuf,
}

pub fn validate_attempt_id(attempt_id: &str) -> Result<()> {
    if attempt_id.is_empty() || attempt_id.len() > 64 {
        bail!("attempt_id must be between 1 and 64 characters");
    }
    if !attempt_id
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        bail!("attempt_id must contain only ASCII alphanumeric characters, '-' or '_'");
    }
    Ok(())
}

pub fn bwrap_available() -> bool {
    Path::new("/usr/bin/bwrap").exists() || which_in_path("bwrap").is_some()
}

fn which_in_path(bin: &str) -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    std::env::split_paths(&path_var)
        .map(|dir| dir.join(bin))
        .find(|candidate| candidate.is_file())
}

pub fn sanitize_env(requested: &BTreeMap<String, String>) -> BTreeMap<String, String> {
    let mut path_parts = vec![SANDBOX_PATH.to_owned()];
    if let Some(node_bin) = active_node_bin_dir() {
        let s = node_bin.to_string_lossy().into_owned();
        if !path_parts[0].split(':').any(|p| p == s) {
            path_parts.insert(0, s);
        }
    }

    let mut env = BTreeMap::new();
    env.insert("PATH".to_owned(), path_parts.join(":"));
    env.insert("HOME".to_owned(), SANDBOX_HOME.to_owned());
    env.insert("TERM".to_owned(), "xterm-256color".to_owned());
    env.insert("LANG".to_owned(), "C.UTF-8".to_owned());

    for (key, value) in requested {
        let upper = key.to_ascii_uppercase();
        if BLOCKED_ENV_KEYS.contains(&upper.as_str()) {
            continue;
        }
        env.insert(key.clone(), value.clone());
    }
    env
}

fn host_home_dir() -> Option<PathBuf> {
    std::env::var_os("HOME").map(PathBuf::from)
}

fn active_node_bin_dir() -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    std::env::split_paths(&path_var).find(|dir| dir.join("node").is_file())
}

fn scoped_auth_binds(profile: CliAuthProfile, host_home: &Path) -> Vec<(PathBuf, String, bool)> {
    // (host_src, sandbox_dst, read_only)
    match profile {
        CliAuthProfile::Gemini => vec![(
            host_home.join(".gemini"),
            format!("{SANDBOX_HOME}/.gemini"),
            false,
        )],
        CliAuthProfile::Claude => vec![
            (
                host_home.join(".claude"),
                format!("{SANDBOX_HOME}/.claude"),
                false,
            ),
            (
                host_home.join(".claude.json"),
                format!("{SANDBOX_HOME}/.claude.json"),
                false,
            ),
        ],
        CliAuthProfile::Codex => vec![(
            host_home.join(".codex"),
            format!("{SANDBOX_HOME}/.codex"),
            false,
        )],
        CliAuthProfile::CommandCode => vec![(
            host_home.join(".commandcode"),
            format!("{SANDBOX_HOME}/.commandcode"),
            false,
        )],
        CliAuthProfile::Antigravity => vec![
            (
                host_home.join(".gemini/antigravity"),
                format!("{SANDBOX_HOME}/.gemini/antigravity"),
                false,
            ),
            (
                host_home.join(".gemini/antigravity-cli"),
                format!("{SANDBOX_HOME}/.gemini/antigravity-cli"),
                false,
            ),
        ],
    }
}

pub fn build_sandbox_command(params: &RunSandboxedParams) -> Result<SandboxCommand> {
    validate_attempt_id(&params.attempt_id)?;
    if params.cmd.is_empty() {
        bail!("cmd cannot be empty");
    }
    if !params.worktree_path.is_dir() {
        bail!(
            "worktree_path does not exist or is not a directory: {}",
            params.worktree_path.display()
        );
    }

    let worktree = params
        .worktree_path
        .canonicalize()
        .with_context(|| format!("canonicalize {}", params.worktree_path.display()))?;
    let env = sanitize_env(&params.env);
    let use_bwrap = params.use_bwrap.unwrap_or(true);

    if !use_bwrap {
        let mut iter = params.cmd.iter();
        let program = iter.next().context("missing command program")?.clone();
        let args = iter.cloned().collect();
        return Ok(SandboxCommand {
            program,
            args,
            env,
            cwd: worktree,
        });
    }

    let mut args = Vec::new();
    for ro_dir in [
        "/usr",
        "/bin",
        "/lib",
        "/lib64",
        "/opt",
        "/etc/ssl",
        "/etc/alternatives",
        "/etc/ld.so.cache",
    ] {
        if Path::new(ro_dir).exists() {
            args.push("--ro-bind".to_owned());
            args.push(ro_dir.to_owned());
            args.push(ro_dir.to_owned());
        }
    }

    if let Some(node_bin) = active_node_bin_dir()
        && let Some(node_root) = node_bin.parent()
        && node_root.starts_with(host_home_dir().unwrap_or_default())
    {
        let root_str = node_root.to_string_lossy().into_owned();
        args.push("--ro-bind".to_owned());
        args.push(root_str.clone());
        args.push(root_str);
    }

    if params.network_mode == NetworkMode::Standard {
        for net_file in ["/etc/resolv.conf", "/etc/hosts"] {
            if Path::new(net_file).exists() {
                args.push("--ro-bind".to_owned());
                args.push(net_file.to_owned());
                args.push(net_file.to_owned());
            }
        }
    } else {
        args.push("--unshare-net".to_owned());
    }

    args.push(if params.read_only {
        "--ro-bind".to_owned()
    } else {
        "--bind".to_owned()
    });
    args.push(worktree.to_string_lossy().into_owned());
    args.push(SANDBOX_WORKDIR.to_owned());

    args.extend([
        "--proc".to_owned(),
        "/proc".to_owned(),
        "--dev".to_owned(),
        "/dev".to_owned(),
        "--tmpfs".to_owned(),
        SANDBOX_HOME.to_owned(),
        "--tmpfs".to_owned(),
        "/tmp".to_owned(),
        "--chdir".to_owned(),
        SANDBOX_WORKDIR.to_owned(),
        "--unshare-pid".to_owned(),
        "--die-with-parent".to_owned(),
        "--clearenv".to_owned(),
    ]);

    for (key, value) in &env {
        args.push("--setenv".to_owned());
        args.push(key.clone());
        args.push(value.clone());
    }

    if let Some(profile) = params.cli_auth_profile
        && let Some(home) = host_home_dir()
    {
        for (src, dst, ro) in scoped_auth_binds(profile, &home) {
            if src.exists() {
                args.push(if ro { "--ro-bind" } else { "--bind" }.to_owned());
                args.push(src.to_string_lossy().into_owned());
                args.push(dst);
            }
        }
    }

    args.push("--".to_owned());
    args.extend(params.cmd.iter().cloned());

    Ok(SandboxCommand {
        program: "bwrap".to_owned(),
        args,
        env,
        cwd: worktree,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitize_env_strips_provider_keys() {
        let mut requested = BTreeMap::new();
        requested.insert("ANTHROPIC_API_KEY".to_owned(), "sk-ant-123".to_owned());
        requested.insert("GEMINI_API_KEY".to_owned(), "AIza123".to_owned());
        requested.insert("OPENAI_API_KEY".to_owned(), "sk-123".to_owned());
        requested.insert(
            "ANTHROPIC_BASE_URL".to_owned(),
            "http://127.0.0.1:19000".to_owned(),
        );

        let sanitized = sanitize_env(&requested);
        assert!(!sanitized.contains_key("ANTHROPIC_API_KEY"));
        assert!(!sanitized.contains_key("GEMINI_API_KEY"));
        assert!(!sanitized.contains_key("OPENAI_API_KEY"));
        assert_eq!(
            sanitized.get("ANTHROPIC_BASE_URL").map(String::as_str),
            Some("http://127.0.0.1:19000")
        );
        assert_eq!(sanitized.get("HOME").map(String::as_str), Some(SANDBOX_HOME));
    }

    #[test]
    fn build_sandbox_command_enforces_local_only_and_read_only() {
        let tmp = std::env::temp_dir().join("wr-sandbox-unit-test");
        std::fs::create_dir_all(&tmp).expect("create temp dir");
        let params = RunSandboxedParams {
            attempt_id: "att_01".to_owned(),
            worktree_path: tmp.clone(),
            network_mode: NetworkMode::LocalOnly,
            read_only: true,
            cmd: vec!["echo".to_owned(), "ok".to_owned()],
            env: BTreeMap::new(),
            use_pty: false,
            pty_cols: 120,
            pty_rows: 40,
            secret_values: vec![],
            stream_output: false,
            wait: true,
            use_bwrap: Some(true),
            cli_auth_profile: None,
        };

        let built = build_sandbox_command(&params).expect("build sandbox command");
        assert_eq!(built.program, "bwrap");
        assert!(built.args.contains(&"--unshare-net".to_owned()));
        assert!(built.args.contains(&"--unshare-pid".to_owned()));
        assert!(built.args.contains(&"--die-with-parent".to_owned()));
        let canonical = tmp.canonicalize().expect("canonicalize tmp");
        let worktree_pair = built
            .args
            .windows(3)
            .any(|w| w[0] == "--ro-bind" && w[1] == canonical.to_string_lossy() && w[2] == "/worktree");
        assert!(worktree_pair);
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn rejects_invalid_attempt_ids() {
        assert!(validate_attempt_id("").is_err());
        assert!(validate_attempt_id("../escape").is_err());
        assert!(validate_attempt_id("att-123_ok").is_ok());
    }

    #[test]
    fn scoped_auth_binds_only_requested_provider_dir() {
        let fake_home = Path::new("/tmp/fake-home-wr");
        let gemini_binds = scoped_auth_binds(CliAuthProfile::Gemini, fake_home);
        assert_eq!(gemini_binds.len(), 1);
        assert_eq!(gemini_binds[0].1, "/home/sandbox/.gemini");

        let claude_binds = scoped_auth_binds(CliAuthProfile::Claude, fake_home);
        assert!(claude_binds.iter().any(|(_, dst, _)| dst == "/home/sandbox/.claude"));
        assert!(!claude_binds.iter().any(|(_, dst, _)| dst.contains(".ssh") || dst.contains(".gemini")));
    }
}
