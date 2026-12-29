//! Fixed player gain for a single mono or stereo stream. Never compensate silence.
use serde_json::Value;

pub fn supported(probe: &[u8]) -> Option<bool> {
    let data = serde_json::from_slice::<Value>(probe).ok()?;
    let streams = data["streams"].as_array()?;
    Some(streams.len() == 1 && matches!(streams[0]["channels"].as_u64(), Some(1 | 2)))
}

fn hundredths(value: f64) -> f64 {
    // Round the original binary value, avoiding a second rounding during multiplication by 100.
    format!("{value:.2}").parse().expect("formatted number")
}

pub fn gain(loudness: f64, true_peak: f64) -> f64 {
    hundredths((-18. - loudness).min(-2. - true_peak).min(6.))
}

pub fn summary(stderr: &[u8]) -> Result<Option<(f64, f64)>, &'static str> {
    const INVALID: &str = "loudness summary unavailable";
    fn reading(data: &str, label: &str, unit: &str) -> Option<f64> {
        let mut fields = data
            .trim_start()
            .strip_prefix(label)?
            .split_ascii_whitespace();
        let value = fields.next()?.parse::<f64>().ok()?;
        (fields.next()? == unit).then_some(value)
    }
    let text = String::from_utf8_lossy(stderr);
    let (_, tail) = text.split_once("Integrated loudness:").ok_or(INVALID)?;
    let (level, peak) = tail.split_once("True peak:").ok_or(INVALID)?;
    let level = reading(level, "I:", "LUFS")
        .filter(|v| v.is_finite())
        .ok_or(INVALID)?;
    let peak = reading(peak, "Peak:", "dBFS")
        .filter(|v| v.is_finite() || *v == f64::NEG_INFINITY)
        .ok_or(INVALID)?;
    if level <= -70. || !peak.is_finite() {
        return Ok(None);
    }
    Ok(Some((level, hundredths(peak + 0.05))))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn silence_empty_multiple_and_surround_tracks_are_never_boosted() {
        for tracks in [
            r#"[]"#,
            r#"[{"channels":6}]"#,
            r#"[{"channels":1},{"channels":2}]"#,
        ] {
            assert_eq!(
                supported(format!(r#"{{"streams":{tracks}}}"#).as_bytes()),
                Some(false)
            );
        }
        assert_eq!(supported(br#"{"streams":[{"channels":2}]}"#), Some(true));
        assert_eq!(supported(b"bad input"), None);
        assert_eq!(
            summary(b"Integrated loudness:\n I: -70.0 LUFS\nTrue peak:\n Peak: -inf dBFS"),
            Ok(None)
        );
        assert!(summary(b"Integrated loudness:\n I: -18.0 LUFS\nTrue peak:\n Peak:").is_err());
        assert_eq!(gain(-24., -4.95), 2.95);
    }
}
