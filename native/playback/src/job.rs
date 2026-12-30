//! A task consumes its validated request once. Cancellation never releases ownership before wait().
use crate::encoder::Attempt;
use crate::segment::Slice;
use peach_read::reader::{Stamp, open_verified};
use std::io;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Mutex;
use std::time::Duration;
use tokio::process::Command;
use tokio::sync::oneshot;

pub struct Source {
    pub program: PathBuf,
    pub path: PathBuf,
    pub stamp: Stamp,
}

pub enum Video {
    Copy { hevc: bool },
    Encode { preset: Attempt, threads: u32 },
}

pub enum Request {
    Segment(Slice),
    Still {
        input: Source,
        seconds: u64,
    },
    Profile(Source),
    Audio(Source),
    Loudness(Source),
    Packets(Source),
    Split {
        input: Source,
        boundaries: Vec<f64>,
    },
    Movie {
        input: Source,
        output: PathBuf,
        video: Video,
        copy_audio: bool,
    },
}

pub(crate) fn tool(program: &Path, source: &Path, stamp: Stamp) -> io::Result<Command> {
    if !program.is_absolute() {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let root = source.parent().ok_or(io::ErrorKind::InvalidInput)?;
    let relative = source
        .strip_prefix(root)
        .map_err(|_| io::ErrorKind::InvalidInput)?;
    let file = open_verified(root, relative, stamp)?;
    let mut command = Command::new(program);
    #[cfg(windows)]
    command.creation_flags(0x08000000);
    command
        .env_remove("FFREPORT")
        .stdin(Stdio::from(file))
        .stderr(Stdio::piped())
        .args([
            "-hide_banner",
            "-loglevel",
            "error",
            "-protocol_whitelist",
            "fd",
        ]);
    Ok(command)
}

impl Source {
    fn command(&self) -> io::Result<Command> {
        tool(&self.program, &self.path, self.stamp)
    }
}

fn movie(input: &Source, output: &Path, video: &Video, copy_audio: bool) -> io::Result<Command> {
    if !output.is_absolute()
        || !output
            .file_name()
            .and_then(|name| name.to_str())
            .is_some_and(|name| name.ends_with(".tmp.mp4"))
    {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let mut cmd = input.command()?;
    cmd.stdout(Stdio::null()).args(["-nostdin", "-n"]);
    if let Video::Encode { preset, .. } = video {
        cmd.args(&preset.before_input);
    }
    cmd.args(["-i", "fd:", "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]);
    let audio = match video {
        Video::Copy { hevc } => {
            cmd.args(["-c:v", "copy"]);
            if *hevc {
                cmd.args(["-tag:v", "hvc1"]);
            }
            copy_audio
        }
        Video::Encode { preset, threads } => {
            cmd.args(&preset.output);
            if preset.software() {
                cmd.args(["-threads", &threads.to_string()]);
            }
            copy_audio && !preset.software()
        }
    };
    if audio {
        cmd.args(["-c:a", "copy"]);
    } else {
        cmd.args(["-c:a", "aac", "-b:a", "160k"]);
    }
    // The MP4 muxer reopens its own private output to put the index first.
    cmd.args(["-movflags", "+faststart"]).arg(output);
    Ok(cmd)
}

fn split(input: &Source, boundaries: &[f64]) -> io::Result<Command> {
    let name = input
        .path
        .file_name()
        .and_then(|n| n.to_str())
        .and_then(|n| n.strip_suffix(".tmp.ts"))
        .ok_or(io::ErrorKind::InvalidInput)?;
    if name.len() != 32
        || !name.bytes().all(|byte| byte.is_ascii_hexdigit())
        || !(1..=2).contains(&boundaries.len())
        || !boundaries.iter().all(|t| t.is_finite() && *t > 0.0)
        || !boundaries.windows(2).all(|t| t[0] < t[1])
    {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let times = boundaries
        .iter()
        .map(|t| format!("{t:.6}"))
        .collect::<Vec<_>>()
        .join(",");
    let mut cmd = input.command()?;
    // Only the generated stem is part of the format string, never the user's cache path.
    cmd.current_dir(input.path.parent().ok_or(io::ErrorKind::InvalidInput)?)
        .stdout(Stdio::null())
        .args([
            "-nostdin",
            "-n",
            "-copyts",
            "-i",
            "fd:",
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c",
            "copy",
            "-avoid_negative_ts",
            "disabled",
            "-f",
            "segment",
            "-segment_times",
            &times,
            "-segment_time_delta",
            "0.000001",
            "-segment_format",
            "mpegts",
            "-reset_timestamps",
            "0",
            "-segment_format_options",
            "mpegts_copyts=1:avoid_negative_ts=disabled",
        ])
        .arg(format!("{name}.tmp.split-%d.ts"));
    Ok(cmd)
}

fn still(input: &Source) -> io::Result<Command> {
    let mut cmd = input.command()?;
    cmd.stdout(Stdio::piped()).args([
        "-nostdin",
        "-threads",
        "2",
        "-filter_threads",
        "1",
        "-t",
        "30",
        "-i",
        "fd:",
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-frames:v",
        "1",
        "-threads",
        "2",
        "-vf",
        concat!(
            "blackframe=amount=0:threshold=32,",
            "metadata=select:key=lavfi.blackframe.pblack:value=98:function=less,",
            "scale='min(1280,iw)':-2"
        ),
        "-q:v",
        "4",
        "-c:v",
        "mjpeg",
        "-f",
        "image2pipe",
        "pipe:1",
    ]);
    Ok(cmd)
}

impl Request {
    fn execute(&self, mut cancel: oneshot::Receiver<()>) -> io::Result<Outcome> {
        let (mut command, seconds) = match self {
            Self::Segment(slice) => (slice.command()?, 120),
            Self::Still { input, seconds } => (still(input)?, (*seconds).clamp(1, 30)),
            Self::Split { input, boundaries } => (split(input, boundaries)?, 120),
            Self::Audio(input) => {
                let mut cmd = input.command()?;
                cmd.stdout(Stdio::piped()).args([
                    "-select_streams",
                    "a",
                    "-show_entries",
                    "stream=channels",
                    "-of",
                    "json",
                    "fd:",
                ]);
                (cmd, 10)
            }
            Self::Loudness(input) => {
                let mut cmd = input.command()?;
                cmd.stdout(Stdio::null()).args([
                    "-nostdin",
                    "-nostats",
                    "-xerror",
                    "-v",
                    "info",
                    "-i",
                    "fd:",
                    "-map",
                    "0:a:0",
                    "-af",
                    "ebur128=peak=true:dualmono=true:framelog=verbose",
                    "-f",
                    "null",
                    "-",
                ]);
                (cmd, 180)
            }
            Self::Packets(input) => {
                let mut cmd = input.command()?;
                cmd.stdout(Stdio::piped()).args([
                    "-read_intervals",
                    "%+#64",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "packet=pts_time,flags",
                    "-of",
                    "json",
                    "fd:",
                ]);
                (cmd, 20)
            }
            Self::Profile(input) => {
                let mut cmd = input.command()?;
                cmd.stdout(Stdio::piped()).args(["-show_entries",
                    "stream=codec_type,codec_name,codec_tag_string,pix_fmt,has_b_frames:format=duration",
                    "-of", "json", "fd:"]);
                (cmd, 20)
            }
            Self::Movie {
                input,
                output,
                video,
                copy_audio,
            } => (movie(input, output, video, *copy_audio)?, 3600),
        };
        if cancel.try_recv().is_ok() {
            return Ok((-1, Vec::new(), Vec::new()));
        }
        tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()?
            .block_on(run(&mut command, cancel, Duration::from_secs(seconds)))
    }
}

enum Phase {
    Pending(Box<Request>),
    Running(oneshot::Sender<()>),
    Cancelled,
    Stopping,
    Finished,
}

pub struct Worker(Mutex<Phase>);
pub type Outcome = (i32, Vec<u8>, Vec<u8>);

impl Worker {
    pub fn new(request: Request) -> Self {
        Self(Mutex::new(Phase::Pending(Box::new(request))))
    }

    pub fn cancel(&self) {
        let mut phase = self.0.lock().expect("playback state");
        match *phase {
            Phase::Pending(_) => *phase = Phase::Cancelled,
            Phase::Running(_) => {
                if let Phase::Running(cancel) = std::mem::replace(&mut *phase, Phase::Stopping) {
                    // Finishing the child at the same time is a successful cancellation.
                    let _ = cancel.send(());
                }
            }
            Phase::Cancelled | Phase::Stopping | Phase::Finished => {}
        }
    }

    pub fn run(&self) -> Option<io::Result<Outcome>> {
        let (cancel, receiver) = oneshot::channel();
        let request = {
            let mut phase = self.0.lock().expect("playback state");
            match *phase {
                Phase::Running(_) | Phase::Stopping | Phase::Finished => return None,
                Phase::Cancelled => {
                    *phase = Phase::Finished;
                    return Some(Ok((-1, Vec::new(), Vec::new())));
                }
                Phase::Pending(_) => match std::mem::replace(&mut *phase, Phase::Running(cancel)) {
                    Phase::Pending(request) => request,
                    _ => unreachable!(),
                },
            }
        };
        let outcome = request.execute(receiver);
        *self.0.lock().expect("playback state") = Phase::Finished;
        Some(outcome)
    }
}

async fn run(
    command: &mut Command,
    cancel: oneshot::Receiver<()>,
    budget: Duration,
) -> io::Result<Outcome> {
    match peach_process::run(command, budget, 2 * 1024 * 1024, cancel).await? {
        Some(result) => Ok((
            result.status.code().unwrap_or(-1),
            result.stdout,
            result.stderr,
        )),
        None => Ok((-1, Vec::new(), Vec::new())),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn a_running_cancelled_job_cannot_be_consumed_again_before_reaping() {
        let (signal, mut cancelled) = oneshot::channel();
        let worker = Worker(Mutex::new(Phase::Running(signal)));
        worker.cancel();
        worker.cancel();
        assert!(cancelled.try_recv().is_ok());
        assert!(worker.run().is_none());
    }

    #[test]
    fn bounded_children_cannot_stall_or_flood_a_playback_slot() {
        const MODE: &str = "PEACH_PLAYBACK_CHILD_TEST";
        if let Ok(mode) = std::env::var(MODE) {
            match mode.as_str() {
                "stdout" => std::io::stdout()
                    .write_all(&vec![0; 2 * 1024 * 1024 + 1])
                    .unwrap(),
                "stderr" => std::io::stderr()
                    .write_all(&vec![0; 512 * 1024 + 1])
                    .unwrap(),
                "wait" => std::thread::park_timeout(Duration::from_secs(10)),
                _ => unreachable!(),
            }
            return;
        }

        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        for mode in ["stdout", "stderr", "wait", "cancel"] {
            let mut command = Command::new(std::env::current_exe().unwrap());
            command
                .args([
                    "--exact",
                    "job::tests::bounded_children_cannot_stall_or_flood_a_playback_slot",
                    "--nocapture",
                ])
                .env(MODE, if mode == "cancel" { "wait" } else { mode })
                .stdout(Stdio::piped())
                .stderr(Stdio::piped());
            let (sender, cancel) = oneshot::channel();
            let budget = if mode == "wait" {
                Duration::from_millis(200)
            } else {
                Duration::from_secs(5)
            };
            if mode == "cancel" {
                sender.send(()).unwrap();
            }
            // The command deadline does not cover reaping. Detect a lost exit notification too.
            let started = std::time::Instant::now();
            let outcome = runtime.block_on(async {
                tokio::time::timeout(
                    budget + Duration::from_secs(3),
                    run(&mut command, cancel, budget),
                )
                .await
                .expect("child was not reaped after stopping")
            });
            assert!(
                started.elapsed() < budget + Duration::from_secs(2),
                "{mode} reaping stalled"
            );
            if mode == "cancel" {
                assert_eq!(outcome.unwrap(), (-1, Vec::new(), Vec::new()));
            } else {
                let error = outcome.unwrap_err();
                assert_eq!(
                    error.kind(),
                    if mode == "wait" {
                        io::ErrorKind::TimedOut
                    } else {
                        io::ErrorKind::InvalidData
                    }
                );
            }
        }
    }
}
