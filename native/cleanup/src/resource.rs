//! Compare directory snapshots and prepare confirmed reconciliation batches.

use std::collections::{HashMap, HashSet};
use std::hash::Hash;

pub enum Entry {
    File,
    Directory,
    Unreadable,
}

pub enum Directory<K> {
    Missing,
    Unavailable,
    Entries(Vec<(K, Entry)>),
}

// Keys are already case-folded by the platform adapter. Preserve directory
// enumeration order, including all ledger rows sharing the same name.
pub fn compare<K: Hash + Eq>(
    expected: Vec<(K, Vec<i64>)>,
    state: Directory<K>,
) -> (Vec<i64>, usize) {
    let entries = match state {
        Directory::Missing => return (expected.into_iter().flat_map(|(_, ids)| ids).collect(), 0),
        Directory::Unavailable => return (vec![], expected.iter().map(|(_, ids)| ids.len()).sum()),
        Directory::Entries(entries) => entries,
    };
    let by_key: HashMap<_, _> = expected
        .iter()
        .enumerate()
        .map(|(i, (k, _))| (k, i))
        .collect();
    let mut present = vec![false; expected.len()];
    let mut unreadable = 0;
    for (key, entry) in entries {
        let Some(&index) = by_key.get(&key) else {
            continue;
        };
        match entry {
            Entry::File => present[index] = true,
            Entry::Directory => (),
            Entry::Unreadable => {
                present[index] = true;
                unreadable += expected[index].1.len()
            }
        }
    }
    let missing = expected
        .into_iter()
        .zip(present)
        .filter(|(_, exists)| !exists)
        .flat_map(|((_, ids), _)| ids)
        .collect();
    (missing, unreadable)
}

pub fn valid(id: &str, current: &str, status: &str, applied: bool) -> bool {
    !id.is_empty() && id == current && status == "complete" && !applied
}

pub fn public_field(name: &str) -> bool {
    !name.ends_with("_checkpoint") && !matches!(name, "apply_receipt" | "apply_scan_id")
}

pub fn pending(ids: Vec<i64>, processed: Vec<i64>) -> Vec<i64> {
    let mut seen: HashSet<_> = processed.into_iter().collect();
    ids.into_iter().filter(|n| seen.insert(*n)).collect()
}

pub fn summary(
    ids: Vec<i64>,
    kept: Vec<i64>,
    sources: Vec<(usize, usize)>,
) -> (Vec<i64>, usize, usize, usize) {
    let kept: HashSet<_> = kept.into_iter().collect();
    let mut preserve = 0;
    let mut purge = vec![];
    for id in pending(ids, vec![]) {
        if kept.contains(&id) {
            preserve += 1;
        } else {
            purge.push(id);
        }
    }
    let (empty, unavailable) = sources
        .into_iter()
        .fold((0usize, 0usize), |(a, b), (n, m)| {
            (a.saturating_add(n), b.saturating_add(m))
        });
    (purge, preserve, empty, unavailable)
}

// ADR 0087. Include every profile. UNION deduplicates multiple forms of
// personal history in the same snapshot of the caller's transaction.
pub const HOLDERS: &str = "WITH wanted(id) AS (SELECT value FROM json_each(?1))
    SELECT id FROM asset WHERE id IN wanted AND (rating IS NOT NULL OR COALESCE(o_count,0)>0
       OR COALESCE(play_count,0)>0 OR last_played IS NOT NULL)
    UNION SELECT asset_id FROM asset_preference WHERE asset_id IN wanted
    UNION SELECT asset_id FROM watch_queue WHERE asset_id IN wanted
    UNION SELECT asset_id FROM playlist_item WHERE asset_id IN wanted
    UNION SELECT asset_id FROM asset_quality_goal WHERE asset_id IN wanted
    UNION SELECT asset_id FROM activity_event WHERE asset_id IN wanted
    UNION SELECT asset_id FROM asset_tag_preference WHERE asset_id IN wanted";

#[cfg(test)]
mod tests;
