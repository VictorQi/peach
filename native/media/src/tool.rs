//! 单次媒体调用只持有一个直接子进程。Python 同时持有整棵任务进程树。
use std::fs::File;
use std::io::{self, Seek};
use std::path::Path;
use std::process::{ExitStatus, Stdio};
use std::time::Duration;

use tokio::process::Command;
use tokio::runtime::Runtime;

pub struct Tool<'a> {
    pub path: &'a Path,
    pub source: File,
    pub runtime: Runtime,
    pub meter: bool,
}

pub struct Output {
    pub status: ExitStatus,
    pub data: Vec<u8>,
    pub log: String,
}

impl Tool<'_> {
    pub fn command(&self) -> Command {
        let mut cmd = Command::new(self.path);
        cmd.env_remove("FFREPORT").args([
            "-hide_banner",
            "-v",
            if self.meter { "verbose" } else { "error" },
        ]);
        #[cfg(windows)]
        cmd.creation_flags(0x08000000);
        cmd
    }

    pub fn input(&mut self) -> io::Result<Command> {
        self.source.rewind()?;
        let mut cmd = self.command();
        cmd.stdin(Stdio::from(self.source.try_clone()?)).args([
            "-protocol_whitelist",
            "fd",
            "-rw_timeout",
            "8000000",
        ]);
        Ok(cmd)
    }

    pub fn invoke(&self, cmd: &mut Command, budget: Duration, limit: u64) -> io::Result<Output> {
        cmd.stdout(Stdio::piped());
        let output = self
            .runtime
            .block_on(peach_process::run(
                cmd,
                budget,
                limit,
                std::future::pending::<()>(),
            ))?
            .ok_or(io::ErrorKind::Interrupted)?;
        Ok(Output {
            status: output.status,
            data: output.stdout,
            log: String::from_utf8_lossy(&output.stderr).into_owned(),
        })
    }
}

impl Output {
    pub fn statistics(&self) -> Vec<u64> {
        self.log
            .lines()
            .filter_map(|line| {
                let (_, tail) = line.split_once("Statistics:")?;
                tail.trim_start().split_once(" bytes read")?.0.parse().ok()
            })
            .collect()
    }
}

#[test]
fn active_child_is_reaped_on_deadline_or_excess_output() {
    const BLOCK: &str = "PEACH_MEDIA_TEST_BLOCK";
    if std::env::var_os(BLOCK).is_some() {
        std::thread::park_timeout(Duration::from_secs(10));
        return;
    }
    let exe = std::env::current_exe().unwrap();
    let tool = Tool {
        path: &exe,
        source: File::open(&exe).unwrap(),
        runtime: tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap(),
        meter: false,
    };
    let mut blocked = Command::new(&exe);
    blocked
        .args([
            "--exact",
            "tool::active_child_is_reaped_on_deadline_or_excess_output",
        ])
        .env(BLOCK, "1");
    let error = tool
        .invoke(&mut blocked, Duration::from_millis(250), 8192)
        .err()
        .unwrap();
    assert_eq!(error.kind(), io::ErrorKind::TimedOut);
    let error = tool
        .invoke(Command::new(&exe).arg("--list"), Duration::from_secs(5), 1)
        .err()
        .unwrap();
    assert_eq!(error.kind(), io::ErrorKind::InvalidData);
}
