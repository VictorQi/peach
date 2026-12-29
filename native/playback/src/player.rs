//! Native player launches use argument vectors. The desktop host owns discovery and IPC transport.
use std::path::Path;

pub enum Launch {
    Association,
    Open(Vec<String>),
    Process(Vec<String>),
    Track(Vec<String>),
}

pub enum Endpoint<'a> {
    None,
    Pipe(&'a str),
    Loopback(u16, &'a str),
}

pub fn supported(filename: &Path) -> bool {
    filename
        .extension()
        .and_then(|s| s.to_str())
        .is_some_and(|ext| {
            matches!(
                ext.to_ascii_lowercase().as_str(),
                "mp4"
                    | "m4v"
                    | "mkv"
                    | "webm"
                    | "avi"
                    | "mov"
                    | "wmv"
                    | "flv"
                    | "ts"
                    | "mts"
                    | "m2ts"
                    | "mpg"
                    | "mpeg"
                    | "vob"
                    | "iso"
                    | "mp3"
                    | "m4a"
                    | "flac"
                    | "wav"
                    | "ogg"
                    | "opus"
            )
        })
}

pub fn command(
    key: &str,
    program: Option<&str>,
    mac: bool,
    endpoint: Endpoint<'_>,
) -> Option<Launch> {
    let Some(program) = program else {
        return (key == "default").then(|| {
            if mac {
                Launch::Open(vec!["/usr/bin/open".into()])
            } else {
                Launch::Association
            }
        });
    };
    if program.is_empty() || program.contains('\0') {
        return None;
    }
    let binary = |name: &str| format!("{program}/Contents/MacOS/{name}");
    let plan = match (key, mac, endpoint) {
        ("iina", true, Endpoint::Pipe(address)) => Launch::Track(vec![
            binary("iina-cli"),
            format!("--mpv-input-ipc-server={address}"),
            "--no-stdin".into(),
            "--keep-running".into(),
        ]),
        ("mpv", _, Endpoint::Pipe(address)) => Launch::Track(vec![
            if mac { binary("mpv") } else { program.into() },
            format!("--input-ipc-server={address}"),
        ]),
        ("vlc", false, Endpoint::Loopback(port, password)) if port > 0 && !password.is_empty() => {
            Launch::Track(vec![
                program.into(),
                "--extraintf=http".into(),
                "--http-host=127.0.0.1".into(),
                format!("--http-port={port}"),
                format!("--http-password={password}"),
            ])
        }
        ("iina" | "vlc" | "mpv" | "custom", true, Endpoint::None) => {
            Launch::Open(vec!["/usr/bin/open".into(), "-a".into(), program.into()])
        }
        ("potplayer" | "vlc" | "mpv" | "custom", false, Endpoint::None) => {
            Launch::Process(vec![program.into()])
        }
        _ => return None,
    };
    Some(plan)
}

#[derive(Clone, Copy)]
enum Phase {
    Waiting,
    Playing { reported: bool },
    Finished { first: bool, ended: bool },
    Closed,
}

pub struct Progress {
    asset: i64,
    phase: Phase,
    position: Option<f64>,
    duration: f64,
    seconds: f64,
    seeks: u64,
    eof: bool,
}

pub struct Report {
    pub asset: i64,
    pub position: f64,
    pub duration: f64,
    pub seconds: f64,
    pub seeks: u64,
    pub ended: bool,
}

impl Progress {
    pub fn new(asset: i64) -> Self {
        Self {
            asset,
            phase: Phase::Waiting,
            position: None,
            duration: 0.,
            seconds: 0.,
            seeks: 0,
            eof: false,
        }
    }

    pub fn observe(
        &mut self,
        position: Option<f64>,
        duration: Option<f64>,
        paused: bool,
        eof: bool,
        finished: bool,
    ) -> bool {
        if matches!(self.phase, Phase::Finished { .. } | Phase::Closed) {
            return false;
        }
        // VLC starts with "stopped". After the first position, stopped or a new filename ends this session.
        if finished {
            if self.position.is_some() {
                self.finish(eof);
                return false;
            }
            return true;
        }
        self.eof |= eof;
        if let Some(d) = duration.filter(|v| v.is_finite() && *v > 0.) {
            self.duration = d;
        }
        let Some(next) = position.filter(|v| v.is_finite() && *v >= 0.) else {
            return true;
        };
        if let Some(last) = self.position {
            let delta = next - last;
            if !paused && delta > 0. && delta <= 4. {
                self.seconds += delta;
                if matches!(self.phase, Phase::Waiting) {
                    self.phase = Phase::Playing { reported: false };
                }
            } else if delta.abs() > 4. {
                self.seeks += 1;
            }
        }
        self.position = Some(next);
        true
    }

    pub fn finish(&mut self, eof: bool) {
        self.phase = match self.phase {
            Phase::Waiting => Phase::Closed,
            Phase::Playing { reported } => Phase::Finished {
                first: !reported,
                ended: self.eof
                    || eof
                    || (self.duration > 0.
                        && self.position.is_some_and(|p| p >= self.duration - 3.)),
            },
            Phase::Finished { first, ended } => Phase::Finished {
                first,
                ended: ended || eof,
            },
            Phase::Closed => Phase::Closed,
        };
    }

    pub fn first(&self) -> bool {
        matches!(
            self.phase,
            Phase::Playing { reported: false } | Phase::Finished { first: true, .. }
        )
    }

    pub fn report(&self) -> Option<Report> {
        let ended = match self.phase {
            Phase::Waiting | Phase::Closed => return None,
            Phase::Playing { .. } => self.eof,
            Phase::Finished { ended, .. } => ended,
        };
        if self.seconds == 0. && self.seeks == 0 && !ended {
            return None;
        }
        Some(Report {
            asset: self.asset,
            position: self.position?,
            duration: self.duration,
            seconds: self.seconds,
            seeks: self.seeks,
            ended,
        })
    }

    pub fn acknowledge(&mut self) {
        if self.report().is_none() {
            return;
        }
        self.phase = match self.phase {
            Phase::Playing { .. } => Phase::Playing { reported: true },
            Phase::Finished { .. } => Phase::Closed,
            Phase::Waiting | Phase::Closed => return,
        };
        self.seconds = 0.;
        self.seeks = 0;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_finished_player_is_terminal_even_when_the_first_write_failed() {
        for end in 1..300 {
            let mut progress = Progress::new(1);
            progress.observe(Some(0.), Some(90.), false, false, false);
            for n in 1..=end {
                progress.observe(Some(f64::from(n)), None, false, false, false);
            }
            progress.finish(false);
            assert!(progress.first());
            assert_eq!(progress.report().unwrap().seconds, f64::from(end));
            assert_eq!(progress.report().unwrap().ended, end >= 87);
            progress.acknowledge();
            progress.finish(true);
            assert!(!progress.observe(Some(3.), None, false, false, false));
            assert!(progress.report().is_none());
        }
    }
}
