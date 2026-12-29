//! Decode bounded local player responses. The IPC transport owns deadlines and cancellation.
use serde_json::Value;

fn object(data: &[u8]) -> Option<Value> {
    if data.len() > 1 << 20 {
        return None;
    }
    let value: Value = serde_json::from_slice(data).ok()?;
    value.is_object().then_some(value)
}

pub struct Snapshot {
    pub position: Option<f64>,
    pub duration: Option<f64>,
    pub paused: bool,
    pub finished: bool,
}

pub fn vlc(data: &[u8], filename: &str) -> Option<Snapshot> {
    let row = object(data)?;
    let state = row["state"].as_str();
    let current = row["information"]["category"]["meta"]["filename"].as_str();
    let other = current.is_some_and(|s| !s.is_empty() && s != filename);
    let duration = row["length"].as_f64();
    let position = match (row["position"].as_f64(), duration) {
        (Some(ratio), Some(length)) if length != 0. => {
            Some(length * ratio).filter(|s| s.is_finite())
        }
        _ => row["time"].as_f64(),
    };
    Some(Snapshot {
        position,
        duration,
        paused: state != Some("playing"),
        finished: other || state == Some("stopped"),
    })
}

pub enum Property {
    Number(f64),
    Flag(bool),
}

pub struct Reply {
    pub eof: bool,
    pub matched: bool,
    pub data: Option<Property>,
}

pub fn mpv(line: &[u8], request: u64) -> Option<Reply> {
    let row = object(line)?;
    let eof = row["event"] == "end-file" && row["reason"] == "eof";
    let matched = row["request_id"].as_u64() == Some(request);
    let data = if matched && row["error"] == "success" {
        match &row["data"] {
            Value::Bool(flag) => Some(Property::Flag(*flag)),
            Value::Number(number) => number.as_f64().map(Property::Number),
            _ => None,
        }
    } else {
        None
    };
    Some(Reply { eof, matched, data })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn incomplete_and_noisy_frames_do_not_commit_an_unmatched_reply() {
        let mut seed = 153u32;
        for n in 0..8192 {
            let mut bytes = vec![0; n % 256];
            for byte in &mut bytes {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                *byte = (seed >> 24) as u8;
            }
            if let Some(reply) = mpv(&bytes, 8)
                && !reply.matched
            {
                assert!(reply.data.is_none());
            }
            if let Some(snap) = vlc(&bytes, "clip.mp4") {
                assert!(snap.position.is_none_or(f64::is_finite));
            }
        }
    }
}
