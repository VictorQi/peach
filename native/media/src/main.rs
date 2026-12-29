//! 每个进程只消费一条请求。路径仅经标准输入传入，回执不含原文件名或工具输出。
mod sheet;
mod tool;

use serde::Deserialize;
use serde_json::{Value, json};
use std::fs::File;
use std::io::{self, Read, Write};
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;
use tool::Tool;

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Probe {
        tool: PathBuf,
        source: PathBuf,
        meter: bool,
    },
    Avatar {
        tool: PathBuf,
        source: PathBuf,
        meter: bool,
        root: PathBuf,
    },
    Poster {
        tool: PathBuf,
        source: PathBuf,
        meter: bool,
        root: PathBuf,
        cell: u8,
    },
    Timeline {
        tool: PathBuf,
        source: PathBuf,
        root: PathBuf,
        meter: bool,
        duration: f64,
        interval: u32,
        page: u32,
        threads: Option<u8>,
        decode: Vec<String>,
    },
    Sheet {
        tool: PathBuf,
        source: PathBuf,
        meter: bool,
        duration: f64,
        threads: Option<u8>,
        decode: Vec<String>,
    },
}

fn event(value: Value) -> io::Result<()> {
    let mut out = io::stdout().lock();
    writeln!(out, "{value}")?;
    out.flush()
}

fn run() -> io::Result<()> {
    let mut bytes = Vec::new();
    if io::stdin().take(65537).read_to_end(&mut bytes)? > 65536 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let request: Request = serde_json::from_slice(&bytes)?;
    let (path, source, meter) = match &request {
        Request::Probe {
            tool,
            source,
            meter,
        }
        | Request::Avatar {
            tool,
            source,
            meter,
            ..
        }
        | Request::Poster {
            tool,
            source,
            meter,
            ..
        }
        | Request::Timeline {
            tool,
            source,
            meter,
            ..
        }
        | Request::Sheet {
            tool,
            source,
            meter,
            ..
        } => (tool, source, *meter),
    };
    if !path.is_absolute() || !source.is_absolute() {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    if !source.is_file() {
        return event(json!({"unavailable":true}));
    }
    let opened = match &request {
        Request::Avatar { root, .. }
        | Request::Poster { root, .. }
        | Request::Timeline { root, .. } => {
            let relative = source
                .strip_prefix(root)
                .map_err(|_| io::ErrorKind::InvalidInput)?;
            peach_read::reader::open_beneath(root, relative)
        }
        Request::Probe { .. } | Request::Sheet { .. } => File::open(source),
    };
    let Ok(source) = opened else {
        return event(json!({"unavailable":true}));
    };
    let mut worker = Tool {
        path,
        source,
        runtime: tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()?,
        meter,
    };
    match &request {
        Request::Probe { .. } => probe(&mut worker),
        Request::Avatar { .. } => sheet::avatar(&mut worker),
        Request::Poster { cell, .. } => sheet::poster(&mut worker, *cell),
        Request::Timeline {
            duration,
            interval,
            page,
            threads,
            decode,
            ..
        } => sheet::timeline(&mut worker, *duration, *interval, *page, *threads, decode),
        Request::Sheet {
            duration,
            threads,
            decode,
            ..
        } => sheet::generate(&mut worker, *duration, *threads, decode),
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{:?}", e.kind());
            ExitCode::FAILURE
        }
    }
}

fn probe(tool: &mut Tool) -> io::Result<()> {
    let mut cmd = tool.input()?;
    cmd.args(["-show_entries",
        "format=duration:stream=codec_type,width,height,sample_aspect_ratio,display_aspect_ratio,codec_name,avg_frame_rate",
        "-of", "json", "fd:"]);
    let result = tool.invoke(&mut cmd, Duration::from_secs(20), 1024 * 1024)?;
    event(json!({"read": result.statistics(), "ok": result.status.success()}))?;
    if !result.status.success() {
        return event(json!({"unavailable":true}));
    }
    let payload = serde_json::from_slice(&result.data)?;
    event(json!({"probe":parse_probe(&payload)?}))
}

fn parse_probe(payload: &Value) -> io::Result<Value> {
    let streams = payload["streams"]
        .as_array()
        .ok_or(io::ErrorKind::InvalidData)?;
    let stream = streams
        .iter()
        .find(|s| s["codec_type"] == "video")
        .unwrap_or(&Value::Null);
    let duration = match &payload["format"]["duration"] {
        Value::String(s) => s.parse::<f64>().ok(),
        v => v.as_f64(),
    }
    .filter(|n| n.is_finite() && *n > 0.0)
    .unwrap_or(-1.0);
    let (width, height) = dimensions(stream);
    let fps = ratio(&stream["avg_frame_rate"]).map_or(0.0, |(n, d)| f64::from(n) / f64::from(d));
    let audio = u8::from(streams.iter().any(|s| s["codec_type"] == "audio"));
    Ok(json!([
        duration,
        width,
        height,
        stream["codec_name"].as_str(),
        fps,
        audio
    ]))
}

fn dimensions(stream: &Value) -> (u32, u32) {
    let size = |key: &str| {
        stream[key]
            .as_u64()
            .and_then(|n| u32::try_from(n).ok())
            .unwrap_or(0)
    };
    let (width, height) = (size("width"), size("height"));
    if width > 0 && height > 0 {
        for (key, base) in [
            ("sample_aspect_ratio", width),
            ("display_aspect_ratio", height),
        ] {
            if let Some((n, d)) = ratio(&stream[key]) {
                // 与 Python Fraction 的最近偶数舍入一致，不对编码宽度做浮点截断。
                let p = u64::from(base) * u64::from(n);
                let q = u64::from(d);
                let (whole, twice) = (p / q, p % q * 2);
                let rounded = whole + u64::from(twice > q || (twice == q && whole % 2 == 1));
                if let Ok(value) = u32::try_from(rounded) {
                    return (value.max(1), height);
                }
            }
        }
    }
    (width, height)
}

fn ratio(value: &Value) -> Option<(u32, u32)> {
    let (n, d) = value.as_str()?.split_once([':', '/'])?;
    let pair = (n.parse().ok()?, d.parse().ok()?);
    (pair.0 > 0 && pair.1 > 0).then_some(pair)
}

fn contact_times(duration: f64) -> [f64; 9] {
    std::array::from_fn(|index| duration * (0.03 + 0.94 * (index as f64 + 0.5) / 9.0))
}

fn earlier(at: f64, duration: f64) -> Vec<f64> {
    let mut times = Vec::with_capacity(3);
    for next in [at * 0.5, at * 0.25, (duration * 0.05).max(0.5)] {
        if next > 0.0 && next < duration && next < times.last().copied().unwrap_or(at) {
            times.push(next);
        }
    }
    times
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    #[test]
    fn positive_sar_precedes_dar_and_fractional_width_rounds_to_even() {
        for (sar, dar, expected) in [
            ("16:15", "5:4", 768),
            ("8:9", "4:3", 640),
            ("1:1", "16:9", 720),
            ("N/A", "16:9", 1024),
            ("0:1", "4:3", 768),
            ("1:0", "0:0", 720),
            ("-1:1", "", 720),
            ("1:64", "0:0", 11),
            ("1:32", "0:0", 22),
        ] {
            let stream = json!({"width":720,"height":576,"sample_aspect_ratio":sar,"display_aspect_ratio":dar});
            assert_eq!(super::dimensions(&stream), (expected, 576));
        }
    }

    #[test]
    fn malformed_ratios_and_multiple_tracks_keep_bounded_display_values() {
        let mut seed = 0x5eeda11_u32;
        for _ in 0..2048 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let w = 1 + seed % 8192;
            let n = seed >> 16;
            let d = seed % 997;
            let sar = if seed & 1 == 0 {
                format!("{n}:{d}")
            } else {
                format!("{n}:?{d}")
            };
            let input = json!({"format":{"duration":"NaN"},"streams":[
                {"codec_type":"audio"},
                {"codec_type":"video","width":w,"height":576,"sample_aspect_ratio":sar,
                 "display_aspect_ratio":"4:3","avg_frame_rate":"0/0"},
                {"codec_type":"video","width":1,"height":1}
            ]});
            let width = if n > 0 && d > 0 && seed & 1 == 0 {
                (f64::from(w * n) / f64::from(d)).round_ties_even().max(1.0) as u32
            } else {
                768
            };
            assert_eq!(
                super::parse_probe(&input).unwrap(),
                json!([-1.0, width, 576, null, 0.0, 1])
            );
        }
    }

    #[test]
    fn only_progressively_earlier_valid_seeks_are_retried() {
        assert_eq!(super::earlier(72.0, 100.0), [36.0, 18.0, 5.0]);
        assert_eq!(super::earlier(0.8, 1.0), [0.4, 0.2]);
    }

    #[test]
    fn timestamps_are_midpoints_of_the_middle_94_percent() {
        for count in 1..=500 {
            let duration = count as f64 / 3.0;
            let times = super::contact_times(duration);
            for (index, at) in times.iter().enumerate() {
                let midpoint = 0.03 + (index as f64 + 0.5) * 0.94 / 9.0;
                assert!((at / duration - midpoint).abs() < 1e-12);
                let mut previous = *at;
                for earlier in super::earlier(*at, duration) {
                    assert!(earlier > 0.0 && earlier < previous);
                    previous = earlier;
                }
            }
        }
    }
}
