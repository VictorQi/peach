#![forbid(unsafe_code)]
//! Personal edits over the original profile, playlist and search-history tables.
use std::collections::{HashMap, HashSet};
use std::hash::Hash;

pub const LIMIT: usize = 200;
pub type Member = (i64, i64);

pub enum Edit {
    Add(Vec<i64>),
    Remove(i64),
    Order(Vec<i64>),
    Resume(i64),
}

#[derive(Debug, Eq, PartialEq)]
pub enum Problem {
    Limit,
    Order,
    Outside,
}

#[derive(Debug, Eq, PartialEq)]
pub struct Change {
    pub current: Option<i64>,
    pub append: Vec<i64>,
    pub remove: Option<i64>,
    pub reorder: Option<Vec<i64>>,
}

pub fn permutation<T: Eq + Hash>(before: &[T], requested: &[T]) -> Option<Vec<usize>> {
    if before.len() != requested.len() {
        return None;
    }
    let mut positions = before
        .iter()
        .enumerate()
        .map(|(i, x)| (x, i))
        .collect::<HashMap<_, _>>();
    requested.iter().map(|x| positions.remove(x)).collect()
}

/// SQLite enforces unique non-negative ranks even for temporary changes. A fixed shift
/// can hit a sparse rank, and adding to the largest integer can lose precision.
pub fn vacant(rows: &[Member]) -> Vec<i64> {
    let occupied = rows.iter().map(|row| row.1).collect::<HashSet<_>>();
    (rows.len() as i64..)
        .filter(|n| !occupied.contains(n))
        .take(rows.len())
        .collect()
}

pub fn plan(rows: &[Member], current: Option<i64>, edit: Edit) -> Result<Change, Problem> {
    let members = rows.iter().map(|row| row.0).collect::<Vec<_>>();
    let mut change = Change {
        current,
        append: vec![],
        remove: None,
        reorder: None,
    };
    match edit {
        Edit::Add(ids) => {
            let mut seen = members.iter().copied().collect::<HashSet<_>>();
            change.append = ids.into_iter().filter(|id| seen.insert(*id)).collect();
            if !change.append.is_empty() && seen.len() > LIMIT {
                return Err(Problem::Limit);
            }
            if rows.iter().enumerate().any(|(i, row)| row.1 != i as i64) {
                change.reorder = Some(members);
            }
            change.current = current.or_else(|| change.append.first().copied());
        }
        Edit::Remove(id) => {
            let left = members
                .into_iter()
                .filter(|key| *key != id)
                .collect::<Vec<_>>();
            change.remove = Some(id);
            if current == Some(id) {
                change.current = left.first().copied();
            }
            change.reorder = Some(left);
        }
        Edit::Order(ids) => {
            permutation(&members, &ids).ok_or(Problem::Order)?;
            change.reorder = Some(ids);
        }
        Edit::Resume(id) => {
            if !members.contains(&id) {
                return Err(Problem::Outside);
            }
            change.current = Some(id);
        }
    }
    Ok(change)
}

pub const HEADER: &str = "SELECT current_asset_id FROM playlist WHERE id=? AND profile_id=?";
pub const MEMBERS: &str =
    "SELECT asset_id,position FROM playlist_item WHERE playlist_id=? ORDER BY position";
pub const CREATE:&str="INSERT INTO playlist(profile_id,name,source_kind,source_seed_asset_id,
    current_asset_id,created_at,updated_at) VALUES(?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),strftime('%Y-%m-%dT%H:%M:%fZ','now'))";
pub const RENAME: &str = "UPDATE playlist SET name=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND profile_id=?";
pub const UPDATE: &str = "UPDATE playlist SET current_asset_id=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND profile_id=?";
pub const DELETE_ITEMS: &str = "DELETE FROM playlist_item WHERE playlist_id=?";
pub const DELETE: &str = "DELETE FROM playlist WHERE id=? AND profile_id=?";
pub const ADD: &str = "INSERT INTO playlist_item(playlist_id,asset_id,position,added_at)
    VALUES(?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))";
pub const REMOVE: &str = "DELETE FROM playlist_item WHERE playlist_id=? AND asset_id=?";
pub const POSITION: &str = "UPDATE playlist_item SET position=? WHERE playlist_id=? AND asset_id=?";

pub const LATER_REMOVE: &str =
    "DELETE FROM watch_queue WHERE profile_id=? AND asset_id=? RETURNING asset_id";
pub const LATER_ADD: &str = "INSERT INTO watch_queue(profile_id,asset_id,added_at,source) VALUES(?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),'web')";
pub const UNLIKE: &str = "DELETE FROM asset_preference WHERE profile_id=? AND asset_id=?";
pub const LIKE:&str="INSERT INTO asset_preference(profile_id,asset_id,liked,reason,source,updated_at)
    VALUES(?,?,?,?,'web',strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    ON CONFLICT(profile_id,asset_id) DO UPDATE SET liked=excluded.liked,reason=excluded.reason,source=excluded.source,updated_at=excluded.updated_at";
pub const PREFERENCE: &str =
    "SELECT liked,reason FROM asset_preference WHERE profile_id=? AND asset_id=?";
pub const REMEMBER: &str =
    "INSERT INTO search_history(query,used_count,last_used_at) VALUES(?,1,datetime('now'))
    ON CONFLICT(query) DO UPDATE SET used_count=used_count+1,last_used_at=excluded.last_used_at";
pub const FORGET: &str = "DELETE FROM search_history WHERE query=?";
pub const SHORTCUTS: &str = "UPDATE profile SET settings_json=?,updated_at=? WHERE id=?";

#[derive(Debug, Eq, PartialEq)]
pub enum Feedback {
    Mark(Option<&'static str>),
    Recycle,
    Restore,
    Vanished,
    Increment,
    Undo,
    Rate(Option<i64>),
    Unchanged,
}

pub fn feedback(kind: &str, current: Option<&str>, disposal: Option<&str>, value: i64) -> Feedback {
    match kind {
        "seen" => Feedback::Mark((current != Some(kind)).then_some("seen")),
        "dislike" => Feedback::Mark((current != Some(kind)).then_some("dislike")),
        "dispose" => match disposal {
            Some("vanished") => Feedback::Vanished,
            Some("trash") => Feedback::Restore,
            _ => Feedback::Recycle,
        },
        "o" => Feedback::Increment,
        "o-undo" => Feedback::Undo,
        "rate" => Feedback::Rate((value > 0).then_some(value.min(100))),
        _ => Feedback::Unchanged,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn personal_feedback_preserves_toggles_and_normalizes_ratings() {
        use Feedback::*;
        assert_eq!(feedback("seen", None, None, 0), Mark(Some("seen")));
        assert_eq!(feedback("seen", Some("seen"), None, 0), Mark(None));
        assert_eq!(
            feedback("dislike", Some("seen"), None, 0),
            Mark(Some("dislike"))
        );
        assert_eq!(feedback("dispose", None, Some("vanished"), 0), Vanished);
        assert_eq!(feedback("dispose", None, Some("trash"), 0), Restore);
        assert_eq!(feedback("dispose", None, None, 0), Recycle);
        assert_eq!(feedback("o", None, None, 0), Increment);
        assert_eq!(feedback("o-undo", None, None, 0), Undo);
        assert_eq!(feedback("unexpected", None, None, 0), Unchanged);
        for value in -300..=300 {
            let expected = (value > 0).then(|| value.min(100));
            assert_eq!(feedback("rate", None, None, value), Rate(expected));
        }
    }
    #[test]
    fn a_gap_never_lets_an_addition_reuse_an_occupied_rank() {
        let old = [(2, 0), (5, 2), (9, i64::MAX)];
        let edit = plan(&old, None, Edit::Add(vec![5, 6])).unwrap();
        assert_eq!(edit.append, vec![6]);
        assert_eq!(edit.reorder, Some(vec![2, 5, 9]));
        assert_eq!(edit.current, Some(6));
        assert!(plan(&old, None, Edit::Order(vec![5, 2, 2])).is_err());
        assert!(plan(&old, None, Edit::Resume(7)).is_err());
    }

    #[test]
    fn generated_positions_are_unique_disjoint_and_never_overflow() {
        for count in 1..=200 {
            let mut rows = (0..count).map(|i| (i + 1, i * 3)).collect::<Vec<_>>();
            rows[0].1 = i64::MAX;
            let temporary = vacant(&rows);
            assert_eq!(temporary.len(), rows.len());
            assert!(temporary.windows(2).all(|pair| pair[0] < pair[1]));
            for pos in temporary {
                assert!(pos >= count);
                assert!(!rows.iter().any(|row| row.1 == pos));
            }
        }
    }

    #[test]
    fn only_new_members_count_against_the_limit() {
        let old = (0..200).map(|i| (i + 1, i)).collect::<Vec<_>>();
        assert!(
            plan(&old, None, Edit::Add(vec![2]))
                .unwrap()
                .append
                .is_empty()
        );
        assert_eq!(plan(&old, None, Edit::Add(vec![201])), Err(Problem::Limit));
        let removed = plan(&old, Some(1), Edit::Remove(1)).unwrap();
        assert_eq!(removed.current, Some(2));
        assert_eq!(removed.reorder.unwrap().len(), 199);
        assert_eq!(
            plan(&[(8, 0)], Some(8), Edit::Remove(8)).unwrap().current,
            None
        );
    }

    #[test]
    fn favorite_and_filter_order_are_an_exact_permutation() {
        let ids = vec!["a".to_string(), "b".to_string()];
        assert_eq!(
            permutation(&ids, &[ids[1].clone(), ids[0].clone()]),
            Some(vec![1, 0])
        );
        assert_eq!(permutation(&ids, &[ids[0].clone(), ids[0].clone()]), None);
        assert_eq!(permutation(&ids, &[]), None);
    }
}
