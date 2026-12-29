//! Original catalog image and preview contracts. HTTP and source authorization remain in the host.
use crate::digest_hex;

pub fn image(data: &[u8], validator: &str) -> Option<(&'static str, String, bool)> {
    let mime = if data.starts_with(b"\xff\xd8\xff") {
        "image/jpeg"
    } else if data.starts_with(b"\x89PNG\r\n\x1a\n") {
        "image/png"
    } else if data.starts_with(b"GIF89a") || data.starts_with(b"GIF87a") {
        "image/gif"
    } else if data.starts_with(b"RIFF") && data.get(8..12) == Some(b"WEBP") {
        "image/webp"
    } else if matches!(data.get(4..12), Some(b"ftypavif" | b"ftypavis")) {
        "image/avif"
    } else {
        return None;
    };
    let tag = format!("\"{}\"", &digest_hex(data)[..32]);
    let matched = validator
        .split(',')
        .map(str::trim)
        .any(|value| value == "*" || value.strip_prefix("W/").unwrap_or(value) == tag);
    Some((mime, tag, matched))
}

pub fn valid_ref(value: &str) -> Option<&str> {
    let key = value.strip_suffix(".m3u8").unwrap_or(value);
    (key.len() == 64
        && key
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)))
    .then_some(key)
}

pub fn preview_ref(identity: &str) -> String {
    digest_hex(identity.as_bytes())
}

pub fn preview_source(code: &str, key: &str) -> Option<(String, String)> {
    let id = valid_ref(key)?;
    Some((
        digest_hex(code.as_bytes())[..16].to_owned(),
        format!("{id}.source.json"),
    ))
}

pub fn playlist(body: &[u8]) -> bool {
    if body.len() > 1024 * 1024 {
        return false;
    }
    let Ok(text) = std::str::from_utf8(body) else {
        return false;
    };
    text.strip_prefix('\u{feff}')
        .unwrap_or(text)
        .trim_start()
        .lines()
        .next()
        .is_some_and(|line| line.trim_end() == "#EXTM3U")
}

pub fn mp4(value: &str) -> bool {
    [
        "application/octet-stream",
        "binary/octet-stream",
        "video/mp4",
    ]
    .iter()
    .any(|kind| {
        value
            .split(';')
            .next()
            .unwrap_or_default()
            .trim()
            .eq_ignore_ascii_case(kind)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn revalidation_checks_a_whole_validator() {
        let blob = b"\xff\xd8\xffpreview";
        let (_, tag, fresh) = image(blob, "").unwrap();
        assert!(!fresh);
        assert!(image(blob, &format!("\"other\", W/{tag}")).unwrap().2);
        assert!(image(blob, "*").unwrap().2);
        assert!(!image(blob, &format!("{tag}-unrelated")).unwrap().2);
        assert!(image(b"<html>no image</html>", "*").is_none());
    }
    #[test]
    fn object_ids_and_short_layout_are_stable() {
        let key = preview_ref("sample");
        assert_eq!(key.len(), 64);
        assert_eq!(valid_ref(&format!("{key}.m3u8")), Some(key.as_str()));
        assert_eq!(valid_ref(&key.to_uppercase()), None);
        assert_eq!(valid_ref(&format!("{key}.m3u8.m3u8")), None);
        let (first, name) = preview_source("PCHX-701", &key).unwrap();
        assert_eq!(first.len(), 16);
        assert_eq!(name, format!("{key}.source.json"));
    }
    #[test]
    fn playlist_limits_and_video_types() {
        assert!(playlist(b"\xef\xbb\xbf#EXTM3U\r\n#EXT-X-VERSION:3\r\n"));
        assert!(!playlist(b"#EXTM3UX\n"));
        assert!(!playlist(b"\xff"));
        let mut huge = b"#EXTM3U\n".to_vec();
        huge.resize(1024 * 1024 + 1, 32);
        assert!(!playlist(&huge));
        assert!(mp4("video/MP4 ; charset=binary"));
        assert!(!mp4("text/html"));
    }
}
