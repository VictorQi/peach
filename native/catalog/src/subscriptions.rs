//! Match only distinct subscription pages and preserve the provenance of existing links.
use std::collections::{BTreeSet, HashSet};

pub const OWNERS:&str="SELECT CASE r.provider WHEN 'javdb' THEN 'javdb' ELSE 'dmm' END,
 r.external_id,e.id,e.canonical_name FROM entity_external_ref r JOIN entity e ON e.id=r.entity_id
 WHERE r.external_kind='performer' AND ((r.provider='javdb' AND r.external_id IN (SELECT value FROM json_each(?1)))
 OR (r.provider IN ('dmm','r18dev') AND r.external_id IN (SELECT value FROM json_each(?2))))
 ORDER BY 1,2,3";
pub const MATCHES: &str = "WITH asked(key) AS (SELECT value FROM json_each(?1))
 SELECT normalized_name,id,canonical_name FROM entity WHERE kind='performer'
 AND normalized_name IN (SELECT key FROM asked)
 UNION SELECT a.normalized_alias,e.id,e.canonical_name FROM entity_alias a
 JOIN entity e ON e.id=a.entity_id WHERE e.kind='performer'
 AND a.normalized_alias IN (SELECT key FROM asked) ORDER BY 1,2";
pub const LIST: &str = "SELECT s.*,e.canonical_name AS entity_name,
 (SELECT count(*) FROM feed_item i WHERE i.source_id=s.id) AS seen
 FROM feed_source s LEFT JOIN entity e ON e.id=s.entity_id
 ORDER BY coalesce(e.canonical_name, s.name), s.kind<>?, s.id";
pub const REMOVE: [&str; 3] = [
    "DELETE FROM feed_item WHERE source_id=?",
    "UPDATE feed_discovery SET source_id=NULL WHERE source_id=?",
    "DELETE FROM feed_source WHERE id=?",
];
pub const SWITCH: &str = "UPDATE feed_source SET enabled=? WHERE id=?";
pub const LINK: &str =
    "INSERT INTO feed_source(kind,name,url,entity_id,enabled,interval_minutes,created_at)
 VALUES(?, '', ?, ?, 1, ?, ?) ON CONFLICT(url) DO UPDATE SET enabled=1,
 entity_id=coalesce(feed_source.entity_id,excluded.entity_id)
 WHERE feed_source.entity_id IS NULL OR feed_source.entity_id=excluded.entity_id RETURNING id";

pub fn first(keys: &[String], limit: usize) -> Vec<usize> {
    let mut seen = HashSet::new();
    keys.iter()
        .enumerate()
        .filter_map(|(i, key)| (!key.is_empty() && seen.insert(key)).then_some(i))
        .take(limit)
        .collect()
}

pub type Match = (String, bool, Vec<i64>);

/// A combination of record types is useful only if every existing link agrees.
pub fn suggest(rows: &[Match], known: Option<i64>) -> Vec<usize> {
    let mut kinds = HashSet::new();
    let mut holders = known.into_iter().collect::<BTreeSet<_>>();
    let mut result = Vec::new();
    for (index, (record, matched, owners)) in rows.iter().enumerate() {
        if !matched {
            continue;
        }
        holders.extend(owners);
        if holders.len() > 1 || !kinds.insert(record) {
            return Vec::new();
        }
        result.push(index);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn duplicate_page_keys_do_not_use_up_suggestion_slots() {
        let fields = vec!["a".into(), "a".into(), "".into(), "b".into(), "c".into()];
        assert_eq!(first(&fields, 2), vec![0, 3]);
        assert!(first(&fields, 0).is_empty());
    }
    #[test]
    fn one_candidate_per_edition_and_one_known_owner() {
        let rows = [
            ("".into(), true, vec![7]),
            ("alt".into(), true, vec![]),
            ("alt".into(), false, vec![1]),
        ];
        assert_eq!(suggest(&rows, None), vec![0, 1]);
        assert!(suggest(&rows, Some(9)).is_empty());
        let mut more = rows.to_vec();
        more[1].2.push(8);
        assert!(suggest(&more, None).is_empty());
        more[1].2.clear();
        more[2].1 = true;
        assert!(suggest(&more, None).is_empty());
    }
    #[test]
    fn any_conflicting_owner_or_same_record_must_be_reviewed() {
        for count in 0..128 {
            let rows: Vec<_> = (0..count)
                .map(|n| ((n % 3).to_string(), true, vec![1]))
                .collect();
            assert_eq!(
                suggest(&rows, Some(1)).len(),
                if count > 3 { 0 } else { count }
            );
            for i in 0..count {
                let mut trial = rows.clone();
                trial[i].2.push(9);
                assert!(suggest(&trial, None).is_empty());
            }
        }
    }
}
