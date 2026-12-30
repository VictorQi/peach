//! Read bounded actor cards without mixing a title, product or date from another link.
use html5gum::{DefaultEmitter, Token, Tokenizer};
use std::collections::{HashMap, HashSet};
use std::str;

pub type Card = (String, String, String, String);
pub type Page = (String, Vec<String>, Vec<Card>);

#[derive(Default)]
struct Listing {
    href: String,
    product: String,
    title: String,
    date: String,
    titles: usize,
    products: usize,
    dates: usize,
}

impl Listing {
    fn finish(self) -> Option<Card> {
        if (self.titles, self.products, self.dates) != (1, 1, 1) {
            return None;
        }
        let date = self.date.trim().get(..10)?;
        if !date.bytes().enumerate().all(|(pos, c)| match pos {
            4 | 7 => c == b'-',
            _ => c.is_ascii_digit(),
        }) {
            return None;
        }
        Some((self.href, self.product, self.title, date.to_owned()))
    }
}

#[derive(Default)]
enum Field {
    #[default]
    Other,
    Title,
    Number,
    Date,
    Actor,
    Info,
}

fn valid(href: &str) -> bool {
    href.strip_prefix("/v/").is_some_and(|id| {
        (1..=64).contains(&id.len()) && id.bytes().all(|byte| byte.is_ascii_alphanumeric())
    })
}

pub fn cards(page: &str, limit: usize) -> Option<Page> {
    if page.len() > 2 * 1024 * 1024 || limit == 0 {
        return None;
    }
    let mut emitter = DefaultEmitter::<()>::default();
    emitter.naively_switch_states(true);
    let mut rows = Vec::new();
    let mut focus = Field::Other;
    let mut listing: Option<Listing> = None;
    let mut name = String::new();
    let mut meta = Vec::new();
    for (n, event) in Tokenizer::new_with_emitter(page.as_bytes(), emitter).enumerate() {
        if n >= 100_000 {
            return None;
        }
        match event.ok()? {
            Token::StartTag(tag) => {
                let attr = |key: &[u8]| {
                    tag.attributes
                        .get(key)
                        .and_then(|v| str::from_utf8(v).ok())
                        .unwrap_or_default()
                };
                let class =
                    |value: &str| attr(b"class").split_ascii_whitespace().any(|s| s == value);
                let tag_name = tag.name.as_slice();
                if tag_name == b"a" {
                    focus = Field::Other;
                    let href = attr(b"href");
                    listing = (class("box") && valid(href)).then(|| Listing {
                        href: href.to_owned(),
                        ..Listing::default()
                    });
                } else if let Some(item) = listing.as_mut() {
                    match tag_name {
                        b"div" if class("video-title") => {
                            item.titles += 1;
                            focus = Field::Title;
                        }
                        b"strong" if matches!(focus, Field::Title | Field::Number) => {
                            item.products += 1;
                            focus = Field::Number;
                        }
                        b"div" if class("meta") => {
                            item.dates += 1;
                            focus = Field::Date;
                        }
                        _ => {}
                    }
                } else if tag_name == b"span" && class("actor-section-name") && name.is_empty() {
                    focus = Field::Actor;
                } else if tag_name == b"span" && class("section-meta") && meta.len() < 32 {
                    meta.push(String::new());
                    focus = Field::Info;
                }
            }
            Token::String(value) => {
                let text = str::from_utf8(&value).ok()?;
                match (&focus, listing.as_mut()) {
                    (Field::Title, Some(item)) => item.title.push_str(text),
                    (Field::Number, Some(item)) => item.product.push_str(text),
                    (Field::Date, Some(item)) => item.date.push_str(text),
                    (Field::Actor, None) => name.push_str(text),
                    (Field::Info, None) => meta.last_mut()?.push_str(text),
                    _ => {}
                }
            }
            Token::EndTag(tag) => match tag.name.as_slice() {
                b"a" => {
                    if let Some(card) = listing.take().and_then(Listing::finish) {
                        rows.push(card);
                        if rows.len() >= limit {
                            break;
                        }
                    }
                    focus = Field::Other;
                }
                b"strong" if matches!(focus, Field::Number) => focus = Field::Title,
                b"div" => focus = Field::Other,
                b"span" if listing.is_none() => focus = Field::Other,
                _ => {}
            },
            _ => {}
        }
    }
    Some((name, meta, rows))
}

pub const SEEN: &str = "SELECT item_key FROM feed_item WHERE source_id=? AND item_key IN (SELECT value FROM json_each(?))";
pub const RECORDED: &str = "SELECT DISTINCT normalise_code_key(code) FROM feed_discovery
 WHERE normalise_code_key(code) IN (SELECT value FROM json_each(?1))";
pub const IN_LIBRARY:&str="SELECT DISTINCT normalise_code_key(coalesce(nullif(code,''),peach_release_filename(name)))
 FROM asset WHERE medium='video' AND coalesce(disposal,'')<>'vanished'
 AND normalise_code_key(coalesce(nullif(code,''),peach_release_filename(name))) IN (SELECT value FROM json_each(?1))";

pub type Entry = (String, Option<String>);

pub fn fresh(entries: &[Entry], known: &HashSet<String>) -> (Vec<usize>, usize) {
    let mut first: HashMap<&str, usize> = HashMap::new();
    let mut conflicts = HashSet::new();
    for (index, (key, code)) in entries.iter().enumerate() {
        if key.trim().is_empty() || known.contains(key) || conflicts.contains(key.as_str()) {
            continue;
        }
        if let Some(&previous) = first.get(key.as_str()) {
            match (&entries[previous].1, code) {
                (Some(old), Some(current)) if old != current => {
                    first.remove(key.as_str());
                    conflicts.insert(key.as_str());
                }
                (None, Some(_)) => {
                    first.insert(key, index);
                }
                _ => {}
            }
        } else {
            first.insert(key, index);
        }
    }
    let mut positions: Vec<usize> = first.into_values().collect();
    positions.sort_unstable();
    (positions, conflicts.len())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn incomplete_cards_cannot_borrow_the_next_name_or_date() {
        let first = r#"<a href="/v/bad" class="box"><div>missing</div></a>"#;
        let second = r#"<a href="/v/half" class="box"><div class="video-title"><strong>PCHX-204</strong> Lake</div></a>"#;
        let valid = r#"<a href="/v/ok" class="box"><div class="video-title"><strong>PCHX-205C</strong> 中文 <i>2020</i></div><div class="meta">2026-08-08</div></a>"#;
        let page = format!("{first}{second}{valid}");
        assert_eq!(
            cards(&page, 200).unwrap().2,
            [(
                "/v/ok".to_owned(),
                "PCHX-205C".to_owned(),
                " 中文 2020".to_owned(),
                "2026-08-08".to_owned()
            )]
        );
        assert!(cards(first, 200).unwrap().2.is_empty());
        assert!(cards(second, 200).unwrap().2.is_empty());
        assert_eq!(cards(&valid.repeat(220), 200).unwrap().2.len(), 200);
    }
    #[test]
    fn class_order_escaping_and_page_limits_apply_to_the_whole_document() {
        let valid = r#"<a class='item box selected' data-id=1 href='/v/REAL'><div class="video-title"><strong>SSIS-950C</strong> Lake &amp; snow</div><div class=meta>2026-04-01</div></a>"#;
        let start = r#"<span class='actor-section-name'>Lake &amp; Hill</span><span class='section-meta'>1</span>"#;
        let broken = r#"<a href="/v/broken" class="box"><div class="video-title"><strong>TEST-333</strong> other</div>"#;
        let mixed = format!("{start}<script>{valid}</script><!--{valid}-->{broken}{valid}");
        let (name, labels, rows) = cards(&mixed, 200).unwrap();
        assert_eq!(name, "Lake & Hill");
        assert_eq!(labels, vec!["1"]);
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0].0, "/v/REAL");
        assert_eq!(rows[0].1, "SSIS-950C");
        assert_eq!(rows[0].2.trim(), "Lake & snow");
        assert!(
            cards(&valid.replace("/v/REAL", "/v/REAL/other"), 200)
                .unwrap()
                .2
                .is_empty()
        );
        assert!(
            cards(
                &valid.replace("</strong>", "</strong><strong>TEST-111</strong>"),
                200
            )
            .unwrap()
            .2
            .is_empty()
        );
        assert!(cards(&"<div></div>".repeat(51000), 200).is_none());
        assert!(cards(&"a".repeat(2 * 1024 * 1024 + 1), 200).is_none());
    }
    #[test]
    fn later_conflicting_numbers_never_claim_a_shared_item_key() {
        let entries = vec![
            ("a".into(), Some("TEST-123".into())),
            ("b".into(), None),
            ("a".into(), Some("TEST-123C".into())),
            ("b".into(), Some("TEST-003".into())),
            ("a".into(), Some("TEST-123".into())),
            ("old".into(), Some("TEST-020".into())),
            ("b".into(), Some("TEST-003".into())),
            (" ".into(), None),
            ("c".into(), None),
        ];
        assert_eq!(
            fresh(&entries, &HashSet::from(["old".into()])),
            (vec![3, 8], 1)
        );
    }

    #[test]
    fn generated_duplicate_groups_match_only_unambiguous_fresh_entries_in_source_order() {
        let mut rng = 7_u32;
        for _ in 0..128 {
            let rows: Vec<_> = (0..200)
                .map(|_| {
                    rng = rng.wrapping_mul(1664525).wrapping_add(1013904223);
                    (
                        (rng % 61).to_string(),
                        (!rng.is_multiple_of(4)).then(|| format!("TEST-{}", (rng >> 16) % 17)),
                    )
                })
                .collect();
            let known = HashSet::from(["5".into(), "9".into()]);
            let (found, n) = fresh(&rows, &known);
            let mut expected = Vec::new();
            let mut conflicts = 0;
            for k in 0..61 {
                let key = k.to_string();
                if known.contains(&key) {
                    continue;
                }
                let matches: Vec<_> = rows
                    .iter()
                    .enumerate()
                    .filter(|(_, row)| row.0 == key)
                    .collect();
                let codes: HashSet<_> = matches
                    .iter()
                    .filter_map(|(_, row)| row.1.as_ref())
                    .collect();
                if codes.len() > 1 {
                    conflicts += 1;
                } else if let Some((i, _)) = matches
                    .iter()
                    .find(|(_, r)| r.1.is_some())
                    .or_else(|| matches.first())
                {
                    expected.push(*i);
                }
            }
            expected.sort_unstable();
            assert_eq!((found, n), (expected, conflicts));
        }
    }
}
