//! MP4 repair decisions. Only metadata is rebuilt. Sample bytes stay in the media file.
mod boxes;
pub use boxes::{Inspection, inspect, rebuild};

type Result<T> = std::result::Result<T, &'static str>;
const INVALID: &str = "sttsLengthMismatch";
const MAX_SAMPLES: usize = 4_000_000;
const HEADER_LIMIT: usize = 64 << 20;

fn bytes<const N: usize>(data: &[u8], pos: usize) -> Result<[u8; N]> {
    data.get(pos..pos.checked_add(N).ok_or(INVALID)?)
        .and_then(|b| b.try_into().ok())
        .ok_or(INVALID)
}

fn word(data: &[u8], pos: usize) -> Result<u32> {
    Ok(u32::from_be_bytes(bytes(data, pos)?))
}

pub fn decode(data: &[u8]) -> Result<Vec<u64>> {
    let count = word(data, 4)? as usize;
    if count == 0 || data.len() > HEADER_LIMIT || data.len() != 8 + count * 8 || word(data, 0)? != 0
    {
        return Err(INVALID);
    }
    let mut total = 0usize;
    for entry in data[8..].as_chunks::<8>().0 {
        let run = word(entry, 0)? as usize;
        if run == 0 || run > MAX_SAMPLES - total {
            return Err(INVALID);
        }
        total += run;
    }
    let mut times = Vec::with_capacity(total);
    let mut elapsed = 0u64;
    for entry in data[8..].as_chunks::<8>().0 {
        let delta = u64::from(word(entry, 4)?);
        for _ in 0..word(entry, 0)? {
            times.push(elapsed);
            elapsed += delta;
        }
    }
    Ok(times)
}

/// Frame decoder output is in presentation order. A single DTS must identify
/// precisely one sample. Unrecoverable timestamps are not guessed.
pub fn rank(times: &[u64], output: &[u8], allowed: usize) -> Result<(Vec<usize>, Vec<usize>)> {
    if times.len() > MAX_SAMPLES || times.is_empty() || times.windows(2).any(|p| p[0] >= p[1]) {
        return Err("duplicateDts");
    }
    let mut ranks = vec![usize::MAX; times.len()];
    let data = std::str::from_utf8(output).map_err(|_| "frameWithoutTimestamp")?;
    for (index, line) in data.lines().enumerate() {
        let value = line
            .trim()
            .trim_end_matches(',')
            .parse::<u64>()
            .map_err(|_| "frameWithoutTimestamp")?;
        let pos = times
            .binary_search(&value)
            .map_err(|_| "timestampNotInStts")?;
        if ranks[pos] != usize::MAX {
            return Err("frameOutputTwice");
        }
        ranks[pos] = index;
    }
    let mut missing = Vec::new();
    for (index, value) in ranks.iter().enumerate() {
        if *value == usize::MAX {
            if missing.len() >= allowed.min(3) {
                return Err("frameCountMismatch");
            }
            missing.push(index);
        }
    }
    for &lost in &missing {
        let position = ranks[lost + 1..]
            .iter()
            .copied()
            .find(|&r| r != usize::MAX)
            .unwrap_or_else(|| ranks.iter().filter(|&&r| r != usize::MAX).count());
        for value in &mut ranks {
            if *value != usize::MAX && *value >= position {
                *value += 1;
            }
        }
        ranks[lost] = position;
    }
    Ok((ranks, missing))
}

#[derive(Debug)]
pub struct Timing {
    pub ctts: Vec<u8>,
    pub shift: u64,
    pub tolerance: u64,
}

pub fn timing(times: &[u64], rank: &[usize]) -> Result<Timing> {
    let n = times.len();
    if n == 0 || n > MAX_SAMPLES || n != rank.len() {
        return Err(INVALID);
    }
    let mut seen = vec![false; n];
    let mut shift = 0u64;
    let mut gap = None;
    for (i, &r) in rank.iter().enumerate() {
        if r >= n || seen[r] {
            return Err("frameOutputTwice");
        }
        seen[r] = true;
        if i > 0 {
            if times[i] <= times[i - 1] {
                return Err("duplicateDts");
            }
            let diff = times[i] - times[i - 1];
            gap = Some(gap.map_or(diff, |g: u64| g.min(diff)));
        }
        shift = shift.max(times[i].saturating_sub(times[r]));
    }
    if shift == 0 {
        return Err("nothingToRepair");
    }
    let mut ctts = vec![0u8; 8];
    let mut last = None;
    let mut run = 0u32;
    for (i, &r) in rank.iter().enumerate() {
        let offset = u32::try_from(i128::from(times[r]) - i128::from(times[i]) + i128::from(shift))
            .map_err(|_| INVALID)?;
        if last == Some(offset) {
            run += 1;
            let index = ctts.len() - 8;
            ctts[index..index + 4].copy_from_slice(&run.to_be_bytes());
        } else {
            run = 1;
            ctts.extend(run.to_be_bytes());
            ctts.extend(offset.to_be_bytes());
            last = Some(offset);
        }
    }
    let count = (ctts.len() / 8 - 1) as u32;
    ctts[4..8].copy_from_slice(&count.to_be_bytes());
    Ok(Timing {
        ctts,
        shift,
        tolerance: gap.unwrap_or(0) / 2,
    })
}

pub fn edits(payload: Option<&[u8]>, shift: u64, duration: u64, tolerance: u64) -> Result<Vec<u8>> {
    if let Some(data) = payload.filter(|p| p.len() >= 8) {
        let count = word(data, 4)? as usize;
        let width = if data[0] == 1 { 20 } else { 12 };
        let length = 8 + count * width;
        if count > 0 && length <= data.len() && length <= HEADER_LIMIT {
            let mut out = data[..length].to_vec();
            for row in out[8..].chunks_exact_mut(width) {
                let start = if width == 20 {
                    i64::from_be_bytes(bytes(row, 8)?)
                } else {
                    i64::from(i32::from_be_bytes(bytes(row, 4)?))
                };
                if start >= 0 && (start as u64).abs_diff(shift) > tolerance {
                    let adjusted = i128::from(start) + i128::from(shift);
                    if width == 20 {
                        row[8..16].copy_from_slice(
                            &i64::try_from(adjusted).map_err(|_| INVALID)?.to_be_bytes(),
                        );
                    } else {
                        row[4..8].copy_from_slice(
                            &i32::try_from(adjusted).map_err(|_| INVALID)?.to_be_bytes(),
                        );
                    }
                }
            }
            return Ok(out);
        }
    }
    let duration = u32::try_from(duration).map_err(|_| "trackDurationUnknown")?;
    let start = i32::try_from(shift).map_err(|_| INVALID)?;
    let mut out = Vec::with_capacity(20);
    for field in [0, 1, duration, start as u32, 1 << 16] {
        out.extend(field.to_be_bytes());
    }
    Ok(out)
}

pub fn acceptable(video: f64, audio: Option<f64>, errors: i64, maximum: i64, drift: f64) -> bool {
    video.is_finite()
        && video >= 1.0
        && (0..=maximum).contains(&errors)
        && audio.is_none_or(|a| a.is_finite() && a >= 0.0 && (a - video).abs() <= drift * video)
}

pub fn references(target: &str, candidates: Vec<(String, bool)>, limit: usize) -> Vec<usize> {
    let mut keys: Vec<_> = candidates.iter().map(|(s, _)| s.as_str()).collect();
    keys.push(target);
    keys.sort_unstable();
    keys.dedup();
    let position = keys.partition_point(|&key| key < target);
    let mut indexes: Vec<_> = (0..candidates.len())
        .filter(|&i| candidates[i].0 != target)
        .collect();
    indexes.sort_by_cached_key(|&i| {
        let (key, local) = &candidates[i];
        (
            !local,
            keys.partition_point(|&k| k < key.as_str())
                .abs_diff(position),
        )
    });
    indexes.truncate(limit);
    indexes
}

pub const LEDGER_MATCH: &str =
    "SELECT 1 FROM asset WHERE id=? AND path=? AND disposal IS NULL AND medium='video'";
pub const REPLACED: &str = "UPDATE asset SET size=?,mtime=?,hash=NULL,hash_kind=NULL WHERE id=? AND path=? AND disposal IS NULL AND medium='video'";

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ctts_and_edit_list_preserve_the_exact_time_of_each_frame() {
        for n in 2..=128usize {
            let times: Vec<_> = (0..n as u64).map(|i| i * i * 43).collect();
            let rank: Vec<_> = (0..n).rev().collect();
            let t = timing(&times, &rank).unwrap();
            let mut displayed = Vec::new();
            for row in t.ctts[8..].as_chunks::<8>().0 {
                for _ in 0..word(row, 0).unwrap() {
                    displayed
                        .push(times[displayed.len()] + u64::from(word(row, 4).unwrap()) - t.shift);
                }
            }
            assert_eq!(displayed, times.iter().rev().copied().collect::<Vec<_>>());
            let elst = edits(None, t.shift, 1000, t.tolerance).unwrap();
            assert_eq!(
                elst,
                edits(Some(&elst), t.shift, 1000, t.tolerance).unwrap()
            );
        }
    }

    #[test]
    fn malformed_boxes_cannot_drive_unbounded_nesting_or_sample_expansion() {
        let mut payload = b"\0\0\0\x08free".to_vec();
        for _ in 0..24 {
            let mut next = ((payload.len() + 8) as u32).to_be_bytes().to_vec();
            next.extend(b"moov");
            next.extend(payload);
            assert!(inspect(&next, 8).is_err());
            payload = next;
        }
        assert!(decode(&[0, 0, 0, 0, 0, 0, 0, 1, 255, 255, 255, 255, 0, 0, 0, 1]).is_err());
        let mut seed = 0x0444_a76d_u32;
        for size in 0..4096 {
            let mut body = Vec::with_capacity(size + 8);
            body.extend(((size + 8) as u32).to_be_bytes());
            body.extend(b"moov");
            for _ in 0..size {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                body.push((seed >> 24) as u8);
            }
            let _ = inspect(&body, 8);
            let _ = rebuild(&body, 8, true, &[], &[]);
        }
    }

    #[test]
    fn duplicate_unknown_or_missing_frames_do_not_produce_an_order() {
        for raw in ["0\n0", "bad", "0\n8", "0", "0\nN/A"] {
            assert!(rank(&[0, 4], raw.as_bytes(), 0).is_err());
        }
        assert_eq!(
            rank(&[0, 4, 8, 12], b"0\n8\n12\n4\n", 0).unwrap().0,
            [0, 3, 1, 2]
        );
    }
}
