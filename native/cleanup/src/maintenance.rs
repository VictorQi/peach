//! Pure decisions used by the ledger and storage workers.
use std::collections::{HashMap, HashSet};
pub type Item = (i64, String, String, Option<String>);

pub fn missing(
    selected: Vec<Item>,
    live: HashMap<i64, (String, String, Option<String>)>,
) -> Vec<i64> {
    selected
        .into_iter()
        .filter_map(|(id, location, path, state)| {
            live.get(&id)
                .is_some_and(|current| current == &(location, path, state))
                .then_some(id)
        })
        .collect()
}

pub const VANISH: &str = "UPDATE asset SET disposal='vanished',feedback_at=?1
    WHERE disposal IS NULL AND id IN (SELECT value FROM json_each(?2)) RETURNING id";
pub const TRASH_MISSING: &str =
    "UPDATE asset SET disposal='trash',disposal_reason='missing',feedback_at=?1
    WHERE disposal IS NULL AND id IN (SELECT value FROM json_each(?2)) RETURNING id";

pub const LINK_DELETE: &str = "DELETE FROM entity_link WHERE id=?1 AND entity_id=?2 AND url=?3";
pub const LINK_MARK: &str =
    "UPDATE entity_link SET metadata_json=?4,updated_at=?5 WHERE id=?1 AND entity_id=?2 AND url=?3";
pub fn link_state(status: i64, parked: bool) -> &'static str {
    match (parked, status) {
        (true, _) | (_, 404 | 410) => "gone",
        (false, 200) => "ok",
        _ => "unclear",
    }
}

pub fn checked_links(
    planned: Vec<(i64, String)>,
    saved: Vec<(i64, String)>,
    completed: HashSet<i64>,
) -> Vec<usize> {
    let expected: HashMap<_, _> = planned.into_iter().collect();
    let mut seen = HashSet::new();
    saved
        .into_iter()
        .enumerate()
        .filter_map(|(i, (id, url))| {
            (completed.contains(&id) && expected.get(&id) == Some(&url) && seen.insert(id))
                .then_some(i)
        })
        .collect()
}

const GIB: u128 = 1 << 30;
pub fn reserve(enabled: bool, gib: u64, total: u128) -> u128 {
    match (enabled, gib) {
        (false, _) => 0,
        (true, 0) => (total / 20).clamp(GIB, 40 * GIB),
        (true, amount) => u128::from(amount) * GIB,
    }
}

pub fn retention(value: Option<i64>, options: &[i64], default: i64, strict: bool) -> Option<i64> {
    match value {
        Some(n) if options.contains(&n) => Some(n),
        _ if strict => None,
        _ => Some(default),
    }
}
pub fn cache_order(mut entries: Vec<(usize, u8, f64, String)>, recent: f64) -> Vec<usize> {
    entries.retain(|e| e.2.is_finite() && e.2 < recent);
    entries.sort_by(|a, b| {
        a.1.cmp(&b.1)
            .then_with(|| a.2.total_cmp(&b.2))
            .then_with(|| a.3.cmp(&b.3))
    });
    entries.into_iter().map(|entry| entry.0).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn checkpoints_are_bound_to_the_selected_row_and_its_url() {
        let rows = vec![(1, "new".into()), (2, "ok".into()), (4, "later".into())];
        let saved = vec![
            (1, "old".into()),
            (2, "ok".into()),
            (2, "ok".into()),
            (3, "extra".into()),
            (4, "later".into()),
        ];
        assert_eq!(checked_links(rows, saved, HashSet::from([1, 2, 3])), [1]);
        for status in 0..=600 {
            assert_eq!(
                link_state(status, false) == "gone",
                matches!(status, 404 | 410)
            );
            assert_eq!(link_state(status, true), "gone");
        }
    }
    #[test]
    fn retained_limits_and_cache_priority() {
        assert_eq!(reserve(true, 0, u128::MAX), 40 * GIB);
        assert_eq!(reserve(true, 0, 0), GIB);
        assert_eq!(reserve(false, 500, 0), 0);
        assert_eq!(
            cache_order(
                vec![
                    (0, 1, 9., "b".into()),
                    (1, 1, 9., "a".into()),
                    (2, 0, 10., "c".into()),
                    (3, 0, 11., "h".into())
                ],
                11.
            ),
            [2, 1, 0]
        );
        assert_eq!(retention(Some(0), &[2, 5], 5, false), Some(5));
        assert_eq!(retention(Some(0), &[2, 5], 5, true), None);
    }
}
