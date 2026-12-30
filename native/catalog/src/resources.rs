//! Public resource titles and ordering. The same catalog identities are used by all sources.
use regex_automata::meta::Regex;
use std::borrow::Cow;
use std::cmp::Reverse;
use std::sync::LazyLock;

static PRODUCT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
        r"(?:^|[^A-Z0-9])(",
        r"FC2[-_ ]*(?:PPV[-_ ]*)?[0-9]{5,}|[0-9]{6}[-_][0-9]{2,4}|MKB?D-S[0-9]{2,4}|",
        r"(?:H_)?[0-9]{0,4}(?:CW3D2DBD|S2MBD|S2MCR|S2M|T28|T38|[A-Z]{2,8})[-_]?[0-9]{2,5}[A-Z]{0,2}",
        r")(?:$|[^A-Z0-9])"
    ))
    .expect("static resource product pattern")
});
static MARK: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^(?:CD|DISC|DISK|DVD|VOL|PART|PT|HD|FHD|UHD|SD|VR|HEVC|AVC|DTS|WEB|DL|FPS|AAC|PCM|XVID|GB|MB)[-_]?[0-9]{2,5}[A-Z]{0,2}$").expect("static resource tag pattern")
});

static DISC: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"[0-9]{2,5}[A-Z]{0,2}((?:CD|DISC|DISK|PART|PT)[0-9]{1,2})(?:$|[^A-Z0-9])")
        .expect("static disc marker pattern")
});

/// Remove only a trailing disc marker. Do this before deciding whether a run
/// of numbers, letters and digits is itself a standalone product.
fn without_discs(mut text: &str) -> Cow<'_, str> {
    if !DISC.is_match(text) {
        return Cow::Borrowed(text);
    }
    let mut out = String::with_capacity(text.len());
    let mut captures = DISC.create_captures();
    loop {
        DISC.captures(text, &mut captures);
        let Some(marker) = captures.get_group(1) else {
            break;
        };
        out.push_str(&text[..marker.start]);
        text = &text[marker.end..];
    }
    out.push_str(text);
    Cow::Owned(out)
}

/// Keep the raw suffix and date separator. A second identifier can contradict
/// the first one even inside a single underscore-separated filename.
pub fn titles(input: &str) -> Vec<String> {
    let folded = input.to_ascii_uppercase();
    let normalized = without_discs(&folded);
    let mut remaining = normalized.as_ref();
    let mut result = Vec::new();
    let mut captures = PRODUCT.create_captures();
    loop {
        PRODUCT.captures(remaining, &mut captures);
        let Some(span) = captures.get_group(1) else {
            break;
        };
        let token = &remaining[span.range()];
        if !MARK.is_match(token) {
            let key = match token.strip_prefix("FC2") {
                Some(tail) => format!(
                    "FC2-PPV-{}",
                    tail.trim_start_matches(|c: char| !c.is_ascii_digit())
                ),
                None => token.to_owned(),
            };
            if !result.contains(&key) {
                result.push(key);
            }
        }
        // A separator after this product may also start the next match.
        remaining = &remaining[span.end..];
    }
    result
}

pub struct Quality {
    pub trailer: bool,
    pub edition: usize,
    pub preferred: bool,
    pub resolution: i128,
    pub seeders: i128,
    pub promotions: i128,
    pub size: i128,
    pub key: String,
}

pub fn rank(rows: &[Quality], limit: usize) -> Vec<usize> {
    let mut selected = (0..rows.len()).collect::<Vec<_>>();
    selected.sort_by_key(|&index| {
        let row = &rows[index];
        (
            row.trailer,
            row.edition,
            !row.preferred,
            Reverse(row.resolution),
            Reverse(row.seeders),
            row.promotions,
            Reverse(row.size),
            row.key.as_str(),
        )
    });
    selected.truncate(limit);
    selected
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compact_edition_markers_never_remove_a_product_letter() {
        assert_eq!(titles("ABC-123-2160pT28-612-CD1.mkv"), ["ABC-123"]);
        assert_eq!(titles("ABC-123CD1 ABC-124PART2"), ["ABC-123", "ABC-124"]);
        assert_eq!(titles("DANDY-851CCD2"), ["DANDY-851C"]);
        assert_eq!(titles("FC2 PPV 1234567 FC2-1234567"), ["FC2-PPV-1234567"]);
        assert_eq!(titles("FC21234567"), ["FC2-PPV-1234567"]);
        assert_eq!(
            titles("092415_001@s2mbd-242T28-612-CD1.mkv"),
            ["092415_001", "242T28-612"]
        );
        assert_eq!(
            titles("ABC-123_DANDY-851C→ABC-234"),
            ["ABC-123", "DANDY-851C", "ABC-234"]
        );
        assert_eq!(titles("DANDY-851C 1080p"), ["DANDY-851C"]);
        assert_eq!(titles("ABC-123-CH UHD"), ["ABC-123"]);
        assert_eq!(titles("ABC-123-UC FHD"), ["ABC-123"]);
        assert_eq!(titles("FC2-PPV-1234567 1080p"), ["FC2-PPV-1234567"]);
        assert_eq!(titles("PCHX-701-CD1.mp4"), ["PCHX-701"]);
        assert_eq!(titles("PCHX-701 CD-01.mp4"), ["PCHX-701"]);
        assert_eq!(titles("ABC-123 ABC123B"), ["ABC-123", "ABC123B"]);
        assert_eq!(
            titles("092415_001__092415-001"),
            ["092415_001", "092415-001"]
        );
        assert_eq!(
            titles("【高清】T28-612 MKBD-S123 HD-1080p"),
            ["T28-612", "MKBD-S123"]
        );
        assert_eq!(titles("PCHX-701 XYZ-999"), ["PCHX-701", "XYZ-999"]);
        assert_eq!(titles("XYZ-998_ABC-123-UC"), ["XYZ-998", "ABC-123"]);
    }
    #[test]
    fn trailer_and_edition_preferences_precede_density_and_availability() {
        let rows: Vec<_> = (0..1000)
            .map(|i| Quality {
                trailer: i % 2 == 1,
                edition: (i % 3) as usize,
                preferred: i % 7 == 0,
                resolution: 1080,
                seeders: i,
                promotions: 0,
                size: 1,
                key: i.to_string(),
            })
            .collect();
        assert_eq!(rank(&rows, 3), [966, 924, 882]);
        assert!(rank(&rows, 0).is_empty());
    }
}
