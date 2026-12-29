//! Static DASH thumbnail tiles only. External references and DTDs are not accepted.
use super::{
    MAX_FRAMES, MAX_INDEX, dimensions, grid, text,
    vtt::{Cue, image_path, local_path},
};
use roxmltree::{Document, Node, ParsingOptions};
use std::path::{Path, PathBuf};

const NS: &str = "urn:mpeg:dash:schema:mpd:2011";
const TILE: &str = "http://dashif.org/guidelines/thumbnail_tile";

fn child<'a, 'input>(node: Node<'a, 'input>, name: &str) -> Option<Node<'a, 'input>> {
    node.children().find(|n| n.has_tag_name((NS, name)))
}

fn base(node: Node, directory: &Path) -> Option<PathBuf> {
    match child(node, "BaseURL") {
        None => Some(directory.to_owned()),
        Some(item) => local_path(directory, item.text()?.trim()),
    }
}

fn duration(input: Option<&str>) -> Option<f64> {
    let Some(value) = input else { return Some(0.) };
    let mut raw = value.strip_prefix("PT")?;
    let mut total = 0.;
    for (suffix, scale) in [('H', 3600.), ('M', 60.), ('S', 1.)] {
        if let Some((part, rest)) = raw.split_once(suffix) {
            if !part.bytes().all(|b| b.is_ascii_digit() || b == b'.')
                || part.starts_with('.')
                || part.ends_with('.')
            {
                return None;
            }
            total += part.parse::<f64>().ok()? * scale;
            raw = rest;
        }
    }
    (raw.is_empty() && total.is_finite()).then_some(total)
}

fn number(node: Node, name: &str, fallback: i64) -> Option<i64> {
    match node.attribute(name) {
        None => Some(fallback),
        Some(value) => value.trim().parse().ok(),
    }
}

fn repeat_count(diff: f64, step: i64) -> Option<usize> {
    let count = (diff / step as f64).ceil();
    (count > 0. && count <= MAX_FRAMES as f64).then_some(count as usize)
}

fn segments(template: Node, until: f64) -> Option<Vec<(i64, i64)>> {
    let Some(timeline) = child(template, "SegmentTimeline") else {
        let step = number(template, "duration", 0)?;
        if step <= 0 {
            return None;
        }
        let count = repeat_count(until, step)?;
        return (0..count)
            .map(|i| Some((step.checked_mul(i as i64)?, step)))
            .collect();
    };
    let mut entries = timeline.children().filter(Node::is_element).peekable();
    let mut point = 0i64;
    let mut segments = Vec::new();
    while let Some(entry) = entries.next() {
        if !entry.has_tag_name((NS, "S")) {
            return None;
        }
        point = number(entry, "t", point)?;
        let step = number(entry, "d", 0)?;
        let repeat = number(entry, "r", 0)?;
        if point < 0 || step <= 0 || repeat < -1 {
            return None;
        }
        let count = if repeat == -1 {
            let next = if let Some(next) = entries.peek() {
                next.attribute("t")?.parse::<i64>().ok()? as f64
            } else {
                until
            };
            repeat_count(next - point as f64, step)?
        } else {
            usize::try_from(repeat.checked_add(1)?).ok()?
        };
        if count > MAX_FRAMES - segments.len() {
            return None;
        }
        for _ in 0..count {
            segments.push((point, step));
            point = point.checked_add(step)?;
        }
    }
    Some(segments)
}

fn render(mut pattern: &str, representation: Node, number: i64, time: i64) -> Option<String> {
    let mut out = String::new();
    while let Some((literal, rest)) = pattern.split_once('$') {
        out.push_str(literal);
        let (key, tail) = rest.split_once('$')?;
        let (key, width) = if let Some((key, format)) = key.split_once("%0") {
            let digits = format.strip_suffix('d')?;
            if digits.len() > 2 || !digits.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            (key, digits.parse::<usize>().ok()?)
        } else {
            (key, 0)
        };
        let value = match key {
            "Number" => number.to_string(),
            "Time" => time.to_string(),
            "RepresentationID" => representation
                .attribute("id")
                .unwrap_or_default()
                .to_owned(),
            "Bandwidth" => representation
                .attribute("bandwidth")
                .unwrap_or_default()
                .to_owned(),
            _ => return None,
        };
        if out.len() + width.max(value.len()) > 2048 || value.contains('$') {
            return None;
        }
        out.extend(std::iter::repeat_n('0', width.saturating_sub(value.len())));
        out.push_str(&value);
        pattern = tail;
    }
    out.push_str(pattern);
    (out.len() <= 2048).then_some(out)
}

fn layout(representation: Node, adaptation: Node) -> Option<(u32, u32)> {
    let property = representation
        .children()
        .chain(adaptation.children())
        .find(|item| {
            (item.has_tag_name((NS, "EssentialProperty"))
                || item.has_tag_name((NS, "SupplementalProperty")))
                && item.attribute("schemeIdUri") == Some(TILE)
        });
    let Some(item) = property else {
        return Some((1, 1));
    };
    let (x, y) = item.attribute("value")?.split_once('x')?;
    if !x.bytes().chain(y.bytes()).all(|c| c.is_ascii_digit()) {
        return None;
    }
    let columns = x.parse::<u32>().ok()?;
    let rows = y.parse::<u32>().ok()?;
    let size = columns.checked_mul(rows)?;
    (size > 0 && size as usize <= MAX_FRAMES).then_some((columns, rows))
}

fn representation(
    root: &Path,
    parent: &Path,
    item: Node,
    adaptation: Node,
    start: f64,
    duration: f64,
) -> Option<Vec<Cue>> {
    let (columns, rows) = layout(item, adaptation)?;
    let template =
        child(item, "SegmentTemplate").or_else(|| child(adaptation, "SegmentTemplate"))?;
    let scale = number(template, "timescale", 1)?;
    let offset = number(template, "presentationTimeOffset", 0)?;
    if scale <= 0 {
        return None;
    }
    let segments = segments(template, duration * scale as f64 + offset as f64)?;
    let slots = (columns * rows) as usize;
    if segments.is_empty() || segments.len() > MAX_FRAMES / slots {
        return None;
    }
    let first = number(template, "startNumber", 1)?;
    let directory = base(item, parent)?;
    let mut frames = Vec::new();
    for (index, (stamp, step)) in segments.into_iter().enumerate() {
        let name = render(
            template.attribute("media")?,
            item,
            first.checked_add(index as i64)?,
            stamp,
        )?;
        let target = image_path(&directory, &name)?;
        let (w, h) = dimensions(root, &target).ok()?;
        if !w.is_multiple_of(columns) || !h.is_multiple_of(rows) {
            return None;
        }
        let point = start + stamp.checked_sub(offset)? as f64 / scale as f64;
        let span = step as f64 / scale as f64;
        if point + span <= start || point >= start + duration {
            continue;
        }
        let layout = (columns, rows, w / columns, h / rows);
        for (a, b, rect) in grid(
            point,
            (start + duration).min(point + span),
            span / slots as f64,
            layout,
        )? {
            if b > start {
                frames.push((a.max(start), b, target.clone(), Some(rect)));
            }
        }
    }
    Some(frames)
}

fn period(root: &Path, directory: &Path, node: Node, start: f64, length: f64) -> Option<Vec<Cue>> {
    let directory = base(node, directory)?;
    for adaptation in node
        .children()
        .filter(|n| n.has_tag_name((NS, "AdaptationSet")))
    {
        if adaptation.attribute("contentType") != Some("image")
            && !adaptation
                .attribute("mimeType")
                .is_some_and(|name| name.starts_with("image/"))
        {
            continue;
        }
        let parent = base(adaptation, &directory)?;
        for item in adaptation
            .children()
            .filter(|n| n.has_tag_name((NS, "Representation")))
        {
            if let Some(images) = representation(root, &parent, item, adaptation, start, length) {
                return Some(images);
            }
        }
    }
    Some(Vec::new())
}

pub fn read(root: &Path, path: &Path) -> Option<Vec<Cue>> {
    let body = text(root, path, MAX_INDEX).ok()?;
    let document = Document::parse_with_options(
        &body,
        ParsingOptions {
            allow_dtd: false,
            nodes_limit: 10 * MAX_FRAMES as u32,
            entity_resolver: None,
        },
    )
    .ok()?;
    let mpd = document.root_element();
    if !mpd.has_tag_name((NS, "MPD")) || mpd.attribute("type").unwrap_or("static") != "static" {
        return None;
    }
    let total = duration(mpd.attribute("mediaPresentationDuration"))?;
    let directory = base(mpd, path.parent()?)?;
    let mut periods = mpd
        .children()
        .filter(|n| n.has_tag_name((NS, "Period")))
        .peekable();
    let mut end = 0.;
    let mut frames = Vec::new();
    while let Some(node) = periods.next() {
        let start = if let Some(value) = node.attribute("start") {
            duration(Some(value))?
        } else {
            end
        };
        let mut length = duration(node.attribute("duration"))?;
        if length == 0. {
            let next = periods.peek().and_then(|n| n.attribute("start"));
            let boundary = if next.is_some() {
                duration(next)?
            } else {
                total
            };
            length = boundary - start;
        }
        if length <= 0. {
            return None;
        }
        end = start + length;
        let items = period(root, &directory, node, start, length)?;
        if items.len() > MAX_FRAMES - frames.len() {
            return None;
        }
        frames.extend(items);
    }
    (!frames.is_empty()).then_some(frames)
}
