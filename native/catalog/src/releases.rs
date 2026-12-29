//! New-release selection. Inputs already use the catalog's identity and Unicode normalization.
use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};

fn contains_quantity(title: &str, unit: &str, minimum: u32) -> bool {
    title.match_indices(unit).any(|(offset, _)| {
        let before = title[..offset].trim_end();
        let digits = before
            .rsplit(|ch: char| !ch.is_ascii_digit())
            .next()
            .unwrap_or("");
        !digits.is_empty() && digits.parse::<u32>().unwrap_or(u32::MAX) >= minimum
    })
}

pub fn compilation(title: &str, names: &str, excerpt: bool) -> Option<&'static str> {
    if excerpt {
        return Some("excerpt");
    }
    let cast = names
        .split('、')
        .filter(|name| !name.trim().is_empty())
        .take(8)
        .count();
    if cast == 8 {
        return Some("group");
    }
    let marked = title
        .split(|c: char| !c.is_ascii_alphabetic())
        .any(|word| word == "BEST")
        || ["ベスト", "総集編", "傑作選"]
            .iter()
            .any(|word| title.contains(word))
        || contains_quantity(title, "時間", 4)
        || contains_quantity(title, "分", 240)
        || contains_quantity(title, "連発", 0);
    marked.then_some(if cast == 1 { "solo" } else { "group" })
}

/// Use the latest visible snapshot for each ledger key before resolving entities or reading artwork.
pub fn unique(items: &[(String, String, i64)]) -> Vec<usize> {
    let mut by_key = HashMap::with_capacity(items.len());
    let mut selected = Vec::with_capacity(items.len());
    for (index, (key, date, id)) in items.iter().enumerate() {
        if key.is_empty() {
            selected.push(index);
            continue;
        }
        let slot = *by_key.entry(key).or_insert_with(|| {
            selected.push(index);
            selected.len() - 1
        });
        let prior = &items[selected[slot]];
        if (date, id) > (&prior.1, &prior.2) {
            selected[slot] = index;
        }
    }
    selected
}

#[derive(Debug, Clone, Copy)]
pub enum Sort {
    Release,
    Code,
    Score,
    Shuffle,
}

pub struct Order {
    pub day: String,
    pub id: i64,
    pub text: Option<String>,
    pub value: Option<f64>,
}

fn known<T: PartialOrd>(a: Option<&T>, b: Option<&T>, desc: bool) -> Ordering {
    match (a, b) {
        (None, None) => Ordering::Equal,
        (Some(_), None) => Ordering::Less,
        (None, Some(_)) => Ordering::Greater,
        (Some(x), Some(y)) => {
            let order = x.partial_cmp(y).unwrap_or(Ordering::Equal);
            if desc { order.reverse() } else { order }
        }
    }
}

pub fn order(items: &[Order], sort: Sort, descending: bool) -> Vec<usize> {
    let mut indexes: Vec<_> = (0..items.len()).collect();
    indexes.sort_by(|&left, &right| {
        let a = &items[left];
        let b = &items[right];
        let recent = || (&b.day, b.id).cmp(&(&a.day, a.id));
        match sort {
            Sort::Release => {
                if descending {
                    recent()
                } else {
                    recent().reverse()
                }
            }
            Sort::Code => known(a.text.as_ref(), b.text.as_ref(), descending).then_with(recent),
            Sort::Shuffle => known(a.text.as_ref(), b.text.as_ref(), false).then_with(recent),
            Sort::Score => known(a.value.as_ref(), b.value.as_ref(), descending).then_with(recent),
        }
    });
    indexes
}

#[derive(Default)]
pub struct Facet {
    exact: String,
    selection: Option<(bool, HashSet<String>)>,
}

impl Facet {
    pub fn new(exact: String, choices: Option<(bool, Vec<String>)>) -> Self {
        Self {
            exact,
            selection: choices.map(|(exclude, names)| (exclude, names.into_iter().collect())),
        }
    }

    fn accepts(&self, names: &[String]) -> bool {
        (self.exact.is_empty() || names.contains(&self.exact))
            && self.selection.as_ref().is_none_or(|(exclude, choices)| {
                names.iter().any(|value| choices.contains(value)) != *exclude
            })
    }
}

#[derive(Default)]
pub struct Filters {
    pub query: String,
    pub code: String,
    pub performer: Facet,
    pub studio: Facet,
    pub tag: Facet,
}

pub struct Candidate {
    pub in_range: bool,
    pub text: String,
    pub code: String,
    pub people: Vec<String>,
    pub studio: Option<String>,
    pub tags: Vec<String>,
}

impl Filters {
    /// The first result controls inclusion. Each following result ignores only its own column.
    pub fn matches(&self, row: &Candidate) -> (bool, bool, bool, bool) {
        if !row.in_range || !row.text.contains(&self.query) || !row.code.contains(&self.code) {
            return (false, false, false, false);
        }
        let people = self.performer.accepts(&row.people);
        let studio = self.studio.accepts(row.studio.as_slice());
        let tags = self.tag.accepts(&row.tags);
        (
            people && studio && tags,
            studio && tags,
            people && tags,
            people && studio,
        )
    }
}

pub const LIMIT: usize = 100;
pub fn codes(input: Vec<String>, limit: usize) -> Vec<String> {
    let mut known = HashSet::new();
    input
        .into_iter()
        .filter(|key| !key.is_empty() && known.insert(key.clone()))
        .take(limit.min(LIMIT))
        .collect()
}

pub fn unread(input: Vec<(String, bool)>) -> Vec<String> {
    input
        .into_iter()
        .filter_map(|(code, pending)| pending.then_some(code))
        .collect()
}

pub fn pending(done: bool, retry_after: f64, now: f64, refresh: bool, fresh: bool) -> bool {
    !done && retry_after <= now && (refresh || !fresh)
}

pub fn metadata_state(present: bool, complete: bool, fresh: bool, failed: bool) -> &'static str {
    match (present, complete, fresh, failed) {
        (false, _, _, true) => "unavailable",
        (false, _, _, false) => "pending",
        (true, _, false, _) | (true, _, _, true) => "stale",
        (true, false, _, _) => "partial",
        (true, true, _, _) => "ready",
    }
}

pub fn active(current: &str, requested: Option<&str>, status: &str) -> bool {
    status == "running" && requested.is_none_or(|id| id == current)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quantities_are_bounded_by_the_release_policy_not_the_size_of_an_integer() {
        let mut seed = 0x593bb713_u32;
        for _ in 0..2048 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let count = (seed % 12) as usize;
            let cast = vec!["actor"; count].join("、");
            let minutes = (seed >> 8) % 500;
            let actual = compilation(&format!("BESTIE {minutes} 分"), &cast, false);
            assert_eq!(actual.is_some(), count >= 8 || minutes >= 240);
            assert_eq!(actual == Some("solo"), count == 1 && minutes >= 240);
            assert_eq!(
                compilation(&format!("{minutes}時間"), "", false).is_some(),
                minutes >= 4
            );
        }
        assert_eq!(compilation("BEST", "one", true), Some("excerpt"));
        assert_eq!(
            compilation(&("9".repeat(5000) + "分"), "one", false),
            Some("solo")
        );
        assert_eq!(
            compilation(&("0".repeat(5000) + "1時間"), "one", false),
            None
        );
    }

    #[test]
    fn new_snapshot_precedes_identity_projection_and_does_not_replace_neighbors() {
        let rows = vec![
            ("A".to_owned(), "2025".to_owned(), 1),
            (String::new(), String::new(), 2),
            ("A".to_owned(), "2026".to_owned(), 3),
            ("B".to_owned(), "2024".to_owned(), 4),
            ("A".to_owned(), "2026".to_owned(), 5),
            (String::new(), String::new(), 6),
        ];
        assert_eq!(unique(&rows), vec![4, 1, 3, 5]);
    }

    #[test]
    fn missing_values_sort_last_and_ties_keep_the_most_recent_date() {
        let row = |id, score| Order {
            id,
            day: "2026-01-01".to_owned(),
            text: None,
            value: score,
        };
        let data = vec![
            row(1, None),
            row(2, Some(3.0)),
            row(8, Some(3.0)),
            row(3, Some(4.0)),
        ];
        assert_eq!(order(&data, Sort::Score, true), [3, 2, 1, 0]);
        assert_eq!(order(&data, Sort::Score, false), [2, 1, 3, 0]);
        assert_eq!(order(&data, Sort::Release, false), [0, 1, 3, 2]);
    }

    #[test]
    fn a_choice_excludes_only_its_own_column_from_counts() {
        let mut filters = Filters {
            studio: Facet::new(String::new(), Some((true, vec!["s".into()]))),
            performer: Facet::new("p".into(), None),
            ..Default::default()
        };
        let row = Candidate {
            in_range: true,
            text: String::new(),
            code: String::new(),
            people: vec!["p".into()],
            studio: Some("s".into()),
            tags: vec![],
        };
        assert_eq!(filters.matches(&row), (false, false, true, false));
        filters.tag = Facet::new(String::new(), Some((false, vec![])));
        assert_eq!(filters.matches(&row), (false, false, false, false));
        filters.studio = Facet::default();
        assert_eq!(filters.matches(&row), (false, false, false, true));
    }

    #[test]
    fn refresh_respects_cooldown_and_late_controls_leave_settled_jobs_alone() {
        assert!(!pending(false, 601.0, 600.0, true, false));
        assert!(pending(false, 600.0, 600.0, true, true));
        assert!(!pending(true, 0.0, 600.0, true, false));
        assert!(!active("new", Some("old"), "running"));
        assert!(!active("new", Some("new"), "complete"));
        assert_eq!(metadata_state(true, true, true, true), "stale");
        assert_eq!(metadata_state(false, false, true, true), "unavailable");
        let candidates = (0..300).map(|x| format!("sample-{}", x / 2)).collect();
        let batch = codes(candidates, usize::MAX);
        assert_eq!(batch.len(), LIMIT);
        assert_eq!(batch.last().unwrap(), "sample-99");
    }
}
