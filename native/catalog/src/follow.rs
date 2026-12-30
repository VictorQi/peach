//! Selection and status changes for followed posts in the current library.
use crate::digest_hex;
use std::cmp::Ordering;
use std::collections::{BTreeMap, HashMap};

pub const ROWS: &str = "SELECT i.*, s.provider, s.ref, s.label AS source_label, s.entity_id, s.semantics \
 FROM follow_item i JOIN follow_source s ON s.id=i.source_id";

pub fn items(filtered: bool, scoped: bool) -> String {
    let clause = match (filtered, scoped) {
        (false, false) => "",
        (true, false) => " WHERE i.status IN (SELECT value FROM json_each(?1))",
        (false, true) => " WHERE i.source_id=?2",
        (true, true) => " WHERE i.status IN (SELECT value FROM json_each(?1)) AND i.source_id=?2",
    };
    format!(
        "{ROWS}{clause} ORDER BY COALESCE(i.published_at,i.first_seen_at) DESC,i.id DESC LIMIT ?3 OFFSET ?4"
    )
}

#[derive(Debug, PartialEq, Eq, PartialOrd, Ord, Clone, Copy)]
pub enum Status {
    New,
    Seen,
    Ignored,
    Saved,
}
impl Status {
    pub fn parse(raw: &str) -> Option<Self> {
        match raw {
            "new" => Some(Self::New),
            "seen" => Some(Self::Seen),
            "saved" => Some(Self::Saved),
            "ignored" => Some(Self::Ignored),
            _ => None,
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            Self::New => "new",
            Self::Seen => "seen",
            Self::Ignored => "ignored",
            Self::Saved => "saved",
        }
    }
}

#[derive(Debug, PartialEq)]
pub enum Rejected {
    Missing,
    Changed,
    Invalid,
}

pub struct Current {
    pub id: i64,
    pub status: Status,
    pub linked: bool,
}

/// Check the entire selection before writing. Only a confirmed asset can be restored as saved.
pub fn changes(
    rows: &[Current],
    requested: usize,
    target: &str,
    expected: Option<&str>,
    previous: Option<&HashMap<i64, String>>,
) -> Result<BTreeMap<Status, Vec<i64>>, Rejected> {
    if requested == 0 || requested > 1000 || rows.len() != requested {
        return Err(Rejected::Missing);
    }
    let mut matched = 0;
    let mut groups = BTreeMap::<Status, Vec<i64>>::new();
    for row in rows {
        if expected.is_some_and(|old| Some(row.status) != Status::parse(old)) {
            return Err(Rejected::Changed);
        }
        let destination = if let Some(restore) = previous {
            let Some(status) = restore.get(&row.id) else {
                continue;
            };
            matched += 1;
            Status::parse(status)
        } else {
            Status::parse(target)
        }
        .ok_or(Rejected::Invalid)?;
        if destination == Status::Saved && (previous.is_none() || !row.linked) {
            return Err(Rejected::Invalid);
        }
        if row.status != destination {
            groups.entry(destination).or_default().push(row.id);
        }
    }
    if previous.is_some_and(|entries| entries.is_empty() || entries.len() != matched) {
        return Err(Rejected::Invalid);
    }
    Ok(groups)
}

/// SQLite may reuse row IDs after a subscription is removed.
pub fn entry_key(provider: &str, reference: &str, external: &str) -> String {
    let mut payload = Vec::with_capacity(24 + provider.len() + reference.len() + external.len());
    for part in [provider, reference, external] {
        payload.extend_from_slice(&(part.len() as u64).to_be_bytes());
        payload.extend_from_slice(part.as_bytes());
    }
    digest_hex(&payload)
}

pub const CURRENT: &str = "SELECT i.id,i.status,i.asset_id,s.provider,s.ref,i.external_id \
 FROM follow_item i JOIN follow_source s ON s.id=i.source_id \
 WHERE i.id IN (SELECT value FROM json_each(?)) ORDER BY i.id";
pub const MARK: &str =
    "UPDATE follow_item SET status=? WHERE id IN (SELECT value FROM json_each(?))";

fn score(value: f64) -> f64 {
    if value.is_finite() { value } else { 0.0 }
}

/// Newest-first comes from SQLite. Ordering ties always includes the complete item ID.
pub fn by_score(rows: &[(i64, f64)], descending: bool, random_scale: Option<u32>) -> Vec<usize> {
    let mut result: Vec<_> = (0..rows.len()).collect();
    if let Some(scale) = random_scale {
        result.sort_unstable_by_key(|i| {
            let id = rows[*i].0;
            (id.rem_euclid(99991) * i64::from(scale) % 99991, id)
        });
    } else {
        result.sort_unstable_by(|left, right| {
            let (a, x) = rows[*left];
            let (b, y) = rows[*right];
            let order = score(x)
                .partial_cmp(&score(y))
                .unwrap_or(Ordering::Equal)
                .then(a.cmp(&b));
            if descending { order.reverse() } else { order }
        });
    }
    result
}

/// Per-provider cache identity. Canonical names and aliases never enter the key.
pub fn avatar_key(provider: &str, reference: &str, service: &str, id: &str) -> String {
    if !provider.is_empty() {
        format!("mirror:{provider}:{reference}")
    } else {
        format!("official:{service}:{id}")
    }
}

pub fn suggestions(rows: &[(String, usize)], query: &str, limit: usize) -> Vec<usize> {
    let mut found: Vec<_> = rows
        .iter()
        .enumerate()
        .filter_map(|(id, (key, _))| key.contains(query).then_some(id))
        .collect();
    found.sort_by_key(|&i| (!rows[i].0.starts_with(query), rows[i].1, rows[i].0.as_str()));
    found.truncate(limit);
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn typed_identity_keeps_cached_profiles_separate_from_mirrors() {
        assert_eq!(
            avatar_key("mirror", "provider/9", "", ""),
            "mirror:mirror:provider/9"
        );
        assert_eq!(
            avatar_key("", "", "profile", "site:artist"),
            "official:profile:site:artist"
        );
        let names = vec![
            ("lake".to_owned(), 4),
            ("blue lake".to_owned(), 9),
            ("la".to_owned(), 2),
            ("label".to_owned(), 5),
            ("lake".to_owned(), 4),
        ];
        assert_eq!(suggestions(&names, "la", 4), [2, 0, 4, 3]);
        assert_eq!(suggestions(&names, "la", 5), [2, 0, 4, 3, 1]);
        assert!(suggestions(&names, "la", 0).is_empty());
    }

    #[test]
    fn post_ownership_survives_only_the_same_reference() {
        assert_ne!(entry_key("a", "b", "c"), entry_key("ab", "", "c"));
        assert_ne!(
            entry_key("lake", "画室", "1"),
            entry_key("lake", "画室", "2")
        );
        assert_ne!(
            entry_key("lake", "画室", "1"),
            entry_key("lake", "西山", "1")
        );
    }
    #[test]
    fn selected_status_changes_are_checked_before_a_single_write() {
        let mut rows: Vec<_> = (1..=1000)
            .map(|id| Current {
                id,
                status: Status::New,
                linked: false,
            })
            .collect();
        assert_eq!(
            changes(&rows, 1000, "seen", Some("new"), None).unwrap()[&Status::Seen].len(),
            1000
        );
        rows[999].status = Status::Ignored;
        assert_eq!(
            changes(&rows, 1000, "seen", Some("new"), None),
            Err(Rejected::Changed)
        );
        assert_eq!(
            changes(&rows[..999], 1000, "seen", None, None),
            Err(Rejected::Missing)
        );
        let before = HashMap::from([(1, "saved".into()), (999, "seen".into())]);
        assert_eq!(
            changes(&rows, 1000, "", None, Some(&before)),
            Err(Rejected::Invalid)
        );
        rows[0].linked = true;
        let changed = changes(&rows, 1000, "", None, Some(&before)).unwrap();
        assert_eq!(changed[&Status::Saved], [1]);
        assert_eq!(changed[&Status::Seen], [999]);
        assert_eq!(
            changes(&rows, 1000, "saved", None, None),
            Err(Rejected::Invalid)
        );
    }
    #[test]
    fn same_scores_and_nonfinite_values_are_stable_across_page_boundaries() {
        let rows = [
            (98, 1.0),
            (2, f64::INFINITY),
            (3, f64::NAN),
            (42, 0.0),
            (1, -0.0),
        ];
        assert_eq!(by_score(&rows, true, None), [0, 3, 2, 1, 4]);
        assert_eq!(by_score(&rows, false, None), [4, 1, 2, 3, 0]);
        assert_eq!(
            by_score(&[(i64::MAX, 0.0), (1, 0.0), (99992, 0.0)], true, Some(1))[..2],
            [1, 2]
        );
    }
}
