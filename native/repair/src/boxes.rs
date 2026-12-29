use super::{HEADER_LIMIT, INVALID, Result, bytes, word};
use std::borrow::Cow;

const BAD: &str = "rebuiltHeaderLengthMismatch";
const TABLE: &str = "videoSampleTableMissing";

struct Atom<'a> {
    kind: [u8; 4],
    body: Body<'a>,
}
enum Body<'a> {
    Data(Cow<'a, [u8]>),
    Children(Vec<Atom<'a>>),
}

impl<'a> Atom<'a> {
    fn leaf(kind: [u8; 4], data: &'a [u8]) -> Self {
        Self {
            kind,
            body: Body::Data(Cow::Borrowed(data)),
        }
    }
    fn children(&self) -> &[Self] {
        match &self.body {
            Body::Children(rows) => rows,
            Body::Data(_) => &[],
        }
    }
    fn children_mut(&mut self) -> Result<&mut Vec<Self>> {
        match &mut self.body {
            Body::Children(rows) => Ok(rows),
            Body::Data(_) => Err(TABLE),
        }
    }
    fn find(&self, kind: &[u8; 4]) -> Option<&Self> {
        self.children().iter().find(|c| &c.kind == kind)
    }
    fn find_mut(&mut self, kind: &[u8; 4]) -> Result<&mut Self> {
        self.children_mut()?
            .iter_mut()
            .find(|c| &c.kind == kind)
            .ok_or(TABLE)
    }
    fn data(&self) -> Option<&[u8]> {
        match &self.body {
            Body::Data(bytes) => Some(bytes),
            Body::Children(_) => None,
        }
    }
    fn child_data(&self, kind: &[u8; 4]) -> Option<&[u8]> {
        self.find(kind)?.data()
    }
    fn encode(&self, out: &mut Vec<u8>) -> Result<()> {
        let start = out.len();
        out.extend([0; 4]);
        out.extend(self.kind);
        match &self.body {
            Body::Data(data) => out.extend_from_slice(data),
            Body::Children(rows) => {
                for child in rows {
                    child.encode(out)?;
                }
            }
        }
        if out.len() > HEADER_LIMIT {
            return Err(BAD);
        }
        let length = (out.len() - start) as u32;
        out[start..start + 4].copy_from_slice(&length.to_be_bytes());
        Ok(())
    }
    fn shift(&mut self, delta: i64) -> Result<()> {
        if delta == 0 {
            return Ok(());
        }
        let raw = match &mut self.body {
            Body::Children(rows) => {
                return rows.iter_mut().try_for_each(|child| child.shift(delta));
            }
            Body::Data(data) => data,
        };
        let width = match &self.kind {
            b"co64" => 8,
            b"stco" => 4,
            _ => return Ok(()),
        };
        let count = word(raw, 4)? as usize;
        if count != (raw.len() - 8) / width || (raw.len() - 8) % width != 0 {
            return Err(BAD);
        }
        for chunk in raw.to_mut()[8..].chunks_exact_mut(width) {
            if width == 4 {
                let moved = i64::from(word(chunk, 0)?) + delta;
                chunk.copy_from_slice(
                    &u32::try_from(moved)
                        .map_err(|_| "offsetNeedsCo64")?
                        .to_be_bytes(),
                );
            } else {
                let moved = u64::from_be_bytes(bytes(chunk, 0)?)
                    .checked_add_signed(delta)
                    .ok_or(BAD)?;
                chunk.copy_from_slice(&moved.to_be_bytes());
            }
        }
        Ok(())
    }
}

fn parse<'a>(mut data: &'a [u8], depth: usize, left: &mut usize) -> Result<Vec<Atom<'a>>> {
    if depth > 12 {
        return Err(BAD);
    }
    let mut rows = Vec::new();
    while !data.is_empty() {
        *left = left.checked_sub(1).ok_or(BAD)?;
        let kind = bytes::<4>(data, 4)?;
        let (size, header) = match word(data, 0)? {
            0 => (data.len(), 8),
            1 => (
                usize::try_from(u64::from_be_bytes(bytes(data, 8)?)).map_err(|_| BAD)?,
                16,
            ),
            size => (size as usize, 8),
        };
        let payload = data.get(header..size).ok_or(BAD)?;
        let atom = match &kind {
            b"moov" | b"trak" | b"mdia" | b"minf" | b"stbl" | b"edts" => Atom {
                kind,
                body: Body::Children(parse(payload, depth + 1, left)?),
            },
            _ => Atom::leaf(kind, payload),
        };
        rows.push(atom);
        data = &data[size..];
    }
    Ok(rows)
}

fn tree(data: &[u8], body: usize) -> Result<(Atom<'_>, usize)> {
    if data.len() > HEADER_LIMIT || !matches!(body, 8 | 16) || data.get(4..8) != Some(b"moov") {
        return Err(BAD);
    }
    let mut budget = 262_144;
    let root = Atom {
        kind: *b"moov",
        body: Body::Children(parse(data.get(body..).ok_or(BAD)?, 0, &mut budget)?),
    };
    let index = root
        .children()
        .iter()
        .position(|a| {
            &a.kind == b"trak"
                && a.find(b"mdia")
                    .and_then(|mdia| mdia.child_data(b"hdlr"))
                    .and_then(|h| h.get(8..12))
                    == Some(b"vide")
        })
        .ok_or(TABLE)?;
    Ok((root, index))
}

fn duration(data: &[u8]) -> Result<u64> {
    if data.first() == Some(&1) {
        Ok(u64::from_be_bytes(bytes(data, 24)?))
    } else {
        Ok(u64::from(word(data, 16)?))
    }
}

fn scale(data: &[u8]) -> Result<u64> {
    Ok(u64::from(word(
        data,
        if data.first() == Some(&1) { 20 } else { 12 },
    )?))
}

fn segment_duration(root: &Atom<'_>, track: &Atom<'_>, media: &Atom<'_>) -> Result<u64> {
    if let Some(header) = track.child_data(b"tkhd").filter(|h| !h.is_empty()) {
        let d = duration(header)?;
        if d != 0 {
            return Ok(d);
        }
    }
    let unknown = "trackDurationUnknown";
    let movie = root.child_data(b"mvhd").ok_or(unknown)?;
    let header = media.child_data(b"mdhd").ok_or(unknown)?;
    let units = scale(header)?;
    if units == 0 {
        return Err("zeroTimescale");
    }
    let time = u128::from(duration(header)?) * u128::from(scale(movie)?) / u128::from(units);
    u64::try_from(time).map_err(|_| unknown)
}

pub struct Inspection {
    pub stts: Vec<u8>,
    pub edits: Option<Vec<u8>>,
    pub duration: u64,
}

pub fn inspect(data: &[u8], body: usize) -> Result<Inspection> {
    let (root, index) = tree(data, body)?;
    let track = &root.children()[index];
    let media = track.find(b"mdia").ok_or(TABLE)?;
    let table = media
        .find(b"minf")
        .and_then(|m| m.find(b"stbl"))
        .ok_or(TABLE)?;
    if table.find(b"ctts").is_some() {
        return Err("cttsPresent");
    }
    let stts = table
        .child_data(b"stts")
        .ok_or("videoSttsMissing")?
        .to_vec();
    let edits = track
        .find(b"edts")
        .and_then(|node| node.child_data(b"elst"))
        .map(<[u8]>::to_vec);
    Ok(Inspection {
        stts,
        edits,
        duration: segment_duration(&root, track, media)?,
    })
}

pub fn rebuild(data: &[u8], body: usize, tail: bool, ctts: &[u8], edits: &[u8]) -> Result<Vec<u8>> {
    if ctts.len() > HEADER_LIMIT || edits.len() > HEADER_LIMIT {
        return Err(INVALID);
    }
    let (mut root, index) = tree(data, body)?;
    let track = &mut root.children_mut()?[index];
    let table = track
        .find_mut(b"mdia")?
        .find_mut(b"minf")?
        .find_mut(b"stbl")?;
    if table.find(b"ctts").is_some() {
        return Err("cttsPresent");
    }
    let at = table
        .children()
        .iter()
        .position(|n| &n.kind == b"stts")
        .ok_or("videoSttsMissing")?;
    table
        .children_mut()?
        .insert(at + 1, Atom::leaf(*b"ctts", ctts));
    let elst = Atom::leaf(*b"elst", edits);
    if let Ok(group) = track.find_mut(b"edts") {
        if let Ok(previous) = group.find_mut(b"elst") {
            *previous = elst;
        } else {
            group.children_mut()?.push(elst);
        }
    } else {
        track.children_mut()?.insert(
            1,
            Atom {
                kind: *b"edts",
                body: Body::Children(vec![elst]),
            },
        );
    }
    let mut out = Vec::with_capacity(data.len());
    root.encode(&mut out)?;
    let length = out.len();
    let delta = length as i64 - if tail { 0 } else { data.len() as i64 };
    root.shift(delta)?;
    out.clear();
    root.encode(&mut out)?;
    if out.len() != length {
        return Err(BAD);
    }
    Ok(out)
}
