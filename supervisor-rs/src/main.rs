use anyhow::Result;
use std::os::unix::fs::MetadataExt;
use std::path::PathBuf;
use supervisor_rs::server::run_server;

fn current_uid() -> u32 {
    std::fs::metadata("/proc/self")
        .map(|m| m.uid())
        .unwrap_or(1000)
}

fn default_socket_path() -> PathBuf {
    if let Ok(explicit) = std::env::var("WORKTREE_RELAY_SOCK") {
        return PathBuf::from(explicit);
    }
    if let Ok(xdg_runtime) = std::env::var("XDG_RUNTIME_DIR")
        && !xdg_runtime.is_empty()
    {
        return PathBuf::from(xdg_runtime).join("worktree-relay.sock");
    }
    let uid = current_uid();
    let run_dir = PathBuf::from(format!("/run/user/{uid}"));
    if run_dir.is_dir() {
        run_dir.join("worktree-relay.sock")
    } else {
        PathBuf::from(format!("/tmp/worktree-relay-{uid}.sock"))
    }
}

fn parse_socket_arg() -> PathBuf {
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        if arg == "--socket"
            && let Some(path) = args.next()
        {
            return PathBuf::from(path);
        }
    }
    default_socket_path()
}

#[tokio::main]
async fn main() -> Result<()> {
    let sock_path = parse_socket_arg();
    run_server(&sock_path).await
}
