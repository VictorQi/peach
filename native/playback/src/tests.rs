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
