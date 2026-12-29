//! Roku BIF v0. Only the index or the requested JPEG is read, independent of the total file length.
use super::{checked_file, invalid_data};
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::Path;

const MAGIC: &[u8; 8] = b"\x89BIF\r\n\x1a\n";
const HEADER: usize = 64;
const MAX_FRAME_BYTES: usize = 16 * 1024 * 1024;
pub type Frame = (f64, u32, u32);

struct Header {
    count: usize,
    multiplier: u32,
    size: u32,
}

fn word(bytes: &[u8]) -> u32 {
    u32::from_le_bytes(bytes[..4].try_into().unwrap())
}

impl Header {
    fn read(input: &mut File, size: u64) -> io::Result<Self> {
        let mut data = [0; HEADER];
        input.read_exact(&mut data)?;
        let count = word(&data[12..]) as usize;
        if &data[..8] != MAGIC
            || word(&data[8..]) != 0
            || data[20..].iter().any(|b| *b != 0)
            || count > super::MAX_FRAMES
            || (HEADER + 8 * (count + 1)) as u64 > size
            || size > u32::MAX.into()
        {
            return Err(invalid_data());
        }
        let multiplier = match word(&data[16..]) {
            0 => 1000,
            scale => scale,
        };
        Ok(Self {
            count,
            multiplier,
            size: size as u32,
        })
    }

    fn terminal(&self, entry: &[u8]) -> io::Result<()> {
        if word(entry) != u32::MAX || word(&entry[4..]) != self.size {
            return Err(invalid_data());
        }
        Ok(())
    }

    fn frame(&self, pair: &[u8]) -> io::Result<Frame> {
        let time = word(pair);
        let offset = word(&pair[4..]);
        let next = word(&pair[12..]);
        if time == u32::MAX
            || (offset as usize) < HEADER + 8 * (self.count + 1)
            || next <= offset
            || next > self.size
            || (next - offset) as usize > MAX_FRAME_BYTES
        {
            return Err(invalid_data());
        }
        let millis = u64::from(time) * u64::from(self.multiplier);
        Ok((millis as f64 / 1000., offset, next - offset))
    }
}

pub fn index(root: &Path, name: &Path) -> io::Result<Vec<Frame>> {
    checked_file(root, name, |file, size| {
        let header = Header::read(file, size)?;
        let mut table = vec![0; (header.count + 1) * 8];
        file.read_exact(&mut table)?;
        header.terminal(&table[header.count * 8..])?;
        let mut frames = Vec::with_capacity(header.count);
        for pair in table.windows(16).step_by(8) {
            if word(pair) >= word(&pair[8..]) {
                return Err(invalid_data());
            }
            frames.push(header.frame(pair)?);
        }
        Ok(frames)
    })
}

pub fn jpeg(
    root: &Path,
    name: &Path,
    count: usize,
    number: usize,
    expected: Frame,
) -> io::Result<Vec<u8>> {
    checked_file(root, name, |file, size| {
        let header = Header::read(file, size)?;
        if number >= header.count || count != header.count {
            return Err(invalid_data());
        }
        let mut entries = [0; 16];
        file.seek(SeekFrom::Start((HEADER + 8 * number) as u64))?;
        file.read_exact(&mut entries)?;
        if header.frame(&entries)? != expected {
            return Err(invalid_data());
        }
        file.seek(SeekFrom::Start((HEADER + 8 * count) as u64))?;
        file.read_exact(&mut entries[..8])?;
        header.terminal(&entries)?;
        file.seek(SeekFrom::Start(expected.1.into()))?;
        let mut bytes = vec![0; expected.2 as usize];
        file.read_exact(&mut bytes)?;
        if !bytes.starts_with(b"\xff\xd8") || !bytes.ends_with(b"\xff\xd9") {
            return Err(invalid_data());
        }
        let decoder = crate::decoder(&bytes, image::ImageFormat::Jpeg, 16_000_000)?;
        image::DynamicImage::from_decoder(decoder).map_err(crate::invalid)?;
        Ok(bytes)
    })
}
