use super::*;

#[cfg(unix)]
#[test]
fn requested_case_does_not_change_the_stored_logo_name() {
    let root = std::env::temp_dir().join(format!("peach-logo-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let original = root.join("Sample_B.img");
    fs::write(&original, b"\x89PNG\r\n\x1a\n").unwrap();
    let selected = logo(&root, &root.join("builtins"), "sample_b", "", 128);
    fs::remove_file(&original).unwrap();
    fs::remove_dir(&root).unwrap();
    assert_eq!(selected.unwrap(), Some((original, "image/x-icon")));
}

#[test]
fn bare_keys_never_become_paths() {
    for bad in [
        "",
        ".",
        "..",
        "../other",
        "a/b",
        r"C:\photo",
        "key:other",
        "a\0b",
        "a.img",
    ] {
        assert!(checked_name(bad).is_err());
    }
    for good in ["performer-17", "作品_B", "École", "Studio-1"] {
        checked_name(good).unwrap();
    }
}

#[test]
fn declared_type_is_one_of_the_supported_image_types() {
    assert_eq!(declared(b" Image/PNG; source=local "), Some("image/png"));
    assert_eq!(declared(b"image/svg+xml"), Some("image/svg+xml"));
    for payload in [
        b"text/html".as_slice(),
        b"image/png\r\nX",
        &[255],
        &[b'x'; 4097],
    ] {
        assert!(declared(payload).is_none());
    }
    let mut seed = 0x713012u32;
    for _ in 0..4096 {
        let mut bytes = Vec::from(b"image/png".as_slice());
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        bytes.extend_from_slice(&seed.to_le_bytes());
        if let Some(mime) = declared(&bytes) {
            assert_eq!(mime, "image/png");
        }
    }
}
