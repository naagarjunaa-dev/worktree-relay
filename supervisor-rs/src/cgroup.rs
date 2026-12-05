use anyhow::{Context, Result};
use nix::sys::signal::{Signal, kill, killpg};
use nix::unistd::Pid;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CgroupBackend {
    SystemdUser,
    DirectCgroupV2,
    ProcessGroupFallback,
}

impl CgroupBackend {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::SystemdUser => "systemd_cgroup_v2",
            Self::DirectCgroupV2 => "direct_cgroup_v2",
            Self::ProcessGroupFallback => "process_group_fallback",
        }
    }
}

#[derive(Debug, Clone)]
pub struct AttemptCgroup {
    pub attempt_id: String,
    pub unit_name: String,
    pub backend: CgroupBackend,
    pub cgroup_dir: Option<PathBuf>,
    pub root_pid: Option<u32>,
}

pub fn cgroup_v2_mounted() -> bool {
    Path::new("/sys/fs/cgroup/cgroup.controllers").exists()
}

pub fn systemd_user_available() -> bool {
    Command::new("systemd-run")
        .args(["--user", "--scope", "--quiet", "true"])
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

pub fn unit_name_for_attempt(attempt_id: &str) -> String {
    format!("worktree-relay-attempt-{attempt_id}.scope")
}

pub fn detect_backend() -> CgroupBackend {
    if let Ok(root) = std::env::var("WORKTREE_RELAY_CGROUP_ROOT")
        && Path::new(&root).join("cgroup.procs").exists()
    {
        return CgroupBackend::DirectCgroupV2;
    }
    if cgroup_v2_mounted() && systemd_user_available() {
        return CgroupBackend::SystemdUser;
    }
    CgroupBackend::ProcessGroupFallback
}

pub fn wrap_with_systemd_scope(
    unit_name: &str,
    program: &str,
    args: &[String],
) -> (String, Vec<String>) {
    let mut wrapped = vec![
        "--user".to_owned(),
        "--scope".to_owned(),
        format!("--unit={unit_name}"),
        "--collect".to_owned(),
        "--quiet".to_owned(),
        "--".to_owned(),
        program.to_owned(),
    ];
    wrapped.extend(args.iter().cloned());
    ("systemd-run".to_owned(), wrapped)
}

pub fn resolve_systemd_cgroup_dir(unit_name: &str) -> Option<PathBuf> {
    let output = Command::new("systemctl")
        .args(["--user", "show", "-p", "ControlGroup", "--value", unit_name])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let rel = String::from_utf8_lossy(&output.stdout).trim().to_owned();
    if rel.is_empty() || rel == "/" {
        return None;
    }
    let path = PathBuf::from("/sys/fs/cgroup").join(rel.trim_start_matches('/'));
    path.exists().then_some(path)
}

pub fn create_direct_cgroup_dir(unit_name: &str) -> Result<PathBuf> {
    let root = std::env::var("WORKTREE_RELAY_CGROUP_ROOT")
        .context("WORKTREE_RELAY_CGROUP_ROOT must be set for direct cgroup mode")?;
    let dir = PathBuf::from(root).join(unit_name);
    fs::create_dir_all(&dir).with_context(|| format!("create cgroup {}", dir.display()))?;
    Ok(dir)
}

pub fn attach_pid_to_cgroup(cgroup_dir: &Path, pid: u32) -> Result<()> {
    let procs = cgroup_dir.join("cgroup.procs");
    fs::write(&procs, format!("{pid}\n"))
        .with_context(|| format!("write pid {pid} to {}", procs.display()))
}

fn is_live_process(pid: u32) -> bool {
    let stat_path = format!("/proc/{pid}/stat");
    let Ok(stat) = fs::read_to_string(stat_path) else {
        return false;
    };
    let Some(after_comm) = stat.rsplit_once(") ").map(|(_, rest)| rest) else {
        return false;
    };
    !matches!(after_comm.split_whitespace().next(), Some("Z" | "X"))
}

pub fn read_cgroup_pids(cgroup_dir: &Path) -> Vec<u32> {
    let procs = cgroup_dir.join("cgroup.procs");
    let Ok(contents) = fs::read_to_string(procs) else {
        return Vec::new();
    };
    contents
        .lines()
        .filter_map(|line| line.trim().parse::<u32>().ok())
        .filter(|&pid| is_live_process(pid))
        .collect()
}

/// Reads live descendant PIDs when operating in process-group fallback mode.
pub fn read_process_group_pids(pgid: u32) -> Vec<u32> {
    let Ok(entries) = fs::read_dir("/proc") else {
        return Vec::new();
    };
    let mut pids = Vec::new();
    for entry in entries.flatten() {
        let Some(name) = entry.file_name().to_str().map(str::to_owned) else {
            continue;
        };
        let Ok(pid) = name.parse::<u32>() else {
            continue;
        };
        let stat_path = entry.path().join("stat");
        let Ok(stat) = fs::read_to_string(stat_path) else {
            continue;
        };
        if let Some(after_comm) = stat.rsplit_once(") ").map(|(_, rest)| rest) {
            // /proc/<pid>/stat after "(comm) ": state(0) ppid(1) pgrp(2)
            let mut fields = after_comm.split_whitespace();
            let state = fields.next();
            if matches!(state, Some("Z" | "X")) {
                continue;
            }
            let _ppid = fields.next();
            if let Some(proc_pgid) = fields.next().and_then(|s| s.parse::<u32>().ok())
                && proc_pgid == pgid
            {
                pids.push(pid);
            }
        }
    }
    pids.sort_unstable();
    pids
}

impl AttemptCgroup {
    pub fn live_pids(&self) -> Vec<u32> {
        if let Some(dir) = &self.cgroup_dir {
            return read_cgroup_pids(dir);
        }
        if self.backend == CgroupBackend::SystemdUser
            && let Some(dir) = resolve_systemd_cgroup_dir(&self.unit_name)
        {
            return read_cgroup_pids(&dir);
        }
        if let Some(pid) = self.root_pid {
            return read_process_group_pids(pid);
        }
        Vec::new()
    }

    pub fn kill_and_verify(&mut self, timeout: Duration) -> Result<(bool, Vec<u32>, &'static str)> {
        if self.cgroup_dir.is_none() && self.backend == CgroupBackend::SystemdUser {
            self.cgroup_dir = resolve_systemd_cgroup_dir(&self.unit_name);
        }

        let mut method = "cgroup.kill";
        if let Some(dir) = &self.cgroup_dir {
            let kill_file = dir.join("cgroup.kill");
            if fs::write(&kill_file, "1\n").is_err() {
                method = "cgroup_procs_sigkill";
                for pid in read_cgroup_pids(dir) {
                    let _ = kill(Pid::from_raw(pid as i32), Signal::SIGKILL);
                }
            }
        } else if self.backend == CgroupBackend::SystemdUser {
            method = "systemctl_kill";
            let _ = Command::new("systemctl")
                .args(["--user", "kill", "--signal=KILL", &self.unit_name])
                .status();
            if let Some(pid) = self.root_pid {
                let _ = killpg(Pid::from_raw(pid as i32), Signal::SIGKILL);
            }
        } else if let Some(pid) = self.root_pid {
            method = "process_group_sigkill";
            let _ = killpg(Pid::from_raw(pid as i32), Signal::SIGKILL);
            for child_pid in read_process_group_pids(pid) {
                let _ = kill(Pid::from_raw(child_pid as i32), Signal::SIGKILL);
            }
        }

        let deadline = Instant::now() + timeout;
        loop {
            let remaining = self.live_pids();
            if remaining.is_empty() {
                if let Some(dir) = &self.cgroup_dir
                    && self.backend == CgroupBackend::DirectCgroupV2
                {
                    let _ = fs::remove_dir(dir);
                }
                return Ok((true, Vec::new(), method));
            }
            if Instant::now() >= deadline {
                return Ok((false, remaining, method));
            }
            for pid in remaining {
                let _ = kill(Pid::from_raw(pid as i32), Signal::SIGKILL);
            }
            std::thread::sleep(Duration::from_millis(20));
        }
    }
}
