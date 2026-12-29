use super::*;

#[test]
fn generated_dimensions_are_bounded_and_never_upscaled() {
    let mut seed = 0x42ade19u32;
    for _ in 0..10_000 {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        let width = (seed & 0x7fff) + 1;
        let height = (seed >> 16) + 1;
        for bounds in [(640, 5120), (800, 800), (1600, 1600)] {
            let (w, h) = fit(width, height, bounds);
            assert!((1..=width.min(bounds.0)).contains(&w));
            assert!((1..=height.min(bounds.1)).contains(&h));
            if width <= bounds.0 && height <= bounds.1 {
                assert_eq!((w, h), (width, height));
            } else {
                assert!(w == bounds.0 || h == bounds.1);
            }
        }
    }
}

#[test]
fn manual_boxes_round_once_before_clipping() {
    assert_eq!(
        clamp_box(80, 54, [0.5, 1.5, 61.5, 53.5]),
        Some([0, 2, 62, 54])
    );
    assert_eq!(
        clamp_box(80, 54, [-1.0, -2.0, 1e18, 100.0]),
        Some([0, 0, 80, 54])
    );
    for edge in [0.49, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        assert_eq!(clamp_box(80, 54, [0.0, 0.0, edge, 3.0]), None);
    }
}

#[test]
fn a_declared_huge_bitmap_is_refused_without_allocating_pixels() {
    let mut header = [0u8; 54];
    header[0..2].copy_from_slice(b"BM");
    header[2..6].copy_from_slice(&54u32.to_le_bytes());
    header[10..14].copy_from_slice(&54u32.to_le_bytes());
    header[14..18].copy_from_slice(&40u32.to_le_bytes());
    header[18..22].copy_from_slice(&30000u32.to_le_bytes());
    header[22..26].copy_from_slice(&30000u32.to_le_bytes());
    header[26..28].copy_from_slice(&1u16.to_le_bytes());
    header[28..30].copy_from_slice(&24u16.to_le_bytes());
    assert!(thumbnail(&header, 640, None).is_err());
    assert!(dimensions(&header).is_err());
    assert!(crop(&header, [0, 0, 1, 1], 95).is_err());
}

#[test]
fn short_and_truncated_inputs_cannot_create_images() {
    for signature in [
        b"GIF89a".as_slice(),
        b"\xff\xd8\xff",
        b"BM",
        b"\x89PNG\r\n\x1a\n",
        b"RIFF0000WEBP",
    ] {
        for len in 0..=signature.len() {
            let result = thumbnail(&signature[..len], 640, Some(80));
            assert!(!matches!(result, Ok(Some(_))));
            assert!(!matches!(dimensions(&signature[..len]), Ok(Some(_))));
            assert!(!matches!(
                crop(&signature[..len], [0, 0, 1, 1], 95),
                Ok(Some(_))
            ));
        }
    }
}

#[test]
fn generated_crops_keep_the_original_rgba_pixels_and_exclusive_endpoints() {
    let source = image::RgbaImage::from_fn(19, 25, |x, y| {
        image::Rgba([x as u8, y as u8, 92, (x * y) as u8])
    });
    let mut bytes = Cursor::new(Vec::new());
    source.write_to(&mut bytes, ImageFormat::Png).unwrap();
    let data = bytes.into_inner();
    assert_eq!(dimensions(&data).unwrap(), Some((19, 25)));
    let mut seed = 0x575f_310au32;
    for _ in 0..512 {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        let [x, y, right, bottom] = seed.to_le_bytes().map(|v| u32::from(v) % 29);
        let got = crop(&data, [x, y, right, bottom], 95);
        if !(x < right && right <= 19 && y < bottom && bottom <= 25) {
            assert!(got.is_err());
            continue;
        }
        let image = image::load_from_memory(&got.unwrap().unwrap())
            .unwrap()
            .into_rgba8();
        assert_eq!(image, source.view(x, y, right - x, bottom - y).to_image());
    }
}
