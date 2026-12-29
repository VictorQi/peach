//! Only the local image rendition of an HLS playlist can supply preview frames.
use super::{
    MAX_FRAMES, MAX_INDEX, grid, text,
    vtt::{Cue, image_path, local_path},
};
use std::collections::HashMap;
use std::path::Path;

fn attributes(mut input: &str) -> Option<HashMap<&str, &str>> {
    let mut values = HashMap::new();
    while !input.is_empty() {
        let (key, field) = input.trim_start().split_once('=')?;
        let (value, rest) = if let Some(body) = field.strip_prefix('"') {
            let (quoted, tail) = body.split_once('"')?;
            (
                quoted,
                if tail.is_empty() {
                    ""
                } else {
                    tail.strip_prefix(',')?
                },
            )
        } else {
            field.split_once(',').unwrap_or((field, ""))
        };
        if key.is_empty()
            || key.contains(',')
            || values.len() >= 64
            || values.insert(key, value).is_some()
        {
            return None;
        }
        input = rest;
    }
    Some(values)
}

fn pair(value: &str) -> Option<(u32, u32)> {
    let (x, y) = value.split_once('x')?;
    Some((x.parse().ok()?, y.parse().ok()?))
}

pub fn read(root: &Path, path: &Path) -> Option<Vec<Cue>> {
    // A master may choose a nested image rendition. Bound cumulative work as well as recursion.
    let mut remaining = 64;
    playlist(root, path, 0, &mut remaining)
}

fn playlist(root: &Path, path: &Path, depth: usize, remaining: &mut usize) -> Option<Vec<Cue>> {
    if depth > 2 || *remaining == 0 {
        return None;
    }
    *remaining -= 1;
    let body = text(root, path, MAX_INDEX).ok()?;
    let base = path.parent()?;
    let mut lines = body.lines().map(str::trim).filter(|line| !line.is_empty());
    if lines.next()? != "#EXTM3U" {
        return None;
    }
    for line in lines.clone() {
        if let Some(raw) = line.strip_prefix("#EXT-X-IMAGE-STREAM-INF:") {
            let attrs = attributes(raw)?;
            let child = local_path(base, attrs.get("URI")?)?;
            if let Some(frames) = playlist(root, &child, depth + 1, remaining) {
                return Some(frames);
            }
        }
    }
    let mut frames = Vec::new();
    let mut duration = None;
    let mut tile = None;
    let mut tiled = None;
    let mut start = 0.;
    let mut images = false;
    let mut ended = false;
    for line in lines {
        match line.split_once(':').unwrap_or((line, "")) {
            ("#EXT-X-IMAGES-ONLY", _) => images = true,
            ("#EXT-X-ENDLIST", _) => ended = true,
            ("#EXT-X-GAP" | "#EXT-X-BYTERANGE", _) => return None,
            ("#EXT-X-KEY", attrs) => {
                if *attributes(attrs)?.get("METHOD")? != "NONE" {
                    return None;
                }
            }
            ("#EXTINF", value) => {
                if duration.is_some() {
                    return None;
                }
                let seconds = value.split(',').next()?.trim().parse::<f64>().ok()?;
                if !seconds.is_finite() || seconds <= 0. {
                    return None;
                }
                duration = Some(seconds);
            }
            ("#EXT-X-TILES", attrs) => {
                if tile.is_some() {
                    return None;
                }
                let attrs = attributes(attrs)?;
                let (w, h) = pair(attrs.get("RESOLUTION")?)?;
                let (columns, rows) = pair(attrs.get("LAYOUT")?)?;
                let step = attrs.get("DURATION")?.parse::<f64>().ok()?;
                tile = Some((step, (columns, rows, w, h)));
            }
            _ if line.starts_with('#') => {}
            _ => {
                if tiled.is_some_and(|was| was != tile.is_some()) || frames.len() == MAX_FRAMES {
                    return None;
                }
                tiled = Some(tile.is_some());
                let image = image_path(base, line)?;
                let end = start + duration.take()?;
                if let Some((step, layout)) = tile.take() {
                    if end - start > step * f64::from(layout.0) * f64::from(layout.1) + 1e-6 {
                        return None;
                    }
                    let slots = grid(start, end, step, layout)?;
                    if frames.len() + slots.len() > MAX_FRAMES {
                        return None;
                    }
                    frames.extend(
                        slots
                            .into_iter()
                            .map(|(a, b, rect)| (a, b, image.clone(), Some(rect))),
                    );
                } else {
                    frames.push((start, end, image, None));
                }
                start = end;
            }
        }
    }
    (images && ended && duration.is_none() && tile.is_none() && !frames.is_empty())
        .then_some(frames)
}
