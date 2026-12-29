//! One local segment owns one FFmpeg process. Closing the last consumer cancels and reaps it.
use crate::encoder::Attempt;
use crate::job::{Request, Worker, tool};
use peach_read::reader::Stamp;
use std::fs::File;
use std::io;
use std::path::PathBuf;
use std::process::Stdio;
use tokio::process::Command;

pub enum Mode {
    Copy,
    Audio,
    Encode(Attempt),
}

pub struct Slice {
    pub ffmpeg: PathBuf,
    pub source: PathBuf,
    pub expected: Stamp,
    pub output: PathBuf,
    pub window: (f64, f64),
    pub mode: Mode,
}

impl Worker {
    pub fn segment(slice: Slice) -> Option<Self> {
        let (start, length) = slice.window;
        if start < 0.0
            || length <= 0.0
            || !(start + length).is_finite()
            || !slice.ffmpeg.is_absolute()
            || !slice.source.is_absolute()
            || !slice.output.is_absolute()
            || !slice.output.file_name()?.to_str()?.ends_with(".tmp.ts")
        {
            return None;
        }
        Some(Self::new(Request::Segment(slice)))
    }
}

impl Slice {
    pub(crate) fn command(&self) -> io::Result<Command> {
        let mut cmd = tool(&self.ffmpeg, &self.source, self.expected)?;
        let output = File::create_new(&self.output)?;
        let (start, length) = self.window;
        cmd.stdout(Stdio::from(output)).arg("-nostdin");
        if let Mode::Encode(attempt) = &self.mode {
            cmd.args(&attempt.before_input);
        }
        cmd.args([
            "-protocol_whitelist",
            "fd",
            "-ss",
            &format!("{start:.3}"),
            "-i",
            "fd:",
        ]);
        if matches!(self.mode, Mode::Encode(_)) {
            cmd.args(["-t", &format!("{length:.3}")]);
        } else {
            // -copyts keeps the absolute timeline, including both ends of a seek window.
            cmd.args(["-to", &format!("{:.3}", start + length)]);
        }
        cmd.args(["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]);
        match &self.mode {
            Mode::Encode(attempt) => {
                cmd.args(&attempt.output);
                if attempt.software() {
                    cmd.args(["-threads", "2"]);
                }
                cmd.args([
                    "-c:a",
                    "aac",
                    "-b:a",
                    "160k",
                    "-output_ts_offset",
                    &format!("{start:.3}"),
                ]);
            }
            Mode::Copy | Mode::Audio => {
                let matroska = self
                    .source
                    .extension()
                    .is_some_and(|ext| ext.eq_ignore_ascii_case("mkv"));
                if matches!(self.mode, Mode::Audio) {
                    cmd.args(["-c:v", "copy", "-c:a", "aac", "-b:a", "160k"]);
                } else {
                    cmd.args(["-c", "copy"]);
                }
                cmd.arg("-copyts");
                if matroska || matches!(self.mode, Mode::Audio) {
                    cmd.args(["-avoid_negative_ts", "disabled", "-mpegts_copyts", "1"]);
                }
            }
        }
        cmd.args([
            "-muxdelay",
            "0",
            "-muxpreload",
            "0",
            "-f",
            "mpegts",
            "pipe:1",
        ]);
        Ok(cmd)
    }
}
