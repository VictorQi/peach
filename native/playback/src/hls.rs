use std::fmt::Write;

pub type Plan = Vec<(f64, f64)>;
// Bound the plan even when container metadata declares a nonsensical duration.
pub const MAX_SEGMENTS: usize = 131_072;
const MANIFEST_BYTES: usize = 32 * 1024 * 1024;

/// None denotes a new keyframe at the beginning of each encoded slice.
/// An empty keyframe index is insufficient evidence for a copy plan.
pub fn plan(points: Option<&[f64]>, duration: f64, target: f64) -> Plan {
    let mut result = Vec::new();
    if !duration.is_finite() || !target.is_finite() || duration <= 0.0 || target <= 0.0 {
        return result;
    }
    let Some(points) = points else {
        let count = (duration / target).ceil();
        if count > MAX_SEGMENTS as f64 {
            return result;
        }
        for index in 0..count as usize {
            let begin = index as f64 * target;
            let length = (duration - begin).min(target);
            if length > 0.0 {
                result.push((begin, length));
            }
        }
        return result;
    };
    let mut usable = false;
    let mut begin = 0.0;
    for &at in points {
        if !(0.0..duration).contains(&at) {
            continue;
        }
        usable = true;
        if at - begin >= target {
            if result.len() >= MAX_SEGMENTS - 1 {
                return Vec::new();
            }
            result.push((begin, at - begin));
            begin = at;
        }
    }
    if usable {
        result.push((begin, duration - begin));
    }
    result
}

pub fn playlist(entries: &[(f64, String)]) -> Option<String> {
    if entries.is_empty() || entries.len() > MAX_SEGMENTS {
        return None;
    }
    let mut maximum = 0f64;
    let mut bytes = 160usize;
    for (seconds, url) in entries {
        if !seconds.is_finite()
            || *seconds <= 0.0
            || url.is_empty()
            || url.contains(['\r', '\n', '\0'])
        {
            return None;
        }
        bytes = bytes.checked_add(url.len())?.checked_add(40)?;
        if bytes > MANIFEST_BYTES {
            return None;
        }
        maximum = maximum.max(*seconds);
    }
    let target = maximum.round_ties_even().max(1.0);
    let mut out = String::with_capacity(bytes);
    writeln!(out,"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:{target:.0}\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-MEDIA-SEQUENCE:0").ok()?;
    for (seconds, url) in entries {
        writeln!(out, "#EXTINF:{seconds:.3},\n{url}").ok()?;
        if out.len() > MANIFEST_BYTES {
            return None;
        }
    }
    out.push_str("#EXT-X-ENDLIST\n");
    Some(out)
}
