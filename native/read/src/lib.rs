#![forbid(unsafe_code)]
pub mod reader;
use std::ops::Range;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Form {
    Regular { limit: usize },
    Spliced,
}

#[derive(Debug, Eq, PartialEq)]
pub enum RangeError {
    Malformed(&'static str),
    Unsatisfiable,
}

/// 半开区间。空列表表示按原协议发送整份 200，即使 206 覆盖整个文件也不能折叠。
pub fn parse(raw: &str, size: u64, form: Form) -> Result<Vec<Range<u64>>, RangeError> {
    match form {
        Form::Regular { limit } => regular(raw, size, limit),
        Form::Spliced => spliced(raw.trim(), size),
    }
}

fn regular(raw: &str, size: u64, limit: usize) -> Result<Vec<Range<u64>>, RangeError> {
    use RangeError::*;
    let (unit, values) = raw
        .split_once('=')
        .ok_or(Malformed("Malformed range header."))?;
    if !unit.trim().eq_ignore_ascii_case("bytes") {
        return Err(Malformed("Only support bytes range"));
    }
    if values.split(',').count() > limit {
        return Ok(Vec::new());
    }
    let mut ranges = Vec::new();
    for part in values.split(',') {
        let Some((first, last)) = part.trim().split_once('-') else {
            continue;
        };
        let Some(range) = interval(first.trim(), last.trim(), size) else {
            continue;
        };
        if range.start >= size {
            return Err(Unsatisfiable);
        }
        ranges.push(range);
    }
    if ranges.is_empty() {
        return Err(Malformed("Range header: range must be requested"));
    }
    if ranges.iter().any(Range::is_empty) {
        return Err(Malformed("Range header: start must be less than end"));
    }
    ranges.sort_unstable_by_key(|r| r.start);
    let mut merged: Vec<Range<u64>> = Vec::with_capacity(ranges.len());
    for range in ranges {
        if let Some(previous) = merged.last_mut()
            && previous.end >= range.start
        {
            previous.end = previous.end.max(range.end);
        } else {
            merged.push(range);
        }
    }
    Ok(merged)
}

fn spliced(raw: &str, size: u64) -> Result<Vec<Range<u64>>, RangeError> {
    let Some(value) = raw.strip_prefix("bytes=").filter(|s| !s.contains(',')) else {
        return Ok(Vec::new());
    };
    let (first, last) = value.split_once('-').unwrap_or((value, ""));
    let Some(range) = interval(first, last, size) else {
        return Ok(Vec::new());
    };
    if first.is_empty() && range.start == size {
        return Ok(Vec::new());
    }
    if range.is_empty() {
        return Err(RangeError::Unsatisfiable);
    }
    Ok(std::iter::once(range).collect())
}

fn interval(first: &str, last: &str, size: u64) -> Option<Range<u64>> {
    let negative = last.trim().strip_prefix('-');
    if first.is_empty() {
        // 负后缀和零后缀在普通文件上不可满足，在虚拟文件上都按整份发送。
        let length = match negative {
            Some(raw) => digits(raw).map(|_| 0)?,
            None => number(last)?,
        };
        return Some(size.saturating_sub(length)..size);
    }
    let end = if last.is_empty() {
        size
    } else if let Some(raw) = negative {
        if digits(raw)? == 0 { size.min(1) } else { 0 }
    } else {
        size.min(number(last)?.saturating_add(1))
    };
    Some(number(first)?..end)
}

// 与原解析器一样，超出文件坐标的合法大数用于裁剪或拒绝，不能因 u64 溢出变成全量响应。
fn number(raw: &str) -> Option<u64> {
    let s = raw.trim();
    digits(s.strip_prefix('+').unwrap_or(s))
}

fn digits(digits: &str) -> Option<u64> {
    let mut value = 0_u64;
    let mut count = 0;
    let mut previous_digit = false;
    for byte in digits.bytes() {
        match byte {
            b'0'..=b'9' => {
                value = value
                    .saturating_mul(10)
                    .saturating_add((byte - b'0').into());
                count += 1;
                previous_digit = true;
            }
            b'_' if previous_digit => previous_digit = false,
            _ => return None,
        }
    }
    (previous_digit && count <= 4300).then_some(value)
}

/// SMB (including the FFmpeg bridge) accepts exactly one explicit byte-range.
pub fn smb_range(raw: &str, size: u64) -> Result<Option<Range<u64>>, RangeError> {
    if raw.is_empty() {
        return Ok(None);
    }
    raw.strip_prefix("bytes=")
        .and_then(|value| value.split_once('-'))
        .and_then(|(first, last)| interval(first, last, size))
        .filter(|range| !range.is_empty())
        .map(Some)
        .ok_or(RangeError::Unsatisfiable)
}

/// Return the original line without normalizing signed query strings. URL policy stays at the HTTP boundary.
pub fn pointer(content: &[u8]) -> Result<Option<&str>, std::str::Utf8Error> {
    let text = std::str::from_utf8(content.strip_prefix(b"\xef\xbb\xbf").unwrap_or(content))?;
    let mut lines = text
        .split([
            '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
        ])
        .map(|line| line.trim_matches(|ch: char| ch.is_whitespace() || ch == '\x1f'))
        .filter(|line| !line.is_empty() && !line.starts_with('#'));
    let first = lines.next();
    Ok(if lines.next().is_none() { first } else { None })
}

#[cfg(test)]
mod tests;
