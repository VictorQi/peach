#![forbid(unsafe_code)]

use std::collections::{HashMap, HashSet};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Access {
    Member,
    Subscription,
    WrongOrigin,
    NotPrivate,
    SignIn,
}

pub fn access(origin: bool, private: bool, member: bool, shared: bool) -> Access {
    match (origin, private, member, shared) {
        (false, _, _, _) => Access::WrongOrigin,
        (_, false, _, _) => Access::NotPrivate,
        (_, _, true, _) => Access::Member,
        (_, _, _, true) => Access::Subscription,
        _ => Access::SignIn,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProviderError {
    Private,
    Missing,
}

/// 共享订阅只能走授权连接。显式选择优先于任务配置和系统默认。
pub fn provider<'a>(
    selected: Option<&'a str>,
    task: Option<&'a str>,
    default: Option<&'a str>,
    shared: bool,
) -> Result<&'a str, ProviderError> {
    match (shared, selected) {
        (true, None | Some("openai-oauth")) => Ok("openai-oauth"),
        (true, Some(_)) => Err(ProviderError::Private),
        (false, _) => selected.or(task).or(default).ok_or(ProviderError::Missing),
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Attachment {
    Absent,
    Image,
    Video,
    Text,
    InvalidText,
    Multiple,
}

pub fn attachment(image: bool, video: bool, text: Option<&str>, limit: usize) -> Attachment {
    match (image, video, text) {
        (false, false, None) => Attachment::Absent,
        (true, false, None) => Attachment::Image,
        (false, true, None) => Attachment::Video,
        (false, false, Some(value)) => {
            if value.len() > limit || value.contains('\0') || value.trim().is_empty() {
                Attachment::InvalidText
            } else {
                Attachment::Text
            }
        }
        _ => Attachment::Multiple,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SearchMode {
    Model,
    Local,
    Disabled,
}

pub fn search_mode(enabled: bool, attached: bool) -> SearchMode {
    match (enabled, attached) {
        (true, _) => SearchMode::Model,
        (false, false) => SearchMode::Local,
        (false, true) => SearchMode::Disabled,
    }
}

fn field<'a>(data: &'a HashMap<String, String>, key: &str, limit: usize) -> &'a str {
    data.get(key)
        .filter(|text| text.chars().count() <= limit && !text.bytes().any(|c| c.is_ascii_control()))
        .map_or("", |text| text.trim())
}

fn choices(raw: &str, max: usize, allow: impl Fn(&str) -> bool) -> String {
    let mut seen = HashSet::new();
    raw.split(',')
        .map(str::trim)
        .filter(|v| !v.is_empty() && allow(v) && seen.insert(*v))
        .take(max)
        .collect::<Vec<_>>()
        .join(",")
}

fn date(text: &str) -> Option<&str> {
    if text.len() != 10 || !text.is_ascii() || &text[4..5] != "-" || &text[7..8] != "-" {
        return None;
    }
    let decimal = |s: &str| {
        s.bytes()
            .all(|b| b.is_ascii_digit())
            .then(|| s.parse::<u16>().ok())
            .flatten()
    };
    let year = decimal(&text[..4])?;
    let month = decimal(&text[5..7])?;
    let day = decimal(&text[8..])?;
    let days = match month {
        2 if year.is_multiple_of(400) || (year.is_multiple_of(4) && !year.is_multiple_of(100)) => {
            29
        }
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        1..=12 => 31,
        _ => return None,
    };
    (year != 0 && (1..=days).contains(&day)).then_some(text)
}

/// 只接受查询条件，忽略模型返回的结果、标识和写入指令。保留首次选择的顺序。
pub fn filters(
    data: &HashMap<String, String>,
    scope: &str,
    tags: &HashSet<String>,
    states: &HashSet<String>,
    languages: &HashSet<String>,
    sorts: &HashSet<String>,
) -> Vec<(&'static str, String)> {
    let mut result = Vec::new();
    let mut push = |key, value: String| {
        if !value.is_empty() {
            result.push((key, value));
        }
    };
    if matches!(scope, "library" | "both") {
        for key in ["q", "performer", "studio"] {
            push(key, field(data, key, 100).to_owned());
        }
        push(
            "tag",
            choices(field(data, "tag", 180), 5, |v| tags.contains(v)),
        );
        push(
            "year",
            choices(field(data, "year", 249), 50, |v| {
                v.len() == 4 && !v.starts_with('0') && v.bytes().all(|c| c.is_ascii_digit())
            }),
        );
        for (key, allowed) in [("state", states), ("translation_missing", languages)] {
            push(
                key,
                choices(field(data, key, 48), allowed.len(), |v| allowed.contains(v)),
            );
        }
        let sort = field(data, "sort", 18);
        if sorts.contains(sort) {
            push("sort", sort.to_owned());
        }
        let from = date(field(data, "releaseFrom", 10));
        let to = date(field(data, "releaseTo", 10));
        if !matches!((from,to), (Some(a),Some(b)) if a > b) {
            push("releaseFrom", from.unwrap_or_default().to_owned());
            push("releaseTo", to.unwrap_or_default().to_owned());
        }
    }
    if matches!(scope, "external" | "both") {
        push("outside", field(data, "outside", 100).to_owned());
    }
    result
}

/// 文字建议须有原文逐字证据。视觉任务的证据说明由用户对照所选图片判断。
pub fn evidence(
    rows: &[(String, String)],
    allowed: &HashSet<String>,
    source: Option<&[String]>,
) -> Vec<usize> {
    let mut seen = HashSet::new();
    rows.iter()
        .take(8)
        .enumerate()
        .filter_map(|(index, (tag, quote))| {
            (allowed.contains(tag)
                && (1..=240).contains(&quote.trim().chars().count())
                && source.is_none_or(|fields| fields.iter().any(|text| text.contains(quote)))
                && seen.insert(tag))
            .then_some(index)
        })
        .collect()
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ReviewError {
    Invalid,
    Changed,
}

/// 先核对整个选择再返回写入顺序，任一条失效都不能部分确认。
pub fn select<'a>(
    chosen: &'a [String],
    candidates: &HashSet<String>,
    existing: &HashSet<String>,
) -> Result<Vec<&'a str>, ReviewError> {
    if chosen.is_empty() || chosen.iter().any(|tag| !candidates.contains(tag)) {
        return Err(ReviewError::Invalid);
    }
    if chosen.iter().any(|tag| existing.contains(tag)) {
        return Err(ReviewError::Changed);
    }
    let mut seen = HashSet::new();
    Ok(chosen
        .iter()
        .map(String::as_str)
        .filter(|tag| seen.insert(*tag))
        .collect())
}

pub fn translation((title, summary): (&str, &str), (has_title, has_summary): (bool, bool)) -> bool {
    [(title, has_title), (summary, has_summary)]
        .into_iter()
        .all(|(value, required)| {
            value.chars().count() <= 10_000 && value.trim().is_empty() != required
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn origin_and_private_network_are_required_before_any_sharing_grant() {
        for mask in 0..16 {
            let [origin, private, full, shared] = [1, 2, 4, 8].map(|bit| mask & bit != 0);
            let decision = access(origin, private, full, shared);
            assert_eq!(
                matches!(decision, Access::Member | Access::Subscription),
                origin && private && (full || shared)
            );
            assert_eq!(
                decision == Access::Subscription,
                origin && private && !full && shared
            );
        }
        assert_eq!(
            provider(Some("keyed"), None, None, true),
            Err(ProviderError::Private)
        );
        assert_eq!(
            provider(None, Some("keyed"), None, true),
            Ok("openai-oauth")
        );
        assert_eq!(
            provider(None, None, None, false),
            Err(ProviderError::Missing)
        );
        assert_eq!(
            provider(Some("picked"), Some("saved"), Some("default"), false),
            Ok("picked")
        );
    }

    #[test]
    fn a_single_attachment_is_bounded_in_utf8_bytes() {
        assert_eq!(search_mode(false, true), SearchMode::Disabled);
        assert_eq!(search_mode(false, false), SearchMode::Local);
        assert_eq!(search_mode(true, true), SearchMode::Model);
        assert_eq!(search_mode(true, false), SearchMode::Model);
        assert_eq!(attachment(false, false, None, 0), Attachment::Absent);
        assert_eq!(attachment(false, false, Some("读"), 3), Attachment::Text);
        assert_eq!(
            attachment(false, false, Some("读"), 2),
            Attachment::InvalidText
        );
        for value in ["\0note", "", "\t "] {
            assert_eq!(
                attachment(false, false, Some(value), 12),
                Attachment::InvalidText
            );
        }
        assert_eq!(attachment(true, false, Some("x"), 2), Attachment::Multiple);
        assert_eq!(attachment(true, true, None, 2), Attachment::Multiple);
    }

    #[test]
    fn previous_filters_never_cross_scope_and_untrusted_results_are_ignored() {
        let mut input = HashMap::from([
            ("q".into(), "  一  ".into()),
            ("year".into(), "2000,2000,0000,2024".into()),
            ("releaseFrom".into(), "2024-02-29".into()),
            ("releaseTo".into(), "2024-01-01".into()),
            ("outside".into(), "movie".into()),
            ("items".into(), "private".into()),
            ("tag".into(), "b,a,b,fake,c,d,e,f".into()),
            ("state".into(), "fresh,later,fresh".into()),
        ]);
        let tags = HashSet::from_iter(["a", "b", "c", "d", "e", "f"].map(String::from));
        let states = HashSet::from(["fresh".into(), "later".into()]);
        let empty = HashSet::new();
        let filter = |data: &_, scope| filters(data, scope, &tags, &states, &empty, &empty);
        assert_eq!(
            filter(&input, "external"),
            [("outside", "movie".to_string())]
        );
        let local = filter(&input, "library");
        assert_eq!(
            local,
            [
                ("q", "一".into()),
                ("tag", "b,a,c,d,e".into()),
                ("year", "2000,2024".into()),
                ("state", "fresh,later".into())
            ]
        );
        input.insert("releaseTo".into(), "2023-02-29".into());
        assert!(filter(&input, "both").contains(&("releaseFrom", "2024-02-29".into())));
        let mut seed: u32 = 0x95ad_1015;
        for _ in 0..512 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let query = if seed & 1 == 0 { "读" } else { "\n" }.repeat((seed % 126) as usize);
            input.insert("q".into(), query.clone());
            let clean = filter(&input, "library");
            assert_eq!(
                clean.iter().any(|(key, _)| *key == "q"),
                !query.trim().is_empty() && query.chars().count() <= 100
            );
            let round_trip = clean
                .iter()
                .map(|(k, v)| (k.to_string(), v.clone()))
                .collect();
            assert_eq!(filter(&round_trip, "library"), clean);
        }
    }

    #[test]
    fn review_is_limited_to_supported_evidence_and_explicit_selections() {
        let candidates = [
            ("tag".into(), "unseen".into()),
            ("tag".into(), "word".into()),
            ("tag".into(), "word".into()),
            ("unknown".into(), "word".into()),
        ];
        let allowed = HashSet::from(["tag".to_string()]);
        assert_eq!(
            evidence(&candidates, &allowed, Some(&["one word".into()])),
            [1]
        );
        assert_eq!(evidence(&candidates, &allowed, None), [0]);
        let chosen = vec!["tag".into(), "tag".into()];
        assert_eq!(select(&chosen, &allowed, &HashSet::new()), Ok(vec!["tag"]));
        assert_eq!(
            select(&chosen, &allowed, &allowed),
            Err(ReviewError::Changed)
        );
        assert_eq!(select(&[], &allowed, &allowed), Err(ReviewError::Invalid));
        assert_eq!(
            select(&["x".into()], &allowed, &HashSet::new()),
            Err(ReviewError::Invalid)
        );
        assert!(translation(("题", ""), (true, false)));
        assert!(!translation(("题", "extra"), (true, false)));
        assert!(!translation((" ", "ok"), (true, true)));
        assert!(!translation((&"字".repeat(10_001), ""), (true, false)));
    }
}
