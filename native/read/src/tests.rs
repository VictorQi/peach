use crate::{Form, RangeError, parse};
use std::ops::Range;

#[test]
fn generated_pointers_are_rejected_or_return_one_unchanged_line() {
    let mut seed = 0xf241_01dau32;
    let fields: &[&[u8]] = &[
        b"",
        b"  # ignored",
        b" \x0b",
        b"  https://a.invalid/?n=%2F  ",
        b"\xff",
        b"\r",
    ];
    for _ in 0..4096 {
        let mut bytes = Vec::new();
        let mut invalid = false;
        let mut addresses = 0;
        for _ in 0..8 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let index = seed as usize % fields.len();
            bytes.extend_from_slice(fields[index]);
            bytes.push(b'\n');
            invalid |= index == 4;
            addresses += usize::from(index == 3);
        }
        let parsed = crate::pointer(&bytes);
        if invalid {
            assert!(parsed.is_err());
        } else {
            assert_eq!(
                parsed.unwrap(),
                (addresses == 1).then_some("https://a.invalid/?n=%2F")
            );
        }
    }
}

#[test]
fn smb_requires_one_range_and_never_sends_empty_partial_content() {
    assert_eq!(crate::smb_range("", 0), Ok(None));
    for value in [
        "bytes=1",
        "bytes=0-1,3-5",
        "bytes=-0",
        "Bytes=1-3",
        "bytes=9-3",
    ] {
        assert!(crate::smb_range(value, 10).is_err());
    }
    assert!(crate::smb_range("bytes=0-", 0).is_err());
    assert_eq!(crate::smb_range("bytes=-10", 4), Ok(Some(0..4)));
}

fn single(range: Range<u64>) -> Vec<Range<u64>> {
    std::iter::once(range).collect()
}

#[test]
fn regular_preserves_partial_status_normalizes_and_bounds_the_count() {
    let ranged = |s| parse(s, 16, Form::Regular { limit: 3 });
    assert_eq!(ranged("bytes=0-"), Ok(single(0..16)));
    assert_eq!(ranged(" BYTES = 9-21, 2-6,7-8"), Ok(single(2..16)));
    assert_eq!(ranged("bytes=-3, nonsense,1-2"), Ok(vec![1..3, 13..16]));
    assert_eq!(ranged("bytes=16-18,2-4"), Err(RangeError::Unsatisfiable));
    assert_eq!(ranged("bytes=-0"), Err(RangeError::Unsatisfiable));
    assert_eq!(ranged("bytes=--3"), Err(RangeError::Unsatisfiable));
    assert_eq!(ranged("bytes=0--+1"), ranged("bytes=no"));
    assert_eq!(ranged("bytes=1-- 1"), ranged("bytes=no"));
    assert!(matches!(ranged("bytes=7-3"), Err(RangeError::Malformed(_))));
    assert!(matches!(ranged("bogus"), Err(RangeError::Malformed(_))));
    assert_eq!(ranged("bytes=4-5,1-2,7-8,9-"), Ok(vec![]));
    assert_eq!(
        ranged(&format!("bytes=-{}", "9".repeat(600))),
        Ok(single(0..16))
    );
}

#[test]
fn virtual_player_keeps_its_distinct_suffix_and_malformed_semantics() {
    let splice = |s| parse(s, 16, Form::Spliced);
    for raw in ["", "bytes=one-", "Bytes=0-6", "bytes=-0", "bytes=4-5,1-2"] {
        assert_eq!(splice(raw), Ok(vec![]));
    }
    for raw in ["bytes=-19", "bytes=0-", "bytes=0-999"] {
        assert_eq!(splice(raw), Ok(single(0..16)));
    }
    assert_eq!(splice("bytes=-5"), Ok(single(11..16)));
    assert_eq!(splice("bytes=2"), Ok(single(2..16)));
    assert_eq!(splice("bytes=16-"), Err(RangeError::Unsatisfiable));
    assert_eq!(splice("bytes=7-2"), Err(RangeError::Unsatisfiable));
}

#[test]
fn generated_ranges_cover_exactly_the_requested_bytes_without_duplicates() {
    let mut seed = 0x2403_514d_u32;
    let mut next = || {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        seed
    };
    for _ in 0..4096 {
        let size = (next() % 127 + 1) as usize;
        let mut covered = vec![false; size];
        let mut parts = Vec::new();
        for _ in 0..=next() % 14 {
            let start = next() as usize % size;
            let end = start + (next() % 17) as usize;
            covered[start..(end + 1).min(size)].fill(true);
            parts.push(format!("{start}-{end}"));
        }
        let request = format!("bytes={}", parts.join(","));
        let ranges = parse(&request, size as u64, Form::Regular { limit: 100 }).unwrap();
        assert!(ranges.windows(2).all(|pair| pair[0].end < pair[1].start));
        let expected = covered
            .iter()
            .enumerate()
            .filter_map(|(i, &on)| on.then_some(i as u64));
        assert!(ranges.into_iter().flatten().eq(expected), "{request}");
    }
}

#[test]
fn malformed_generated_headers_never_wrap_or_expand_the_transfer_budget() {
    let alphabet = b"-_,=0123456789 +z\t";
    let mut seed = 0x9601_23ab_u32;
    for size in [0, 1, 4194304, u64::MAX] {
        for n in 0..2048 {
            let mut raw = String::from("bytes=");
            for _ in 0..n % 80 {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                raw.push(alphabet[seed as usize % alphabet.len()] as char);
            }
            for form in [Form::Regular { limit: 10 }, Form::Spliced] {
                if let Ok(ranges) = parse(&raw, size, form) {
                    assert!(ranges.len() <= if form == Form::Spliced { 1 } else { 10 });
                    assert!(ranges.iter().all(|r| r.start < r.end && r.end <= size));
                }
            }
        }
    }
}
