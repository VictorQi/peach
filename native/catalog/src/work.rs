//! Projection of catalog and source evidence for the original work and review pages.
use std::collections::HashMap;

pub const LOCAL: &str = "SELECT title,studio,release_date,performers,cover_url,link
    FROM feed_discovery
    WHERE instr(code,?2)>0 AND instr(upper(code),?3)>0 AND normalise_code_key(code)=?1
    ORDER BY coalesce(nullif(release_date,''),discovered_at) DESC,id DESC LIMIT 1";
/// Cheap checks on literal fragments precede the catalog normalization callback.
/// Neither check establishes identity. Special forms use the canonical test alone.
pub fn lookup(code: &str) -> (&str, &str, &str) {
    if let Some((prefix, tail)) = code.split_once('-')
        && !prefix.is_empty()
        && prefix.bytes().all(|b| b.is_ascii_uppercase())
        && let Some(digits) = tail.get(..tail.bytes().take_while(u8::is_ascii_digit).count())
        && !digits.is_empty()
    {
        return (code, digits.trim_start_matches('0'), prefix);
    }
    (code, "", "")
}

pub const WANTED: &str = "SELECT id FROM want_item WHERE code_key=? AND state<>'acquired' LIMIT 1";

pub fn valid_code(raw: &str) -> bool {
    (2..=64).contains(&raw.len())
        && raw
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}
pub fn valid_source(value: &str) -> bool {
    (1..=128).contains(&value.len()) && value.bytes().all(|b| b.is_ascii_alphanumeric())
}

#[derive(PartialEq, Debug)]
pub enum Evidence {
    Ambiguous,
    Changed,
    Compatible,
}

pub fn evidence(observed: Option<&[String]>, saved: Option<&str>) -> Evidence {
    let Some(ids) = observed else {
        return Evidence::Compatible;
    };
    match ids {
        [id] if valid_source(id) => {
            if saved.is_some_and(|old| old != id) {
                Evidence::Changed
            } else {
                Evidence::Compatible
            }
        }
        _ => Evidence::Ambiguous,
    }
}

#[derive(Default)]
pub struct Header {
    pub title: Option<String>,
    pub day: Option<String>,
    pub studio: Option<String>,
}

fn nonempty(value: Option<String>) -> Option<String> {
    value.filter(|s| !s.is_empty())
}

impl Header {
    pub fn overlay(self, code: String, source: Self, original: Option<String>) -> Self {
        Self {
            title: nonempty(original)
                .or_else(|| nonempty(source.title))
                .or_else(|| nonempty(self.title))
                .or(Some(code)),
            day: nonempty(source.day).or(self.day),
            studio: nonempty(source.studio).or(self.studio),
        }
    }
}

pub struct Review {
    pub index: usize,
    pub id: String,
    pub anonymous: bool,
}

/// Fingerprints deliberately omit the page. A repeated source page must not
/// look like another batch of new comments.
pub fn reviews(
    rows: Vec<(usize, String, bool, String)>,
    page: usize,
    size: usize,
    last: usize,
) -> (Vec<Review>, bool) {
    let mut copies = HashMap::new();
    let items: Vec<_> = rows
        .into_iter()
        .take_while(|(index, _, _, _)| *index < size)
        .map(|(index, id, anonymous, bytes)| {
            let id = if id.is_empty() {
                let hash = crate::digest_hex(bytes.as_bytes());
                let ordinal = copies.entry(hash.clone()).or_insert(0usize);
                *ordinal += 1;
                format!("local-{hash}-{ordinal}")
            } else {
                id
            };
            Review {
                index,
                id,
                anonymous,
            }
        })
        .collect();
    let more = items.len() == size && page < last;
    (items, more)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fragments_preserve_padding_separators_and_product_suffixes() {
        assert_eq!(lookup("HEYZO-0707"), ("HEYZO-0707", "707", "HEYZO"));
        assert_eq!(lookup("ABP-001C"), ("ABP-001C", "1", "ABP"));
        assert_eq!(lookup("FC2-PPV-1234567"), ("FC2-PPV-1234567", "", ""));
        assert_eq!(lookup("092415_001"), ("092415_001", "", ""));
    }

    #[test]
    fn identity_changes_never_revive_old_previews() {
        assert_eq!(evidence(None, Some("Known")), Evidence::Compatible);
        let keys = ["Current".to_string(), "Rival".to_string()];
        assert_eq!(evidence(Some(&keys), Some("Current")), Evidence::Ambiguous);
        assert_eq!(evidence(Some(&keys[..1]), Some("Old")), Evidence::Changed);
        assert_eq!(
            evidence(Some(&keys[..1]), Some("Current")),
            Evidence::Compatible
        );
        assert!(!valid_source("a/b"));
        assert!(!valid_code("C:\\movie.mp4"));
        assert!(valid_code("259LUXU-891"));
        assert!(valid_code("092415_001"));
    }
    #[test]
    fn original_title_wins_and_local_fields_survive_partial_data() {
        let saved = Header {
            title: Some("local".into()),
            day: Some("2020-01-02".into()),
            studio: None,
        };
        let remote = Header {
            title: Some("display".into()),
            day: Some(String::new()),
            studio: Some("studio".into()),
        };
        let output = saved.overlay("TEST-001".into(), remote, Some("original".into()));
        assert_eq!(output.title.as_deref(), Some("original"));
        assert_eq!(output.day.as_deref(), Some("2020-01-02"));
        assert_eq!(output.studio.as_deref(), Some("studio"));
    }
    #[test]
    fn repeated_pages_reuse_comment_keys_and_never_allow_a_ninth_page() {
        let rows = || {
            (0..12)
                .map(|i| (i, String::new(), i == 0, format!("comment-{}", i / 2)))
                .collect()
        };
        let (first, more) = reviews(rows(), 1, 10, 8);
        let (last, again) = reviews(rows(), 8, 10, 8);
        assert_eq!(first.len(), 10);
        assert_ne!(first[0].id, first[1].id);
        assert_eq!(first[0].id, last[0].id);
        assert!(more && !again && first[0].anonymous);
    }
}
