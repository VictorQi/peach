use crate::{Tool, contact_times, earlier, event};
use image::{ImageFormat, ImageReader, Limits};
use regex_automata::meta::Regex;
use serde_json::{Value, json};
use std::fs::OpenOptions;
use std::io::{self, Cursor, Write};
use std::process::Stdio;
use std::time::{Duration, Instant};
use tokio::process::Command;

fn valid_decode(args: &[String]) -> bool {
    match args {
        [] => true,
        [key, mode] => key == "-hwaccel" && matches!(mode.as_str(), "d3d11va" | "videotoolbox"),
        [key, mode, option, value] => {
            key == "-hwaccel"
                && match mode.as_str() {
                    "videotoolbox" => option == "-c:v" && value == "av1",
                    "vaapi" | "d3d11va" => option == "-hwaccel_device" && !value.starts_with('-'),
                    _ => false,
                }
        }
        _ => false,
    }
}

fn threads(cmd: &mut Command, count: Option<u8>, filter: Option<&str>) {
    if let Some(n) = count {
        cmd.arg("-threads").arg(n.to_string());
        if let Some(key) = filter {
            cmd.arg(key).arg(n.to_string());
        }
    }
}

fn readable(data: &[u8], max_width: u32) -> bool {
    let mut reader = ImageReader::with_format(Cursor::new(data), ImageFormat::Jpeg);
    let mut limits = Limits::default();
    limits.max_image_width = Some(max_width);
    limits.max_image_height = Some(8192);
    limits.max_alloc = Some(32 * 1024 * 1024);
    reader.limits(limits);
    reader.decode().is_ok()
}

fn save_new(name: &str, data: &[u8]) -> io::Result<()> {
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(name)?
        .write_all(data)
}

fn extract_cell(tool: &mut Tool, cell: u8, scale: &str, width: u32) -> io::Result<Option<Vec<u8>>> {
    if cell >= 9 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let filter = format!("crop=iw/3:ih/3:iw/3*{}:ih/3*{},{scale}", cell % 3, cell / 3);
    let mut cmd = tool.input()?;
    cmd.args([
        "-nostdin",
        "-i",
        "fd:",
        "-frames:v",
        "1",
        "-vf",
        &filter,
        "-q:v",
        "4",
        "-f",
        "image2pipe",
        "-c:v",
        "mjpeg",
        "pipe:1",
    ]);
    let result = tool.invoke(&mut cmd, Duration::from_secs(30), 8 * 1024 * 1024)?;
    Ok((result.status.success() && readable(&result.data, width)).then_some(result.data))
}

/// The original representative uses the first bright cell, then the brightest of six.
/// Measure the compressed JPEG, including rounding introduced by the first encode.
pub fn avatar(tool: &mut Tool) -> io::Result<()> {
    let mut best: Option<(u8, Vec<u8>)> = None;
    for cell in [4, 0, 7, 2, 6, 8] {
        let Some(data) = extract_cell(
            tool,
            cell,
            "scale=160:160:force_original_aspect_ratio=increase,crop=160:160",
            160,
        )?
        else {
            return event(json!({"unavailable":true}));
        };
        let level = brightness(tool, &data)?;
        if best.as_ref().is_none_or(|(peak, _)| level > *peak) {
            best = Some((level, data));
        }
        if level >= 60 {
            break;
        }
    }
    match best {
        Some((12.., data)) => {
            save_new("avatar.jpg", &data)?;
            event(json!({"avatar":true}))
        }
        _ => event(json!({"avatar":"dark"})),
    }
}

fn brightness(tool: &Tool, jpeg: &[u8]) -> io::Result<u8> {
    const NAME: &str = "candidate.jpg";
    save_new(NAME, jpeg)?;
    let mut cmd = tool.command();
    cmd.stdin(Stdio::null()).args([
        "-nostdin",
        "-protocol_whitelist",
        "file",
        "-i",
        NAME,
        "-vf",
        "scale=1:1",
        "-frames:v",
        "1",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "pipe:1",
    ]);
    let result = tool.invoke(&mut cmd, Duration::from_secs(20), 1);
    std::fs::remove_file(NAME)?;
    match result {
        Ok(raw) => Ok(raw.data.first().copied().unwrap_or_default()),
        Err(error) if error.kind() == io::ErrorKind::TimedOut => Ok(0),
        Err(error) => Err(error),
    }
}

pub fn poster(tool: &mut Tool, cell: u8) -> io::Result<()> {
    let Some(data) = extract_cell(tool, cell, "scale='min(640,iw)':-2", 640)? else {
        return event(json!({"unavailable": true}));
    };
    save_new("poster.jpg", &data)?;
    event(json!({"poster": true}))
}

struct Capture<'a, 'tool> {
    tool: &'a mut Tool<'tool>,
    count: Option<u8>,
    decode: &'a [String],
    bad_color: Regex,
    width: u32,
    timeout: Duration,
}

enum Attempt {
    Saved,
    Retry { color: bool, code: Option<i32> },
    Timeout,
}

impl<'a, 'tool> Capture<'a, 'tool> {
    fn new(
        tool: &'a mut Tool<'tool>,
        count: Option<u8>,
        decode: &'a [String],
        width: u32,
        timeout: u64,
    ) -> io::Result<Self> {
        if !matches!(count, None | Some(1 | 2)) || !valid_decode(decode) {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        Ok(Self {
            tool,
            count,
            decode,
            width,
            timeout: Duration::from_secs(timeout),
            bad_color: color_errors()?,
        })
    }

    fn extract(
        &mut self,
        name: &str,
        at: f64,
        hw: bool,
        color: bool,
        limit: Duration,
    ) -> io::Result<Attempt> {
        let mut cmd = self.tool.input()?;
        cmd.arg("-nostdin");
        threads(&mut cmd, self.count, Some("-filter_threads"));
        if color {
            cmd.args([
                "-color_primaries",
                "bt709",
                "-color_trc",
                "bt709",
                "-colorspace",
                "bt709",
            ]);
        }
        if hw {
            cmd.args(self.decode);
        }
        cmd.args([
            "-ss",
            &format!("{at:.2}"),
            "-i",
            "fd:",
            "-frames:v",
            "1",
            "-vf",
            &format!("scale={}:'max(1,round(ow/dar))',setsar=1", self.width),
            "-q:v",
            "4",
        ]);
        threads(&mut cmd, self.count, None);
        cmd.args(["-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"]);
        let result = match self.tool.invoke(&mut cmd, limit, 8 * 1024 * 1024) {
            Err(e) if e.kind() == io::ErrorKind::TimedOut => {
                event(json!({"read":[], "ok":false}))?;
                return Ok(Attempt::Timeout);
            }
            other => other?,
        };
        let ok = result.status.success() && readable(&result.data, self.width);
        event(json!({"read":result.statistics(), "ok":ok}))?;
        if ok {
            save_new(name, &result.data)?;
            return Ok(Attempt::Saved);
        }
        Ok(Attempt::Retry {
            color: self.bad_color.is_match(&result.log),
            code: result.status.code(),
        })
    }

    fn cell(&mut self, name: &str, at: f64) -> io::Result<Option<Value>> {
        let deadline = Instant::now() + self.timeout;
        let mut attempts = Vec::new();
        let mut reason = "timeout";
        for hw in [true, false] {
            if hw && self.decode.is_empty() {
                continue;
            }
            for color in [false, true] {
                let left = deadline.saturating_duration_since(Instant::now());
                let budget = if hw && !color {
                    left.min(Duration::from_secs(10))
                } else {
                    left
                };
                let attempt = self.extract(name, at, hw, color, budget)?;
                let (code, retry) = match attempt {
                    Attempt::Saved => return Ok(None),
                    Attempt::Timeout => {
                        reason = "timeout";
                        (None, false)
                    }
                    Attempt::Retry { color, code } => {
                        reason = if code == Some(0) {
                            "no_frame"
                        } else {
                            "ffmpeg_error"
                        };
                        (code, color)
                    }
                };
                attempts.push(json!({"reason":reason, "returncode":code,
                    "hardware_decode":hw, "color_override":color}));
                if !retry {
                    break;
                }
            }
        }
        Ok(Some(
            json!({"reason":reason, "timestamp_seconds":at, "attempts":attempts}),
        ))
    }
}

fn assemble(tool: &Tool, count: Option<u8>, columns: usize, rows: usize) -> io::Result<()> {
    let mut cmd = tool.command();
    cmd.stdin(Stdio::null())
        .args(["-nostdin", "-protocol_whitelist", "file"]);
    threads(&mut cmd, count, Some("-filter_complex_threads"));
    cmd.args([
        "-i",
        "s%02d.jpg",
        "-filter_complex",
        &format!("tile={columns}x{rows}"),
        "-q:v",
        "4",
    ]);
    threads(&mut cmd, count, None);
    cmd.args([
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-c:v",
        "mjpeg",
        "pipe:1",
    ]);
    let result = tool.invoke(&mut cmd, Duration::from_secs(60), 32 * 1024 * 1024)?;
    if !result.status.success() || result.data.is_empty() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    save_new("contact.jpg", &result.data)
}

fn color_errors() -> io::Result<Regex> {
    Regex::new(concat!(
        r"(?i-u:reserved|unsupported|invalid)[^\n]{0,60}(?i-u:color|primaries|trc|space)",
        r"|(?i-u:color|primaries|trc|space)[^\n]{0,60}(?i-u:reserved|unsupported|invalid)"
    ))
    .map_err(io::Error::other)
}

#[test]
fn only_bad_color_metadata_triggers_color_override() {
    let re = color_errors().unwrap();
    assert!(re.is_match("Unsupported color primaries"));
    assert!(re.is_match("Color space: reserved"));
    assert!(!re.is_match("Invalid input\nColor: red"));
    assert!(!re.is_match("read timed out"));
}

pub fn generate(
    tool: &mut Tool,
    duration: f64,
    count: Option<u8>,
    decode: &[String],
) -> io::Result<()> {
    if !duration.is_finite() || duration <= 0.0 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let mut capture = Capture::new(tool, count, decode, 480, 45)?;
    for (index, time) in contact_times(duration).into_iter().enumerate() {
        let name = format!("s{index:02}.jpg");
        event(json!({"cell":index}))?;
        let Some(mut first) = capture.cell(&name, time)? else {
            continue;
        };
        let mut retries = Vec::new();
        let mut saved = false;
        if first["reason"] != "timeout" {
            for point in earlier(time, duration) {
                event(json!({"cell":index}))?;
                match capture.cell(&name, point)? {
                    None => {
                        saved = true;
                        break;
                    }
                    Some(detail) => retries.push(detail),
                }
            }
        }
        if !saved {
            first["earlier_attempts"] = json!(retries);
            first["frame_index"] = json!(index);
            first["duration_seconds"] = json!(duration);
            event(json!({"failure":first}))?;
            return Err(io::ErrorKind::InvalidData.into());
        }
    }
    assemble(capture.tool, count, 3, 3)?;
    event(json!({"sheet":true}))
}

/// Preserve the original zero-based slot even when decoding failed. Earlier wins equal distances.
fn fill_gaps(saved: &[bool]) -> io::Result<bool> {
    let available: Vec<_> = saved
        .iter()
        .enumerate()
        .filter_map(|(i, ok)| ok.then_some(i))
        .collect();
    if available.is_empty() {
        return Ok(false);
    }
    for (slot, ok) in saved.iter().enumerate() {
        if !ok {
            let nearest = available.iter().min_by_key(|i| slot.abs_diff(**i)).unwrap();
            let data = std::fs::read(format!("s{nearest:02}.jpg"))?;
            save_new(&format!("s{slot:02}.jpg"), &data)?;
        }
    }
    Ok(true)
}

fn timeline_points(duration: f64, interval: u32, page: u32) -> io::Result<Vec<f64>> {
    if !duration.is_finite() || duration <= 0. || interval == 0 || page >= 999 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let total = ((duration / f64::from(interval)).floor() as u32).min(99_900);
    let first = page * 100;
    Ok((first..total.min(first + 100))
        .map(|slot| f64::from(slot) * f64::from(interval) + duration * 0.01)
        .take_while(|point| *point < duration)
        .collect())
}

pub fn timeline(
    tool: &mut Tool,
    duration: f64,
    interval: u32,
    page: u32,
    count: Option<u8>,
    decode: &[String],
) -> io::Result<()> {
    let points = timeline_points(duration, interval, page)?;
    let mut capture = Capture::new(tool, count, decode, 320, 20)?;
    let mut saved = Vec::with_capacity(points.len());
    for (i, at) in points.into_iter().enumerate() {
        event(json!({"cell":i}))?;
        let failed = capture.cell(&format!("s{i:02}.jpg"), at)?;
        saved.push(failed.is_none());
        if let Some(detail) = failed {
            event(json!({"missed":detail}))?;
        }
    }
    if saved.len() < 2 || !fill_gaps(&saved)? {
        return event(json!({"timeline":0}));
    }
    assemble(capture.tool, count, 10, saved.len().div_ceil(10))?;
    event(json!({"timeline":saved.len()}))
}

#[test]
fn generated_pages_follow_the_uniform_time_scale_without_going_past_the_end() {
    for seconds in (1..30000).step_by(31) {
        for interval in [3, 10, 30] {
            let duration = f64::from(seconds);
            let times: Vec<_> = (0..seconds / interval)
                .map(|i| f64::from(i * interval) + duration * 0.01)
                .take_while(|time| *time < duration)
                .collect();
            for page in [0, 1, seconds / (100 * interval)] {
                let actual = timeline_points(duration, interval, page).unwrap();
                let reference: Vec<_> = times
                    .iter()
                    .skip(page as usize * 100)
                    .take(100)
                    .copied()
                    .collect();
                assert_eq!(actual, reference);
            }
        }
    }
    assert!(timeline_points(f64::NAN, 10, 0).is_err());
    assert!(timeline_points(1., 0, 0).is_err());
    assert!(timeline_points(1., 1, 999).is_err());
}
