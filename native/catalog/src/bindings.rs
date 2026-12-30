//! Look up all spelling owners in one snapshot. A shared name never chooses an arbitrary profile.
use std::collections::{BTreeMap, BTreeSet};

pub const OWNERS: &str = "SELECT normalized_name,id FROM entity WHERE kind='creator'
 AND normalized_name IN (SELECT value FROM json_each(?1))
 UNION ALL SELECT a.normalized_alias,e.id FROM entity_alias a JOIN entity e ON e.id=a.entity_id
 WHERE e.kind='creator' AND a.normalized_alias IN (SELECT value FROM json_each(?1))";

pub const BIND: &str = "UPDATE follow_source SET entity_id=?,updated_at=?
 WHERE entity_id IS NULL AND id IN (SELECT value FROM json_each(?))";

pub fn owners(rows: Vec<(String, i64)>) -> BTreeMap<String, Vec<i64>> {
    let mut by_name = BTreeMap::<_, BTreeSet<_>>::new();
    for (name, id) in rows {
        by_name.entry(name).or_default().insert(id);
    }
    by_name
        .into_iter()
        .map(|(k, v)| (k, v.into_iter().collect()))
        .collect()
}

#[derive(PartialEq, Debug)]
pub enum Decision {
    Join(i64),
    Hold(i64),
    Conflict,
    Create,
    Skip,
}

pub fn decide(bound: &[i64], known: &[i64], named: bool) -> Decision {
    match (bound, known) {
        ([id], []) => Decision::Join(*id),
        ([id], [owner]) if id == owner => Decision::Join(*id),
        ([], _) if !named => Decision::Skip,
        ([], [id]) => Decision::Hold(*id),
        ([], []) => Decision::Create,
        _ => Decision::Conflict,
    }
}

pub const GROUP: &str = "SELECT a.canonical_key,COALESCE(root.canonical_name,a.canonical_name)
 FROM follow_author_alias a LEFT JOIN follow_author_alias root ON root.alias_key=a.canonical_key
 WHERE a.alias_key=?";
pub const REGROUP: &str = "UPDATE follow_author_alias SET canonical_key=?,canonical_name=?,updated_at=? WHERE canonical_key=?";
pub const ADD:&str="INSERT INTO follow_author_alias(alias_key,alias_name,canonical_key,canonical_name,source,created_at,updated_at)
 VALUES(?,?,?,?,?,?,?) ON CONFLICT(alias_key) DO NOTHING";
pub const MANUAL:&str="INSERT INTO follow_author_alias(alias_key,alias_name,canonical_key,canonical_name,source,created_at,updated_at)
 VALUES(?,?,?,?,?,?,?) ON CONFLICT(alias_key) DO UPDATE SET canonical_key=excluded.canonical_key,
 canonical_name=excluded.canonical_name,alias_name=excluded.alias_name,source=excluded.source,updated_at=excluded.updated_at";

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn one_name_has_no_implicit_first_owner() {
        let rows = owners(vec![
            ("shared".into(), 9),
            ("shared".into(), 2),
            ("shared".into(), 9),
        ]);
        assert_eq!(rows["shared"], [2, 9]);
        assert_eq!(decide(&[], &rows["shared"], true), Decision::Conflict);
        assert_eq!(decide(&[2], &rows["shared"], true), Decision::Conflict);
        assert_eq!(decide(&[], &[9], true), Decision::Hold(9));
        assert_eq!(decide(&[9], &[9], true), Decision::Join(9));
        assert_eq!(decide(&[], &[], false), Decision::Skip);
        assert_eq!(decide(&[], &[], true), Decision::Create);
    }
}
