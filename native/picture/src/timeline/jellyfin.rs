//! Local Jellyfin trickplay directories, with the player's estimated ten-second fallback.
use super::{MAX_FRAMES, MAX_INDEX, dimensions, grid, text, vtt::Cue};
use serde::Deserialize;
use std::path::{Path, PathBuf};

#[derive(Deserialize)]
#[serde(rename_all = "PascalCase")]
struct Metadata {
    interval: f64,
    thumbnail_count: u64,
    width: u32,
    tile_width: u32,
    tile_height: u32,
}

fn layout(name: &str) -> Option<(u32, u32, u32)> {
    let (width, grid) = name.split_once(" - ")?;
    let (columns, rows) = grid.split_once('x')?;
    if ![width, columns, rows]
        .iter()
        .all(|value| !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit()))
    {
        return None;
    }
    let (width, columns, rows) = (
        width.parse::<u32>().ok()?,
        columns.parse::<u32>().ok()?,
        rows.parse::<u32>().ok()?,
    );
    (width > 0 && columns > 0 && rows > 0 && columns.checked_mul(rows)? as usize <= MAX_FRAMES)
        .then_some((width, columns, rows))
}

pub fn read(root: &Path, path: &Path, duration: f64) -> Option<(Vec<Cue>, bool)> {
    if !duration.is_finite() || duration <= 0. {
        return None;
    }
    let (width, columns, rows) = layout(path.file_name()?.to_str()?)?;
    let capacity = u64::from(columns) * u64::from(rows);
    let folder = peach_read::reader::parent_beneath(root, &path.join("trickplay.json")).ok()?;
    let mut pages = Vec::<(u64, PathBuf)>::new();
    let mut metadata = None;
    for entry in folder.entries().ok()? {
        let entry = entry.ok()?;
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        if name == "trickplay.json" {
            if !entry.file_type().ok()?.is_file() {
                return None;
            }
            metadata = Some(path.join(name));
            continue;
        }
        let Some(number) = name.strip_suffix(".jpg") else {
            continue;
        };
        if number.is_empty() || !number.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        if pages.len() == MAX_FRAMES || !entry.file_type().ok()?.is_file() {
            return None;
        }
        pages.push((number.parse().ok()?, path.join(name)));
    }
    pages.sort_unstable_by_key(|p| p.0);
    if pages.is_empty() || pages.iter().enumerate().any(|(i, p)| p.0 != i as u64) {
        return None;
    }
    let (interval, count, estimated) = if let Some(name) = metadata {
        let data: Metadata = serde_json::from_str(&text(root, &name, MAX_INDEX).ok()?).ok()?;
        if (data.width, data.tile_width, data.tile_height) != (width, columns, rows) {
            return None;
        }
        (data.interval / 1000., data.thumbnail_count, false)
    } else {
        (10., (duration / 10.).ceil() as u64, true)
    };
    if interval <= 0.
        || !interval.is_finite()
        || count == 0
        || count > MAX_FRAMES as u64
        || count.div_ceil(capacity) != pages.len() as u64
    {
        return None;
    }
    let mut frames = Vec::with_capacity(count as usize);
    for (page, path) in pages {
        let (w, h) = dimensions(root, &path).ok()?;
        if w != width.checked_mul(columns)? || !h.is_multiple_of(rows) {
            return None;
        }
        let start = (page * capacity) as f64 * interval;
        let end = duration.min(count.min((page + 1) * capacity) as f64 * interval);
        let layout = (columns, rows, width, h / rows);
        for (start, end, area) in grid(start, end, interval, layout)? {
            frames.push((start, end, path.clone(), Some(area)));
        }
    }
    Some((frames, estimated))
}
