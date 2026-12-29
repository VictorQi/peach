use super::{Processing, Tracks, assess, hls};

#[test]
fn a_decodable_video_can_need_an_audio_conversion() {
    let mut tracks = Tracks {
        video: "h264",
        pixels: "yuv420p",
        audio: "ac3",
        decode_order: false,
        tag: "avc1",
    };
    let answer = assess(".mp4", tracks, &[]);
    assert!(answer.decodable && !answer.original && !answer.compatible);
    assert_eq!(answer.processing, Processing::Audio);
    tracks.decode_order = true;
    assert_eq!(
        assess(".mp4", tracks, &[]).processing,
        Processing::Transcode
    );
}

#[test]
fn generated_plans_start_at_zero_and_end_once() {
    let mut seed = 0x15a97u32;
    for _ in 0..2048 {
        let mut points = vec![0.0];
        for _ in 0..128 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            points.push(f64::from(seed % 120_000) / 1000.);
        }
        points.sort_by(f64::total_cmp);
        let duration = f64::from(seed % 120_000 + 1) / 1000.;
        for plan in [
            hls::plan(Some(&points), duration, 6.),
            hls::plan(None, duration, 6.),
        ] {
            let mut end = 0.0_f64;
            for (start, length) in plan {
                assert!(length > 0.0 && (start - end).abs() < 1e-8);
                end = start + length;
            }
            assert!((end - duration).abs() < 1e-8);
        }
    }
}

#[test]
fn corrupt_metadata_does_not_allocate_an_unbounded_list() {
    for length in [f64::INFINITY, f64::NAN, -3., 0., f64::MAX] {
        assert!(hls::plan(None, length, 6.).is_empty());
    }
    assert!(hls::plan(Some(&[]), 30., 6.).is_empty());
    assert!(hls::playlist(&[(1., "a.ts\nsecond.ts".into())]).is_none());
}

#[test]
fn generated_caption_bytes_are_bounded_and_valid_webvtt() {
    use super::captions::{MAX_INPUT, convert};
    let mut seed = 0x51bc_u32;
    for i in 0..4096 {
        let mut bytes = vec![0; i % 193];
        for byte in &mut bytes {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            *byte = (seed >> 24) as u8;
        }
        for format in ["ssa", "ass", "srt", "vtt"] {
            if let Some(text) = convert(&bytes, format) {
                assert!(text.trim_start().starts_with("WEBVTT"));
                assert!(!text.contains('\r'));
                assert!(text.len() <= bytes.len() * 4 + 9);
            }
        }
    }
    assert!(convert(&vec![0; MAX_INPUT + 1], "vtt").is_none());
    let padding = ",".repeat(250_000);
    let source = format!(
        "[Events]\nFormat: Start,{padding}End,Start,Text\nDialogue: skip,{padding}0:01:01.0,0:00:00.00,hello,world"
    );
    assert_eq!(
        convert(source.as_bytes(), "ass").unwrap(),
        "WEBVTT\n\n00:00:00.000 --> 00:01:01.000\nhello,world\n"
    );
}

#[test]
fn exact_name_wins_and_ambiguous_stems_keep_the_first_sorted_video() {
    use super::tracks::Rules;
    let rules = Rules::new(
        [("zh-cn".into(), "zh-Hans".into())].into(),
        ["zh-cn".into(), "hd".into()].into(),
    );
    let videos = ["film.hd.mp4", "film.mkv", "film.mp4"].map(String::from);
    let names = [
        "film.zh-cn.srt",
        "film.hd.srt",
        "film.hd.zh-cn.srt",
        "other.srt",
    ]
    .map(String::from);
    assert_eq!(
        rules.directory(&names, &videos),
        [
            ("zh-Hans".into(), Some(1), "suffix"),
            ("".into(), Some(0), "exact"),
            ("zh-Hans".into(), Some(0), "suffix"),
            ("".into(), None, "orphan"),
        ]
    );
}
