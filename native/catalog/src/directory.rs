//! Physical directory listing and per-file decisions for a catalog folder rule.
#[derive(Eq, PartialEq, Ord, PartialOrd, Debug)]
enum Part {
    Text(String),
    Number(usize, String),
}

fn natural(mut folded: &str) -> Vec<Part> {
    let mut key = Vec::new();
    while let Some(i) = folded.find(|c: char| c.is_ascii_digit()) {
        key.push(Part::Text(folded[..i].to_owned()));
        let digits = &folded[i..];
        let end = digits
            .find(|c: char| !c.is_ascii_digit())
            .unwrap_or(digits.len());
        let value = digits[..end].trim_start_matches('0');
        key.push(Part::Number(value.len(), value.to_owned()));
        folded = &digits[end..];
    }
    key.push(Part::Text(folded.to_owned()));
    key
}

fn page_start(total: usize, limit: usize, offset: usize, focus: Option<usize>) -> usize {
    if let Some(index) = focus {
        index / limit * limit
    } else if offset >= total {
        total.saturating_sub(1) / limit * limit
    } else {
        offset
    }
}

pub type Rule = (String, Vec<String>, bool);

pub fn effective(rules: &[Rule], location: &str, parent: &[String]) -> Option<usize> {
    rules
        .iter()
        .enumerate()
        .rev()
        .filter(|(_, (loc, parts, recursive))| {
            loc == location
                && parent.starts_with(parts)
                && (*recursive || parent.len() == parts.len())
        })
        .max_by_key(|(_, (_, parts, _))| parts.len())
        .map(|(index, _)| index)
}

pub struct Bounds {
    pub min: Option<f64>,
    pub max: Option<f64>,
}
impl Bounds {
    fn matches(&self, value: Option<f64>, timestamp: bool) -> bool {
        let Some(value) = value else { return false };
        value.abs() <= 9_007_199_254_740_991.
            && (timestamp || value >= 0.)
            && self.min.is_none_or(|min| value >= min)
            && self
                .max
                .is_none_or(|max| if timestamp { value < max } else { value <= max })
    }
}

use sha2::{Digest, Sha256};
use std::{
    cmp::Ordering,
    collections::{BTreeMap, HashMap, HashSet},
};

pub struct Entry {
    pub name: String,
    pub folded: String,
    pub folder: bool,
    pub kind: String,
    pub resolution: String,
    pub size: Option<u64>,
    pub modified: Option<f64>,
    pub created: Option<f64>,
    pub duration: Option<f64>,
    pub pixels: Option<i128>,
}

pub type Choices = HashMap<String, (bool, HashSet<String>)>;
pub type Ranges = HashMap<String, (Option<f64>, Option<f64>)>;
pub type Counts = BTreeMap<String, usize>;

pub struct Page {
    pub indices: Vec<usize>,
    pub total: usize,
    pub offset: usize,
    pub types: Counts,
    pub resolutions: Counts,
}

pub struct Query {
    pub sort: String,
    pub descending: bool,
    pub focus: String,
    pub offset: usize,
    pub limit: usize,
    pub choices: Choices,
    pub ranges: Ranges,
}

fn compare<T: PartialOrd>(a: Option<T>, b: Option<T>, descending: bool) -> Ordering {
    match (&a, &b) {
        (Some(a), Some(b)) => {
            let order = a.partial_cmp(b).unwrap_or(Ordering::Equal);
            if descending { order.reverse() } else { order }
        }
        _ => b.is_some().cmp(&a.is_some()),
    }
}

impl Query {
    fn matches(&self, row: &Entry) -> bool {
        self.ranges.iter().all(|(key, &(min, max))| {
            let value = match key.as_str() {
                "size" => row.size.map(|bytes| bytes as f64),
                "modified" => row.modified,
                "created" => row.created,
                "duration" => row.duration,
                _ => return false,
            };
            Bounds { min, max }.matches(value, matches!(key.as_str(), "modified" | "created"))
        })
    }

    fn selected(&self, column: &str, value: &str) -> bool {
        self.choices
            .get(column)
            .is_none_or(|(exclude, set)| set.contains(value) != *exclude)
    }

    fn order(&self, a: &Entry, b: &Entry, names: Ordering) -> Ordering {
        let desc = self.descending;
        b.folder
            .cmp(&a.folder)
            .then_with(|| match self.sort.as_str() {
                "type" => compare(Some(&a.kind), Some(&b.kind), desc),
                "size" => compare(a.size, b.size, desc),
                "modified" => compare(a.modified, b.modified, desc),
                "created" => compare(a.created, b.created, desc),
                "duration" => compare(a.duration, b.duration, desc),
                "resolution" => compare(a.pixels, b.pixels, desc),
                _ if desc => names.reverse(),
                _ => names,
            })
            .then(names)
    }

    pub fn page(&self, rows: &[Entry]) -> Page {
        let mut types = Counts::new();
        let mut resolutions = Counts::new();
        let mut included = Vec::new();
        for (i, row) in rows.iter().enumerate().filter(|(_, r)| self.matches(r)) {
            let kind = self.selected("type", &row.kind);
            let resolution = self.selected("resolution", &row.resolution);
            if resolution {
                *types.entry(row.kind.clone()).or_default() += 1;
            }
            if kind {
                *resolutions.entry(row.resolution.clone()).or_default() += 1;
            }
            if kind && resolution {
                included.push((i, natural(&row.folded)));
            }
        }
        included.sort_by(|(i, k), (j, l)| {
            let (a, b) = (&rows[*i], &rows[*j]);
            self.order(a, b, k.cmp(l).then_with(|| a.name.cmp(&b.name)))
        });
        let total = included.len();
        let selected = (!self.focus.is_empty()).then(|| {
            included
                .iter()
                .position(|(i, _)| rows[*i].name == self.focus)
                .unwrap_or(0)
        });
        let limit = self.limit.clamp(1, 500);
        let offset = page_start(total, limit, self.offset, selected);
        let indices = included
            .into_iter()
            .skip(offset)
            .take(limit)
            .map(|(index, _)| index)
            .collect();
        Page {
            indices,
            total,
            offset,
            types,
            resolutions,
        }
    }
}

pub type Relation = (String, String, String);

pub fn conflict(
    kind: &str,
    name: &str,
    source: &str,
    field: &str,
    owner: &str,
    removed: bool,
    relations: &[Relation],
) -> &'static str {
    if kind.is_empty() {
        return "";
    }
    if owner != source && !field.is_empty() && field != name {
        return "differentOwner";
    }
    if removed || (owner != source && (owner.starts_with("user:") || owner.starts_with("review:")))
    {
        return "perItemConfirmed";
    }
    if relations
        .iter()
        .any(|(k, n, s)| k == kind && n != name && s != source)
    {
        return "differentIdentity";
    }
    ""
}

pub fn plan(
    payload: &[u8],
    previous: Vec<i64>,
    blocked: &[bool],
) -> (String, usize, usize, Vec<usize>) {
    use std::fmt::Write;
    let mut version = String::with_capacity(64);
    for byte in Sha256::digest(payload) {
        write!(&mut version, "{byte:02x}").expect("writing to a String");
    }
    let withdrawn = previous.into_iter().collect::<HashSet<_>>().len();
    let conflicts = blocked
        .iter()
        .enumerate()
        .filter_map(|(i, b)| b.then_some(i))
        .collect::<Vec<_>>();
    (
        version,
        withdrawn,
        blocked.len() - conflicts.len(),
        conflicts,
    )
}

/// The original spelling is kept for the filesystem. Only the trash-name check uses Unicode case folding.
pub fn parts<'a>(value: &'a str, folded: &str, trash: &str) -> Option<Vec<&'a str>> {
    if value.starts_with('/')
        || value.contains(['\\', ':', '\0'])
        || folded.split('/').any(|s| s == trash)
    {
        return None;
    }
    let mut result = Vec::new();
    for component in value.split('/') {
        match component {
            "" | "." => (),
            ".." => return None,
            other => result.push(other),
        }
    }
    Some(result)
}

pub type Status = (Option<String>, Option<String>);
pub type Before = (i64, Vec<String>, Status);
pub type Change = (String, String, Option<String>, Option<String>, i64);

pub enum Operation {
    Move,
    Trash,
    Restore(HashMap<String, Status>),
}

impl Operation {
    pub fn changes(&self, destination: &str, rows: Vec<Before>) -> Option<Vec<Change>> {
        let mut changes = Vec::with_capacity(rows.len());
        for (id, tail, previous) in rows {
            let mut path = destination.to_owned();
            for part in tail {
                if matches!(part.as_str(), "" | "." | "..") || part.contains(['\\', '/', ':', '\0'])
                {
                    return None;
                }
                path.push('\\');
                path.push_str(&part);
            }
            let (disposal, reason) = match self {
                Self::Move => previous,
                Self::Trash => (Some("trash".into()), Some("manual".into())),
                Self::Restore(statuses) => {
                    statuses.get(&id.to_string()).cloned().unwrap_or_default()
                }
            };
            let name = path.rsplit('\\').next()?.to_owned();
            changes.push((path, name, disposal, reason, id));
        }
        Some(changes)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn physical_names_sort_with_numbers_before_the_raw_spelling_tiebreaker() {
        assert_eq!(natural("片段01a"), natural("片段1a"));
        assert!(natural("clip2.mp4") < natural("clip10.mp4"));
        assert!(natural("clip99.mp4") < natural("clip.mp4"));
        assert!(natural("clip0") < natural("clip000010"));
        assert!(natural(&"8".repeat(254)) < natural(&"1".repeat(255)));
    }
    #[test]
    fn arbitrary_offsets_and_focus_have_a_valid_page() {
        for total in 0..37 {
            for limit in 1..=16 {
                for offset in [0, 1, 17, 50, usize::MAX] {
                    let start = page_start(total, limit, offset, None);
                    assert!(start == 0 || start < total);
                    if offset < total {
                        assert_eq!(start, offset);
                    }
                }
                for selected in 0..total {
                    let start = page_start(total, limit, usize::MAX, Some(selected));
                    assert!(start <= selected && selected < start + limit);
                }
            }
        }
    }
    #[test]
    fn direct_only_rules_and_deeper_scopes_follow_path_components() {
        let rules = vec![
            ("local".to_owned(), vec!["a".to_owned()], true),
            (
                "local".to_owned(),
                vec!["a".to_owned(), "b".to_owned()],
                false,
            ),
        ];
        assert_eq!(
            effective(&rules, "local", &["a".into(), "b".into()]),
            Some(1)
        );
        assert_eq!(
            effective(&rules, "local", &["a".into(), "b".into(), "c".into()]),
            Some(0)
        );
        assert_eq!(effective(&rules, "local", &["ab".into()]), None);
        assert_eq!(effective(&rules, "115", &["a".into()]), None);
    }
    #[test]
    fn timestamp_bounds_are_half_open_and_sizes_inclusive() {
        let filter = Bounds {
            min: Some(5.),
            max: Some(10.),
        };
        assert!(!filter.matches(None, false));
        assert!(filter.matches(Some(5.), true));
        assert!(!filter.matches(Some(10.), true));
        assert!(filter.matches(Some(10.), false));
        assert!(!filter.matches(Some(f64::NAN), true));
    }
}
