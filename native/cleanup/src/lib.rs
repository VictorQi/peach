#![forbid(unsafe_code)]
//! Review selections are stable. The caller owns the transaction and the reversible file moves.
pub mod maintenance;
pub mod resource;
use std::collections::{BTreeSet, HashMap, HashSet};

pub fn candidates(duration: f64, pool: Vec<(i64, f64)>, limit: usize) -> Vec<usize> {
    let mut best = Vec::new();
    if limit == 0 {
        return best;
    }
    for i in 0..pool.len() {
        let (id, time) = pool[i];
        let delta = (time - duration).abs();
        let slot = best.partition_point(|&j: &usize| {
            let (other, t) = pool[j];
            (t - duration)
                .abs()
                .total_cmp(&delta)
                .then(other.cmp(&id))
                .is_lt()
        });
        if slot < limit {
            best.insert(slot, i);
            if best.len() > limit {
                best.pop();
            }
        }
    }
    best
}

pub struct File {
    pub size: i64,
    pub duration: f64,
    pub hash: Option<String>,
    pub drive: String,
    pub part: bool,
}

pub struct Group {
    pub files: Vec<usize>,
    pub largest: usize,
    pub longest: usize,
    pub identical: bool,
    pub drives: Vec<String>,
    pub reclaimable: i128,
    pub short_copy: bool,
}

pub fn duplicates(
    rows: &[File],
    mut groups: Vec<Vec<usize>>,
    threshold: i64,
) -> Option<Vec<Group>> {
    let mut claimed = HashSet::new();
    if groups
        .iter()
        .flatten()
        .any(|&i| i >= rows.len() || !claimed.insert(i))
    {
        return None;
    }
    let Some(full) = (0..rows.len())
        .rev()
        .max_by(|&i, &j| rows[i].duration.total_cmp(&rows[j].duration))
    else {
        return Some(vec![]);
    };
    let short: Vec<_> = rows
        .iter()
        .enumerate()
        .filter_map(|(i, f)| {
            (i != full
                && !claimed.contains(&i)
                && f.size >= threshold
                && f.duration > 0.
                && f.duration < rows[full].duration * 0.2
                && !f.part)
                .then_some(i)
        })
        .collect();
    let mut added = None;
    if !short.is_empty() {
        let index = groups
            .iter()
            .position(|g| g.contains(&full))
            .unwrap_or_else(|| {
                groups.push(vec![full]);
                groups.len() - 1
            });
        groups[index].extend(short);
        added = Some(index);
    }
    let mut result = Vec::new();
    for (index, mut files) in groups.into_iter().enumerate() {
        let longest = *files
            .iter()
            .rev()
            .max_by(|&&i, &&j| rows[i].duration.total_cmp(&rows[j].duration))?;
        files.sort_by_key(|&i| std::cmp::Reverse(rows[i].size));
        let largest = files[0];
        let hash = rows[largest].hash.as_deref().filter(|s| !s.is_empty());
        let identical = hash.is_some() && files.iter().all(|&i| rows[i].hash.as_deref() == hash);
        let drives = files
            .iter()
            .map(|&i| rows[i].drive.clone())
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect();
        let reclaimable = files
            .iter()
            .skip(1)
            .map(|&i| i128::from(rows[i].size))
            .sum();
        result.push(Group {
            files,
            largest,
            longest,
            identical,
            drives,
            reclaimable,
            short_copy: added == Some(index),
        });
    }
    Some(result)
}

pub type Staged = (i64, Option<String>);
pub fn recheck(items: Vec<Staged>, current: HashMap<i64, (Option<String>, bool)>) -> Vec<bool> {
    items
        .into_iter()
        .map(|(id, path)| {
            current
                .get(&id)
                .is_some_and(|(live, eligible)| *eligible && live == &path)
        })
        .collect()
}

pub const PEOPLE: &str =
    "SELECT id,canonical_name FROM entity WHERE id IN (SELECT value FROM json_each(?1))
    AND kind='performer' ORDER BY id";
pub const WORKS:&str="SELECT a.* FROM asset a WHERE a.medium='video' AND EXISTS
    (SELECT 1 FROM asset_entity ae WHERE ae.asset_id=a.id AND ae.entity_id IN (SELECT value FROM json_each(?1))) ORDER BY a.id";
pub const SHARED:&str="SELECT COUNT(DISTINCT ae.asset_id) FROM asset_entity ae
    JOIN entity e ON e.id=ae.entity_id WHERE e.kind='performer' AND ae.entity_id NOT IN (SELECT value FROM json_each(?1))
    AND ae.asset_id IN (SELECT asset_id FROM asset_entity WHERE entity_id IN (SELECT value FROM json_each(?1)))
    AND ae.asset_id IN (SELECT id FROM asset WHERE medium='video')";

pub const DETACH: &[&str] = &[
    "UPDATE playlist SET current_asset_id=NULL WHERE current_asset_id IN (SELECT value FROM json_each(?))",
    "UPDATE playlist SET source_seed_asset_id=NULL WHERE source_seed_asset_id IN (SELECT value FROM json_each(?))",
    "UPDATE follow_item SET asset_id=NULL WHERE asset_id IN (SELECT value FROM json_each(?))",
];
pub const REFERENCES: &[&str] = &[
    "asset_tag",
    "media_binding",
    "activity_event",
    "asset_entity",
    "watch_queue",
    "asset_preference",
    "asset_tag_preference",
    "asset_quality_goal",
    "playlist_item",
    "asset_subtitle",
    "asset_content_translation",
];
pub const REVIEW: &str =
    "DELETE FROM review_decision WHERE category='metadata_fields' AND item_key GLOB ?";
pub const REMOVE: &str = "DELETE FROM asset WHERE id IN (SELECT value FROM json_each(?))";

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn candidate_order_matches_full_sort_including_equal_distances() {
        for size in 0..200 {
            let data: Vec<_> = (0..size)
                .rev()
                .map(|i| (i, ((i * 19 + 97) % 41) as f64))
                .collect();
            let mut indices: Vec<usize> = (0..data.len()).collect();
            indices.sort_by_key(|&i| ((data[i].1 as i64 - 20).abs(), data[i].0));
            indices.truncate(5);
            assert_eq!(candidates(20., data, 5), indices);
        }
    }
    #[test]
    fn only_an_eligible_record_with_its_original_identity_may_be_committed() {
        for mask in 0..16 {
            let mut live = HashMap::new();
            if mask & 1 != 0 {
                live.insert(
                    if mask & 2 == 0 { 3 } else { 2 },
                    (
                        Some(if mask & 4 != 0 { "new" } else { "old" }.into()),
                        mask & 8 != 0,
                    ),
                );
            }
            assert_eq!(recheck(vec![(3, Some("old".into()))], live), [mask == 9]);
        }
    }
    #[test]
    fn multipart_unknown_hash_and_malformed_cluster_are_not_evidence_of_identity() {
        let mut items: Vec<_> = [(1200., false), (1201., false), (120., true)]
            .into_iter()
            .map(|(duration, part)| File {
                duration,
                part,
                drive: "A:".into(),
                hash: Some("same".into()),
                size: 200,
            })
            .collect();
        let group = duplicates(&items, vec![vec![0, 1]], 80)
            .unwrap()
            .pop()
            .unwrap();
        assert!(group.identical && !group.short_copy);
        assert_eq!(group.files, [0, 1]);
        items[1].hash = None;
        assert!(!duplicates(&items, vec![vec![0, 1]], 80).unwrap()[0].identical);
        assert!(duplicates(&items, vec![vec![0, 0]], 80).is_none());
        assert!(duplicates(&items, vec![vec![0, 3]], 80).is_none());
    }
}
