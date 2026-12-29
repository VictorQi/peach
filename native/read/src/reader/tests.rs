use super::*;
use std::env::current_exe;
use std::io::Read;

fn sample() -> (std::path::PathBuf, Stamp, Vec<u8>) {
    let path = current_exe().unwrap();
    let mut file = File::open(&path).unwrap();
    let stamp = Stamp::from_handle(&file).unwrap();
    let mut head = vec![0; 512];
    file.read_exact(&mut head).unwrap();
    (path, stamp, head)
}

#[test]
fn direct_reads_are_bounded_and_identity_is_checked_before_open_returns() {
    let (path, stamp, head) = sample();
    for changed in [
        Stamp {
            size: stamp.size - 1,
            ..stamp
        },
        Stamp {
            modified_ns: stamp.modified_ns + 1,
            ..stamp
        },
        Stamp {
            inode: stamp.inode ^ 1,
            ..stamp
        },
        Stamp {
            device: stamp.device ^ 1,
            ..stamp
        },
    ] {
        assert!(
            Reader::<Vec<u8>>::open(
                path.parent().unwrap(),
                Path::new(path.file_name().unwrap()),
                changed,
                Layout::Direct
            )
            .is_err()
        );
    }
    let mut reader = Reader::<Vec<u8>>::open(
        path.parent().unwrap(),
        Path::new(path.file_name().unwrap()),
        stamp,
        Layout::Direct,
    )
    .unwrap();
    assert_eq!(reader.available(usize::MAX), CHUNK.min(stamp.size as usize));
    let mut bytes = [0; 100];
    reader.seek(13).unwrap();
    reader.fill(&mut bytes).unwrap();
    assert_eq!(bytes, head[13..113]);
    assert!(reader.seek(stamp.size + 1).is_err());
    reader.seek(stamp.size).unwrap();
    assert_eq!(reader.available(99), 0);
    assert!(reader.fill(&mut bytes).is_err());
}

#[test]
fn a_splice_cannot_address_bytes_outside_the_opened_file() {
    let (path, stamp, _) = sample();
    for (start, end) in [(9, 7), (1, stamp.size + 1), (u64::MAX, u64::MAX)] {
        let layout = Layout::Spliced {
            prefix: vec![0],
            source: start..end,
            suffix: vec![9],
        };
        assert!(
            Reader::open(
                path.parent().unwrap(),
                Path::new(path.file_name().unwrap()),
                stamp,
                layout
            )
            .is_err()
        );
    }
}

#[test]
fn generated_seeks_across_either_seam_match_materialized_bytes() {
    let (path, stamp, head) = sample();
    let mut seed = 0x240e_8f23u32;
    let mut next = |limit: usize| {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        (seed as usize) % limit
    };
    for (prefix_len, begin, end, suffix_len) in [
        (4, 27, 340, 6),
        (0, 0, 510, 1),
        (75, 40, 40, 60),
        (5, 76, 82, 0),
        (0, 1, 1, 0),
    ] {
        let prefix = vec![0xab; prefix_len];
        let suffix = vec![0xcd; suffix_len];
        let expected = [prefix.as_slice(), &head[begin..end], suffix.as_slice()].concat();
        let layout = Layout::Spliced {
            prefix,
            source: begin as u64..end as u64,
            suffix,
        };
        let mut reader = Reader::open(
            path.parent().unwrap(),
            Path::new(path.file_name().unwrap()),
            stamp,
            layout,
        )
        .unwrap();
        for _ in 0..512 {
            let mut offset = next(expected.len() + 1);
            reader.seek(offset as u64).unwrap();
            for _ in 0..3 {
                let count = next(134);
                let mut buf = vec![0; reader.available(count)];
                reader.fill(&mut buf).unwrap();
                let end = (offset + count).min(expected.len());
                assert_eq!(buf, expected[offset..end]);
                offset = end;
            }
        }
    }
}

#[test]
fn unscoped_names_are_never_valid_file_requests() {
    let (path, stamp, _) = sample();
    let root = path.parent().unwrap();
    for invalid in [
        Path::new(""),
        Path::new("../other"),
        Path::new("nested/../movie"),
        path.as_path(),
    ] {
        assert!(Reader::<Vec<u8>>::open(root, invalid, stamp, Layout::Direct).is_err());
    }
    assert!(
        Reader::<Vec<u8>>::open(Path::new("."), Path::new("movie"), stamp, Layout::Direct).is_err()
    );
}
