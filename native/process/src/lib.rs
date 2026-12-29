//! Own the child through cancellation and drain its pipes with hard memory limits.
#![forbid(unsafe_code)]

use std::future::Future;
use std::io;
use std::process::{ExitStatus, Output, Stdio};
use std::time::Duration;
use tokio::io::{AsyncRead, AsyncReadExt};
use tokio::process::{Child, Command};

async fn bounded(reader: impl AsyncRead + Unpin, limit: u64) -> io::Result<Vec<u8>> {
    let mut data = Vec::new();
    reader
        .take(limit.saturating_add(1))
        .read_to_end(&mut data)
        .await?;
    if data.len() as u64 > limit {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(data)
}

#[cfg(target_os = "macos")]
async fn wait(child: &mut Child) -> io::Result<ExitStatus> {
    // SIGCHLD can be delayed while the runtime is parked (notably under TSan).
    // Keep the normal wakeup, but also check the actual child status once per interval.
    loop {
        if let Ok(status) = tokio::time::timeout(Duration::from_millis(250), child.wait()).await {
            return status;
        }
        if let Some(status) = child.try_wait()? {
            return Ok(status);
        }
    }
}

#[cfg(not(target_os = "macos"))]
async fn wait(child: &mut Child) -> io::Result<ExitStatus> {
    child.wait().await
}

/// A caller can route stdout directly to a file. Only piped bytes are collected.
/// Cancellation returns None once the child has exited and been reaped.
pub async fn run(
    cmd: &mut Command,
    budget: Duration,
    stdout_limit: u64,
    cancel: impl Future,
) -> io::Result<Option<Output>> {
    if budget.is_zero() {
        return Err(io::ErrorKind::TimedOut.into());
    }
    let mut child = cmd.kill_on_drop(true).stderr(Stdio::piped()).spawn()?;
    let error = child.stderr.take().ok_or(io::ErrorKind::BrokenPipe)?;
    let output = child.stdout.take();
    let read = async {
        match output {
            Some(stream) => bounded(stream, stdout_limit).await,
            None => Ok(Vec::new()),
        }
    };
    let result = tokio::select! {
        biased;
        _ = cancel => Ok(None),
        _ = tokio::time::sleep(budget) => Err(io::ErrorKind::TimedOut.into()),
        finished = async { tokio::try_join!(wait(&mut child), read, bounded(error, 512 * 1024)) } => {
            match finished {
                Ok((status, stdout, stderr)) => return Ok(Some(Output { status, stdout, stderr })),
                Err(error) => Err(error),
            }
        }
    };
    if child.try_wait()?.is_none() {
        child.start_kill()?;
        wait(&mut child).await?;
    }
    result
}
