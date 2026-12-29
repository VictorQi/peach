//! The plan is ordered by asset, then by canonical entity id, as it is in the confirmation receipt.
use std::collections::{BTreeMap, HashSet};

pub type Changes = BTreeMap<i64, Vec<i64>>;
pub type Links = HashSet<(i64, i64)>;

pub fn membership(
    rows: Vec<(i64, Option<String>)>,
    ids: &[i64],
    linked: &Links,
    aliases: Option<HashSet<String>>,
) -> (Changes, usize) {
    let mut changes = Changes::new();
    let mut conflicts = 0;
    match aliases {
        Some(names) => {
            let [target] = ids else {
                return (changes, rows.len());
            };
            let competing: HashSet<_> = linked
                .iter()
                .filter_map(|(asset, id)| (id != target).then_some(*asset))
                .collect();
            for (asset, current) in rows {
                if competing.contains(&asset)
                    || current.as_ref().is_some_and(|value| !names.contains(value))
                {
                    conflicts += 1;
                } else if current.is_none() || !linked.contains(&(asset, *target)) {
                    changes.insert(asset, vec![*target]);
                }
            }
        }
        None => {
            for (asset, _) in rows {
                let missing: Vec<_> = ids
                    .iter()
                    .copied()
                    .filter(|id| !linked.contains(&(asset, *id)))
                    .collect();
                if !missing.is_empty() {
                    changes.insert(asset, missing);
                }
            }
        }
    }
    (changes, conflicts)
}

pub const ROSTER: &str =
    "UPDATE entity SET metadata_json=json_set(coalesce(metadata_json,'{}'),?1,?2),
    updated_at=?3 WHERE id IN (SELECT value FROM json_each(?4))
    AND coalesce(json_extract(metadata_json,?1),0)<>?2 RETURNING id";
pub const TRASH: &str = "UPDATE asset SET disposal='trash',disposal_reason='manual',feedback_at=?1
    WHERE id IN (SELECT value FROM json_each(?2)) AND disposal IS NULL RETURNING id";
pub const RESTORE: &str = "UPDATE asset SET disposal=NULL,disposal_reason=NULL,feedback_at=?1
    WHERE id IN (SELECT value FROM json_each(?2)) AND disposal='trash' RETURNING id";
pub const QUALITY:&str="INSERT INTO asset_quality_goal(profile_id,asset_id,wanted,reason,updated_at)
    VALUES(?,?,1,?,strftime('%Y-%m-%dT%H:%M:%fZ','now')) ON CONFLICT(profile_id,asset_id) DO UPDATE SET
    wanted=1,reason=excluded.reason,updated_at=excluded.updated_at";
pub const CLEAR_QUALITY: &str = "DELETE FROM asset_quality_goal WHERE profile_id=? AND asset_id=?";

#[derive(Clone, Copy)]
pub enum Mark {
    Like,
    Later,
    Seen,
}
impl Mark {
    pub fn parse(value: &str) -> Option<Self> {
        match value {
            "like" => Some(Self::Like),
            "later" => Some(Self::Later),
            "seen" => Some(Self::Seen),
            _ => None,
        }
    }

    pub fn read(self) -> &'static str {
        match self {
            Self::Like => {
                "SELECT asset_id,liked FROM asset_preference WHERE profile_id=?1 AND asset_id IN (SELECT value FROM json_each(?2))"
            }
            Self::Later => {
                "SELECT asset_id,1 FROM watch_queue WHERE profile_id=?1 AND asset_id IN (SELECT value FROM json_each(?2))"
            }
            Self::Seen => {
                "SELECT id,feedback FROM asset WHERE id IN (SELECT value FROM json_each(?2))"
            }
        }
    }

    pub fn apply(self) -> &'static str {
        match self {
            Self::Like=>"INSERT INTO asset_preference(profile_id,asset_id,liked,reason,source,updated_at)
                SELECT ?1,value,1,'','web-batch',strftime('%Y-%m-%dT%H:%M:%fZ','now') FROM json_each(?2)
                WHERE true ON CONFLICT(profile_id,asset_id) DO UPDATE SET liked=1,source='web-batch',updated_at=excluded.updated_at",
            Self::Later=>"INSERT OR IGNORE INTO watch_queue(profile_id,asset_id,added_at,source)
                SELECT ?1,value,strftime('%Y-%m-%dT%H:%M:%fZ','now'),'web-batch' FROM json_each(?2)",
            Self::Seen=>"UPDATE asset SET feedback='seen',feedback_at=?3 WHERE id IN (SELECT value FROM json_each(?2))"
        }
    }
}

pub const UNLIKE: &str = "DELETE FROM asset_preference WHERE profile_id=? AND asset_id=?";
pub const RESET_LIKE: &str =
    "UPDATE asset_preference SET liked=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
    WHERE profile_id=? AND asset_id=?";
pub const UNQUEUE: &str = "DELETE FROM watch_queue WHERE profile_id=? AND asset_id=?";
pub const RESET_FEEDBACK: &str = "UPDATE asset SET feedback=? WHERE id=?";
pub const RECYCLE: &str = "UPDATE asset SET disposal='trash',disposal_reason=?1,feedback_at=?2
    WHERE id IN (SELECT value FROM json_each(?3))";
pub const RECOVER: &str = "UPDATE asset SET disposal=NULL,disposal_reason=NULL,feedback_at=?1
    WHERE id IN (SELECT value FROM json_each(?2))";

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn single_credit_never_overwrites_a_competitor_and_always_repairs_half_links() {
        for mask in 0..16_u8 {
            let mut links = Links::new();
            if mask & 1 != 0 {
                links.insert((7, 2));
            }
            if mask & 2 != 0 {
                links.insert((7, 4));
            }
            let current =
                (mask & 4 != 0).then(|| if mask & 8 != 0 { "other" } else { "alias" }.to_owned());
            let (changes, n) = membership(
                vec![(7, current)],
                &[2],
                &links,
                Some(HashSet::from(["alias".into()])),
            );
            let conflict = mask & 2 != 0 || mask & 12 == 12;
            assert_eq!(n, usize::from(conflict));
            assert_eq!(changes.contains_key(&7), !conflict && mask & 5 != 5);
        }
    }
    #[test]
    fn set_membership_is_idempotent() {
        for bits in 0..512 {
            let mut links = Links::new();
            for asset in 1..=3 {
                for id in 1..=3 {
                    if bits & (1 << ((asset - 1) * 3 + id - 1)) != 0 {
                        links.insert((asset, id));
                    }
                }
            }
            let rows = vec![(1, None), (2, None), (3, None)];
            let (changes, conflicts) = membership(rows.clone(), &[1, 2, 3], &links, None);
            assert_eq!(conflicts, 0);
            for (asset, ids) in changes {
                for id in ids {
                    assert!(links.insert((asset, id)));
                }
            }
            assert_eq!(links.len(), 9);
            assert!(membership(rows, &[1, 2, 3], &links, None).0.is_empty());
        }
    }
}
