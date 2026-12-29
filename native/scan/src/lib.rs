#![forbid(unsafe_code)]
//! Scan decisions and SQL for Peach's original ledger. The host owns the mount worker and the transaction.

use std::collections::{HashMap, HashSet};

#[derive(Eq, PartialEq, Copy, Clone, Debug)]
pub enum Existing {
    Active,
    Gone,
}

#[derive(Eq, PartialEq, Debug)]
pub enum Disposition {
    Observe,
    Known,
}

pub fn resolve(incremental: bool, prior: Option<Existing>) -> Disposition {
    if incremental && prior == Some(Existing::Active) {
        Disposition::Known
    } else {
        Disposition::Observe
    }
}

#[derive(Eq, PartialEq, Debug)]
pub enum Registration {
    Single(String, Existing),
    Conflict(Vec<(i64, String)>),
}
pub type Record = (i64, String, String, bool);

pub fn group(records: Vec<Record>) -> HashMap<String, Registration> {
    let mut seen = HashMap::<String, Vec<(i64, String, bool)>>::new();
    for (id, path, key, missing) in records {
        seen.entry(key).or_default().push((id, path, missing));
    }
    seen.into_iter()
        .map(|(key, mut rows)| {
            let entry = if rows.len() == 1 {
                let (_, path, missing) = rows.remove(0);
                Registration::Single(
                    path,
                    if missing {
                        Existing::Gone
                    } else {
                        Existing::Active
                    },
                )
            } else {
                Registration::Conflict(rows.into_iter().map(|(id, path, _)| (id, path)).collect())
            };
            (key, entry)
        })
        .collect()
}

pub fn order(
    names: &[String],
    mut children: Vec<String>,
    pending: Vec<String>,
) -> (Vec<usize>, Vec<String>) {
    let mut files = (0..names.len()).collect::<Vec<_>>();
    files.sort_by_key(|&i| &names[i]);
    let queued = pending.into_iter().collect::<HashSet<_>>();
    children.retain(|child| !queued.contains(child));
    children.sort_unstable_by(|a, b| b.cmp(a));
    children.dedup();
    (files, children)
}

pub fn resume(relative: &[Vec<String>]) -> bool {
    relative.iter().flatten().all(|part| {
        !matches!(part.as_str(), "" | "." | "..") && !part.contains(['\0', '/', '\\', ':'])
    })
}

pub fn closest(duration: Option<f64>, candidates: &[(i64, Option<f64>)]) -> Option<i64> {
    if let [(id, _)] = candidates {
        return Some(*id);
    }
    let length = duration.filter(|v| v.is_finite() && *v > 0.)?;
    let mut distance = f64::INFINITY;
    let mut best = None;
    for &(id, time) in candidates {
        let gap = (length - time.filter(|v| v.is_finite() && *v > 0.)?).abs();
        if gap < distance {
            distance = gap;
            best = Some(id);
        } else if gap == distance {
            best = None;
        }
    }
    best
}

// A directory scan races with single-file notifications. Only an INSERT acknowledged
// by SQLite can add to the queue. An existing path gets its observation refreshed.
pub const INSERT: &str =
    "INSERT INTO asset(location,path,name,medium,size,mtime,first_seen,last_seen)
    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(location,path) DO NOTHING RETURNING id";
pub const UPSERT: &str =
    "INSERT INTO asset(location,path,name,medium,size,mtime,first_seen,last_seen)
    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(location,path) DO UPDATE SET
    medium=excluded.medium, size=excluded.size, mtime=excluded.mtime, last_seen=excluded.last_seen,
    disposal_reason=CASE WHEN asset.disposal='vanished' THEN NULL ELSE asset.disposal_reason END,
    disposal=CASE WHEN asset.disposal='vanished' THEN NULL ELSE asset.disposal END";
pub const CONFLICT: &str = "UPDATE asset SET last_seen=? WHERE id=?";
pub const RELOCATE: &str = "UPDATE asset SET location=?,path=?,name=?,
    disposal_reason=CASE WHEN disposal='vanished' THEN NULL ELSE disposal_reason END, disposal=NULL
    WHERE id=? AND location=? AND path=? AND (disposal IS NULL OR disposal='vanished')
    AND NOT EXISTS (SELECT 1 FROM asset WHERE location=? AND path=?)";

pub fn scope(incremental: bool, scoped: Option<bool>, restricted: bool) -> Option<&'static str> {
    if incremental && (restricted || scoped.is_some()) {
        return Some("api.libraryProcessing.incrementalExclusive");
    }
    if let Some(new) = scoped
        && (!new || restricted)
    {
        return Some("api.libraryProcessing.newScopeExclusive");
    }
    None
}

pub fn unique(claims: &[i64]) -> Vec<usize> {
    let mut counts = HashMap::new();
    for id in claims {
        *counts.entry(*id).or_insert(0usize) += 1;
    }
    (0..claims.len())
        .filter(|i| counts[&claims[*i]] == 1)
        .collect()
}

/// Only the references in this list can be transferred. Keep a preference that already
/// belongs to the destination. SQLite returns just the keys needed to undo this move.
pub fn transfer(table: &str) -> Option<String> {
    let keys: &[&str] = match table {
        "asset_preference" | "watch_queue" | "asset_quality_goal" => &["profile_id"],
        "playlist_item" => &["playlist_id"],
        "activity_event" => &["id"],
        "asset_tag_preference" => &["profile_id", "normalized_tag"],
        _ => return None,
    };
    let same = keys
        .iter()
        .map(|key| format!("dest.{key}={table}.{key}"))
        .collect::<Vec<_>>()
        .join(" AND ");
    Some(format!(
        "UPDATE {table} SET asset_id=?1 WHERE asset_id=?2
        AND NOT EXISTS (SELECT 1 FROM {table} AS dest WHERE dest.asset_id=?1 AND {same})
        RETURNING {}",
        keys.join(",")
    ))
}

pub fn combined(
    old: Option<i64>,
    new: Option<i64>,
) -> Result<Option<i64>, std::num::TryFromIntError> {
    if old.is_none() && new.is_none() {
        return Ok(None);
    }
    let total = i128::from(old.unwrap_or(0)) + i128::from(new.unwrap_or(0));
    i64::try_from(total).map(Some)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_return_reactivates_only_missing_files() {
        assert_eq!(resolve(true, Some(Existing::Gone)), Disposition::Observe);
        assert_eq!(resolve(true, Some(Existing::Active)), Disposition::Known);
        assert_eq!(resolve(false, Some(Existing::Active)), Disposition::Observe);
        assert_eq!(resolve(true, None), Disposition::Observe);
    }

    #[test]
    fn only_unambiguous_observations_get_an_identity() {
        let index = group(vec![
            (1, "A".into(), "a".into(), false),
            (2, "a".into(), "a".into(), true),
            (3, "B".into(), "b".into(), true),
        ]);
        assert_eq!(index.len(), 2);
        assert!(matches!(index["a"], Registration::Conflict(_)));
        assert_eq!(index["b"], Registration::Single("B".into(), Existing::Gone));
    }

    #[test]
    fn a_restored_cursor_preserves_pairing_and_queue_order() {
        let names = vec![
            "Z.mp4".into(),
            "Demo.mp4".into(),
            "Demo.srt".into(),
            "A.mp4".into(),
        ];
        let (files, dirs) = order(
            &names,
            vec!["z".into(), "b".into(), "a".into()],
            vec!["b".into()],
        );
        assert_eq!(files, vec![3, 1, 2, 0]);
        assert_eq!(dirs, vec!["z", "a"]);
        assert!(resume(&[
            vec!["books".into()],
            vec!["movies".into(), "new".into()]
        ]));
        assert!(!resume(&[vec!["..".into(), "other".into()]]));
    }

    #[test]
    fn generated_ambiguous_files_never_steal_personal_data() {
        for distance in 0..=75 {
            let d = f64::from(distance);
            let a = (7, Some(120. + d));
            let b = (10, Some(120. - d));
            assert_eq!(closest(Some(120.), &[a, b]), None);
            assert_eq!(
                closest(Some(120.), &[a, (10, Some(120. - d - 1.))]),
                Some(7)
            );
            assert_eq!(closest(None, &[a, b]), None);
            assert_eq!(closest(Some(120.), &[a, (11, None)]), None);
            assert_eq!(closest(None, &[a]), Some(7));
        }
    }
}
