//! 单次媒体调用只持有一个直接子进程。Python 同时持有整棵任务进程树。
use std::fs::File;
use std::io::{self, Seek};
use std::path::Path;
use std::process::{ExitStatus, Stdio};
use std::time::Duration;

use tokio::io::{AsyncRead, AsyncReadExt};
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

async fn bounded(reader: impl AsyncRead + Unpin, limit: u64) -> io::Result<Vec<u8>> {
    let mut data = Vec::new();
    if reader.take(limit + 1).read_to_end(&mut data).await? as u64 > limit {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(data)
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
        if budget.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        // 文件操作和图像解码都在单次调用之间执行，不占用异步调度线程。
        self.runtime.block_on(async {
            let mut child = cmd
                .kill_on_drop(true)
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()?;
            let out = child.stdout.take().ok_or(io::ErrorKind::BrokenPipe)?;
            let err = child.stderr.take().ok_or(io::ErrorKind::BrokenPipe)?;
            let result = tokio::time::timeout(budget, async {
                tokio::try_join!(child.wait(), bounded(out, limit), bounded(err, 512 * 1024))
            })
            .await;
            let error = match result {
                Ok(Ok((status, data, bytes))) => {
                    return Ok(Output {
                        status,
                        data,
                        log: String::from_utf8_lossy(&bytes).into_owned(),
                    });
                }
                Ok(Err(error)) => error,
                Err(_) => io::ErrorKind::TimedOut.into(),
            };
            if child.try_wait()?.is_none() {
                child.kill().await?;
            }
            Err(error)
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
