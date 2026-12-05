use crate::protocol::{NetworkMode, RunSandboxedParams};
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
    let mut env = BTreeMap::new();
    env.insert("PATH".to_owned(), SANDBOX_PATH.to_owned());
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
        "--".to_owned(),
    ]);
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
}
