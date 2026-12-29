//! Relative image references and cue checks adapted from Peach Next for the original player.
use super::{MAX_FRAMES, Rect};
use std::path::{Path, PathBuf};

pub type Cue = (f64, f64, PathBuf, Option<Rect>);

fn percent_decode(value: &str) -> Option<String> {
    let mut bytes = Vec::with_capacity(value.len());
    let mut input = value.bytes();
    while let Some(byte) = input.next() {
        if byte == b'%' {
            let high = (input.next()? as char).to_digit(16)?;
            let low = (input.next()? as char).to_digit(16)?;
            bytes.push((high * 16 + low) as u8);
        } else {
            bytes.push(byte);
        }
    }
    String::from_utf8(bytes).ok()
}

// Resolve references relative to the movie directory, including a nested playlist's parent.
pub fn local_path(base: &Path, value: &str) -> Option<PathBuf> {
    if value.len() > 2048 || value.contains(['?', '#', '\\']) {
        return None;
    }
    let value = percent_decode(value)?;
    if value.starts_with('/')
        || value.contains(['\\', ':', '?'])
        || value.chars().any(char::is_control)
    {
        return None;
    }
    let mut path = PathBuf::new();
    for part in base.components() {
        match part {
            std::path::Component::CurDir => {}
            std::path::Component::Normal(name) => path.push(name),
            _ => return None,
        }
    }
    for part in value.split('/') {
        match part {
            "" | "." => {}
            ".." => {
                if !path.pop() {
                    return None;
                }
            }
            _ if part.len() <= 255 && !part.ends_with(['.', ' ']) => path.push(part),
            _ => return None,
        }
    }
    (path.components().count() <= 64).then_some(path)
}

pub(super) fn image_path(base: &Path, value: &str) -> Option<PathBuf> {
    let path = local_path(base, value)?;
    let extension = path.extension()?.to_str()?.to_ascii_lowercase();
    matches!(extension.as_str(), "jpg" | "jpeg" | "png" | "webp").then_some(path)
}

fn timestamp(value: &str) -> Option<u64> {
    let parts = value.splitn(4, ':').collect::<Vec<_>>();
    let (hours, minutes, seconds) = match parts.as_slice() {
        [minutes, seconds] => (0, *minutes, *seconds),
        [hours, minutes, seconds] if hours.bytes().all(|b| b.is_ascii_digit()) => {
            (hours.parse::<u64>().ok()?, *minutes, *seconds)
        }
        _ => return None,
    };
    let (seconds, millis) = seconds.split_once('.')?;
    if minutes.len() != 2
        || seconds.len() != 2
        || millis.len() != 3
        || ![minutes, seconds, millis]
            .iter()
            .all(|part| part.bytes().all(|b| b.is_ascii_digit()))
    {
        return None;
    }
    let minutes = minutes.parse::<u64>().ok()?;
    let seconds = seconds.parse::<u64>().ok()?;
    if minutes >= 60 || seconds >= 60 {
        return None;
    }
    let result = hours
        .checked_mul(3_600_000)?
        .checked_add(minutes * 60_000 + seconds * 1000 + millis.parse::<u64>().ok()?)?;
    Some(result)
}

fn pixel_crop(fragment: &str) -> Option<Rect> {
    let values = fragment.strip_prefix("xywh=")?;
    let mut fields = values.strip_prefix("pixel:").unwrap_or(values).split(',');
    let mut field = || {
        let value = fields.next()?;
        value
            .bytes()
            .all(|b| b.is_ascii_digit())
            .then(|| value.parse::<u32>().ok())?
    };
    let (x, y, w, h) = (field()?, field()?, field()?, field()?);
    x.checked_add(w)?;
    y.checked_add(h)?;
    (w != 0 && h != 0 && fields.next().is_none()).then_some((x, y, w, h))
}

fn cue(lines: &[&str]) -> Option<Cue> {
    let (timing, reference) = match lines {
        [timing, reference] => (*timing, *reference),
        [id, timing, reference] if !id.contains(" --> ") => (*timing, *reference),
        _ => return None,
    };
    let (start, end) = timing.split_once(" --> ")?;
    if end.contains(" --> ") {
        return None;
    }
    let start = timestamp(start)? as f64 / 1000.;
    let end = timestamp(end.split_whitespace().next()?)? as f64 / 1000.;
    let (name, fragment) = reference
        .trim()
        .split_once('#')
        .unwrap_or((reference.trim(), ""));
    let crop = if fragment.is_empty() {
        None
    } else {
        Some(pixel_crop(fragment)?)
    };
    let image = image_path(Path::new(""), name)?;
    (start < end).then_some((start, end, image, crop))
}

pub fn parse(input: &str) -> Option<Vec<Cue>> {
    if input.len() > super::MAX_INDEX {
        return None;
    }
    let text = input.replace("\r\n", "\n").replace('\r', "\n");
    let mut lines = text.lines();
    let header = lines.next()?;
    if header != "WEBVTT" && !header.starts_with("WEBVTT ") && !header.starts_with("WEBVTT\t") {
        return None;
    }
    let mut frames = Vec::new();
    let mut previous = 0.0;
    let mut block = Vec::with_capacity(3);
    let mut skip = true;
    for line in lines.chain(std::iter::once("")) {
        if line.trim().is_empty() {
            if !skip && !block.is_empty() {
                let item = cue(&block)?;
                if frames.len() == MAX_FRAMES || item.0 < previous {
                    return None;
                }
                previous = item.1;
                frames.push(item);
            }
            block.clear();
            skip = false;
        } else if !skip {
            if block.is_empty()
                && ["NOTE", "STYLE", "REGION", "WEBVTT"]
                    .iter()
                    .any(|tag| line.trim_start().starts_with(tag))
            {
                skip = true;
            } else if block.len() == 3 {
                return None;
            } else {
                block.push(if block.is_empty() {
                    line.trim_start()
                } else {
                    line
                });
            }
        }
    }
    (!frames.is_empty()).then_some(frames)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Component;

    #[test]
    fn decoded_references_are_confined_to_the_movie_directory() {
        for path in [
            "../a.jpg",
            "/a.jpg",
            "D%3a/elsewhere",
            "%2e%2e/a",
            "a%5cb.jpg",
            "x?query",
            "//relative",
            "h%00.jpg",
            "%ff",
            "a/../../end",
            "sub/../..",
            "%",
        ] {
            assert!(local_path(Path::new("."), path).is_none(), "{path}");
        }
        assert_eq!(
            local_path(Path::new("folder"), "../one%20frame.jpg"),
            Some("one frame.jpg".into())
        );
        assert!(local_path(Path::new("../outside"), "image.jpg").is_none());
        assert!(local_path(Path::new("/outside"), "image.jpg").is_none());
    }

    #[test]
    fn generated_timelines_cannot_escape_the_root_or_wrap_pixel_coordinates() {
        let tokens = [
            "aa", "b/", "../", "./", "%20", "%2f", "%2e", "%00", "%5c", "中", "?", ":", "//", "/",
            "#", "\n",
        ];
        let mut seed = 0x24119u32;
        let mut next = || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            seed >> 8
        };
        for step in 0..8192 {
            let mut body = String::new();
            for _ in 0..next() % 18 {
                body.push_str(tokens[next() as usize % tokens.len()]);
            }
            let x = if step % 3 == 0 {
                u32::MAX - next() % 5
            } else {
                next()
            };
            let y = next();
            let case =
                format!("WEBVTT\n\n00:00.001 --> 00:20.000\n{body}a.jpg#xywh={x},{y},10,2\n");
            if let Some(rows) = parse(&case) {
                assert_eq!(rows.len(), 1);
                let (from, to, path, crop) = &rows[0];
                assert!(from < to && *from >= 0.);
                assert!(
                    path.components()
                        .all(|part| matches!(part, Component::Normal(_)))
                );
                if let Some((x, y, w, h)) = crop {
                    assert!(x.checked_add(*w).is_some() && y.checked_add(*h).is_some());
                }
            }
        }
    }
}
