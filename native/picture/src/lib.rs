#![forbid(unsafe_code)]
//! Produce images in memory. The host owns access, generation checks and atomic publication.

pub mod artwork;
pub mod timeline;

use image::{
    DynamicImage, GenericImageView, ImageDecoder, ImageFormat, ImageReader, Limits,
    codecs::jpeg::JpegEncoder, imageops::FilterType,
};
use std::io::{self, Cursor};

pub const MAX_BYTES: usize = 32 * 1024 * 1024;

fn invalid(_: impl std::fmt::Display) -> io::Error {
    io::ErrorKind::InvalidData.into()
}

fn supported_format(data: &[u8]) -> io::Result<Option<ImageFormat>> {
    if data.len() > MAX_BYTES {
        return Err(io::ErrorKind::FileTooLarge.into());
    }
    Ok(image::guess_format(data).ok().filter(|format| {
        matches!(
            format,
            ImageFormat::Jpeg
                | ImageFormat::Png
                | ImageFormat::WebP
                | ImageFormat::Gif
                | ImageFormat::Bmp
        )
    }))
}

/// Accepted candidate formats must be fully decodable before the host records their provenance.
pub fn inspect_avatar(data: &[u8]) -> Option<(u32, u32, &'static str)> {
    let format = supported_format(data).ok()??;
    let label = match format {
        ImageFormat::Jpeg if data.windows(2).rev().any(|v| v == b"\xff\xd9") => "JPEG",
        ImageFormat::Png
            if data
                .windows(12)
                .rev()
                .any(|v| v == b"\0\0\0\0IEND\xaeB\x60\x82") =>
        {
            "PNG"
        }
        _ => return None,
    };
    let input = decoder(data, format, 80_000_000).ok()?;
    let image = DynamicImage::from_decoder(input).ok()?;
    Some((image.width(), image.height(), label))
}

pub fn dimensions(data: &[u8]) -> io::Result<Option<(u32, u32)>> {
    let Some(format) = supported_format(data)? else {
        return Ok(None);
    };
    Ok(Some(decoder(data, format, 80_000_000)?.dimensions()))
}

fn jpeg(image: &DynamicImage, quality: u8) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    JpegEncoder::new_with_quality(&mut bytes, quality)
        .encode_image(image)
        .map_err(invalid)?;
    Ok(bytes)
}

/// Consume a checked source-pixel rectangle. The caller already chose the orientation of this image.
pub fn crop(
    data: &[u8],
    [x, y, right, bottom]: [u32; 4],
    quality: u8,
) -> io::Result<Option<Vec<u8>>> {
    let Some(format) = supported_format(data)? else {
        return Ok(None);
    };
    let input = decoder(data, format, 80_000_000)?;
    let (w, h) = input.dimensions();
    if x >= right || y >= bottom || right > w || bottom > h || quality > 100 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let region = DynamicImage::from_decoder(input)
        .map_err(invalid)?
        .crop_imm(x, y, right - x, bottom - y);
    if format == ImageFormat::Png {
        let mut out = Cursor::new(Vec::new());
        region
            .write_to(&mut out, ImageFormat::Png)
            .map_err(invalid)?;
        return Ok(Some(out.into_inner()));
    }
    let rgb = if region.color().has_alpha() {
        let mut canvas = image::RgbImage::new(region.width(), region.height());
        for (dest, src) in canvas.pixels_mut().zip(region.into_rgba8().pixels()) {
            let alpha = u32::from(src[3]);
            for (channel, color) in dest.0.iter_mut().zip(src.0) {
                *channel = ((u32::from(color) * alpha + 255 * (255 - alpha) + 127) / 255) as u8;
            }
        }
        canvas
    } else {
        region.into_rgb8()
    };
    Ok(Some(jpeg(&DynamicImage::ImageRgb8(rgb), quality)?))
}

fn decoder(data: &[u8], format: ImageFormat, pixels: u64) -> io::Result<impl ImageDecoder + '_> {
    let mut reader = ImageReader::with_format(Cursor::new(data), format);
    let mut limits = Limits::default();
    limits.max_image_width = Some(32_768);
    limits.max_image_height = Some(32_768);
    limits.max_alloc = Some(pixels * 4 + MAX_BYTES as u64);
    reader.limits(limits);
    let decoder = reader.into_decoder().map_err(invalid)?;
    let (w, h) = decoder.dimensions();
    if w == 0
        || h == 0
        || u64::from(w) * u64::from(h) > pixels
        || decoder.total_bytes() > pixels * 4
    {
        return Err(io::ErrorKind::FileTooLarge.into());
    }
    Ok(decoder)
}

fn decode(data: &[u8], format: ImageFormat, pixels: u64) -> io::Result<DynamicImage> {
    let mut decoder = decoder(data, format, pixels)?;
    let orientation = decoder.orientation().ok();
    let mut image = DynamicImage::from_decoder(decoder).map_err(invalid)?;
    if let Some(orientation) = orientation {
        image.apply_orientation(orientation);
    }
    Ok(image)
}

// Match the current thumbnail contract, which chooses the smaller aspect error, then the floor.
fn nearest(value: f64, error: impl Fn(f64) -> f64) -> u32 {
    let (lo, hi) = (value.floor(), value.ceil());
    let best = if error(hi) < error(lo) { hi } else { lo };
    (best as u32).max(1)
}

fn fit(width: u32, height: u32, (x, y): (u32, u32)) -> (u32, u32) {
    if width <= x && height <= y {
        return (width, height);
    }
    let aspect = f64::from(width) / f64::from(height);
    let (a, b) = (f64::from(x), f64::from(y));
    if a / b >= aspect {
        (nearest(b * aspect, |w| (aspect - w / b).abs()), y)
    } else {
        (
            x,
            nearest(a / aspect, |h| {
                if h == 0.0 {
                    0.0
                } else {
                    (aspect - a / h).abs()
                }
            }),
        )
    }
}

fn scaled(image: DynamicImage, bounds: (u32, u32)) -> DynamicImage {
    let (width, height) = image.dimensions();
    let (w, h) = fit(width, height, bounds);
    // The existing image wall drops alpha before resampling, including on transparent pixels.
    let image = match image {
        DynamicImage::ImageLuma8(_) | DynamicImage::ImageRgb8(_) => image,
        _ => DynamicImage::ImageRgb8(image.into_rgb8()),
    };
    if (width, height) == (w, h) {
        return image;
    }
    // Reduce large originals before the separable filter allocates its intermediate buffer.
    let image = if width / w >= 4 || height / h >= 4 {
        image.thumbnail_exact(width.min(2 * w), height.min(2 * h))
    } else {
        image
    };
    image.resize_exact(w, h, FilterType::Lanczos3)
}

/// None delegates an unhandled format to the existing decoder before any pixel decode.
/// A malformed recognized image is always an error.
pub fn thumbnail(data: &[u8], edge: u32, webp_quality: Option<u8>) -> io::Result<Option<Vec<u8>>> {
    if !(1..=2048).contains(&edge) || webp_quality.is_some_and(|value| value > 100) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let Some(format) = supported_format(data)? else {
        return Ok(None);
    };
    let (bounds, pixels) = match webp_quality {
        Some(_) => ((edge, edge), 80_000_000),
        None => ((edge, edge * 8), 40_000_000),
    };
    let image = scaled(decode(data, format, pixels)?, bounds);
    let output = if let Some(quality) = webp_quality {
        let rgb = image.into_rgb8();
        webpx::Encoder::new_rgb(rgb.as_raw(), rgb.width(), rgb.height())
            .quality(f32::from(quality))
            .method(4)
            .encode(webpx::Unstoppable)
            .map_err(invalid)?
    } else {
        jpeg(&image, 82)?
    };
    Ok(Some(output))
}

/// Source pixels, exclusive right and bottom edges. Manual coordinates use ties-to-even.
pub fn clamp_box(width: u32, height: u32, edges: [f64; 4]) -> Option<[u32; 4]> {
    if !edges.iter().all(|value| value.is_finite()) {
        return None;
    }
    let edge = |value: f64, limit: u32| value.round_ties_even().clamp(0.0, f64::from(limit)) as u32;
    let [left, top, right, bottom] = edges;
    let (x0, y0) = (edge(left, width), edge(top, height));
    let (x1, y1) = (edge(right, width), edge(bottom, height));
    (x0 < x1 && y0 < y1).then_some([x0, y0, x1, y1])
}

/// Edit uploads preserve the encoded pixel grid so hand-selected crop coordinates stay valid.
pub struct Cover {
    pub data: Vec<u8>,
    pub width: u32,
    pub height: u32,
}

pub fn user_cover(data: &[u8]) -> io::Result<Option<Cover>> {
    encode_cover(data, 200, 92)
}

pub fn sidecar_poster(data: &[u8]) -> io::Result<Option<Cover>> {
    encode_cover(data, 1, 95)
}

fn encode_cover(data: &[u8], min_side: u32, quality: u8) -> io::Result<Option<Cover>> {
    let Some(format) = supported_format(data)? else {
        return Ok(None);
    };
    let decoder = decoder(data, format, 80_000_000)?;
    let (width, height) = decoder.dimensions();
    if width.min(height) < min_side {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let image = DynamicImage::from_decoder(decoder).map_err(invalid)?;
    let data = jpeg(&DynamicImage::ImageRgb8(image.into_rgb8()), quality)?;
    Ok(Some(Cover {
        data,
        width,
        height,
    }))
}

#[cfg(test)]
mod tests;
