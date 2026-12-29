//! Read-only preview assets. No video decoding or external reference fetching on the request path.
pub mod bif;
pub mod dash;
pub mod hls;
pub mod jellyfin;
pub mod vtt;

use image::{DynamicImage, ImageDecoder, ImageFormat};
use std::fs::File;
use std::io::{self, Read};
use std::path::Path;

pub const MAX_FRAMES: usize = 20_000;
const MAX_INDEX: usize = 4 * 1024 * 1024;
pub type Rect = (u32, u32, u32, u32);

fn invalid_data() -> io::Error {
    io::ErrorKind::InvalidData.into()
}

fn checked_file<T>(
    root: &Path,
    name: &Path,
    operation: impl FnOnce(&mut File, u64) -> io::Result<T>,
) -> io::Result<T> {
    let mut file = peach_read::reader::open_beneath(root, name)?;
    let before = file.metadata()?;
    if !before.is_file() {
        return Err(invalid_data());
    }
    let result = operation(&mut file, before.len())?;
    let after = file.metadata()?;
    if after.len() != before.len() || after.modified()? != before.modified()? {
        return Err(invalid_data());
    }
    Ok(result)
}

fn read(root: &Path, name: &Path, limit: usize) -> io::Result<Vec<u8>> {
    checked_file(root, name, |file, size| {
        if size > limit as u64 {
            return Err(io::ErrorKind::FileTooLarge.into());
        }
        let mut data = vec![0; size as usize];
        file.read_exact(&mut data)?;
        Ok(data)
    })
}

pub fn text(root: &Path, name: &Path, limit: usize) -> io::Result<String> {
    let data = read(root, name, MAX_INDEX.min(limit))?;
    let value = String::from_utf8(data).map_err(crate::invalid)?;
    Ok(if let Some(body) = value.strip_prefix('\u{feff}') {
        body.to_owned()
    } else {
        value
    })
}

fn picture<T>(
    root: &Path,
    name: &Path,
    convert: impl FnOnce(&[u8], ImageFormat) -> io::Result<T>,
) -> io::Result<T> {
    let extension = name
        .extension()
        .and_then(|s| s.to_str())
        .ok_or_else(invalid_data)?;
    if !matches!(
        extension.to_ascii_lowercase().as_str(),
        "jpg" | "jpeg" | "png" | "webp"
    ) {
        return Err(invalid_data());
    }
    let data = read(root, name, crate::MAX_BYTES)?;
    let format = image::guess_format(&data).map_err(crate::invalid)?;
    if !matches!(
        format,
        ImageFormat::Jpeg | ImageFormat::Png | ImageFormat::WebP
    ) {
        return Err(invalid_data());
    }
    convert(&data, format)
}

pub fn dimensions(root: &Path, name: &Path) -> io::Result<(u32, u32)> {
    picture(root, name, |data, format| {
        Ok(crate::decoder(data, format, 40_000_000)?.dimensions())
    })
}

pub fn jpeg(root: &Path, name: &Path, area: Option<Rect>) -> io::Result<Vec<u8>> {
    picture(root, name, |data, format| {
        let input = crate::decoder(data, format, 40_000_000)?;
        let (width, height) = input.dimensions();
        if let Some((x, y, w, h)) = area
            && (w == 0
                || h == 0
                || x.checked_add(w).is_none_or(|end| end > width)
                || y.checked_add(h).is_none_or(|end| end > height))
        {
            return Err(invalid_data());
        }
        let mut image = DynamicImage::from_decoder(input).map_err(crate::invalid)?;
        if let Some((x, y, w, h)) = area {
            image = image.crop_imm(x, y, w, h);
        }
        crate::jpeg(&DynamicImage::ImageRgb8(image.into_rgb8()), 90)
    })
}

pub fn grid(start: f64, end: f64, interval: f64, layout: Rect) -> Option<Vec<(f64, f64, Rect)>> {
    let (columns, rows, width, height) = layout;
    let slots = columns.checked_mul(rows)?;
    columns.checked_mul(width)?;
    rows.checked_mul(height)?;
    if slots == 0
        || slots as usize > MAX_FRAMES
        || width == 0
        || height == 0
        || ![start, end, interval].into_iter().all(f64::is_finite)
        || interval <= 0.
        || end <= start
    {
        return None;
    }
    let count = slots.min(((end - start) / interval - 1e-9).ceil() as u32);
    Some(
        (0..count)
            .map(|slot| {
                let time = start + f64::from(slot) * interval;
                (
                    time,
                    end.min(time + interval),
                    (
                        (slot % columns) * width,
                        (slot / columns) * height,
                        width,
                        height,
                    ),
                )
            })
            .collect(),
    )
}
