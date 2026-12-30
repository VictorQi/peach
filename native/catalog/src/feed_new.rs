//! Read and mark discovered releases without changing their source metadata.
use std::collections::{BTreeMap, BTreeSet};

const PAGE:&str="SELECT d.*, s.name AS source_name, s.kind AS source_kind
 FROM feed_discovery d LEFT JOIN feed_source s ON s.id=d.source_id
 WHERE (normalise_code_key(d.code) IS NULL OR normalise_code_key(d.code) NOT IN
 (SELECT key FROM (SELECT normalise_code_key(coalesce(nullif(a.code,''),peach_release_filename(a.name))) AS key
 FROM asset a WHERE a.medium='video' AND coalesce(a.disposal,'')<>'vanished') WHERE key IS NOT NULL))
 AND NOT is_feed_hidden(d.title,d.performers,d.studio)
 AND NOT is_cover_pending(d.code,d.release_date)";

pub fn page(state: &str, filtered: bool) -> String {
    let status = match state {
        "all" => "",
        "ignored" => " AND d.ignored_at IS NOT NULL",
        _ => " AND d.ignored_at IS NULL",
    };
    let tags = if filtered {
        " AND NOT is_release_tag_blocked(d.code,d.title)"
    } else {
        ""
    };
    format!("{PAGE}{status}{tags}
        AND (?1 IS NULL OR EXISTS (SELECT 1 FROM feed_discovery_entity de WHERE de.discovery_id=d.id AND de.entity_id=?1))
        ORDER BY coalesce(d.release_date,d.discovered_at) DESC,d.id DESC LIMIT ?2")
}

pub const PEOPLE: &str = "WITH requested(name,normalized) AS (
 SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?1))
 SELECT r.name,e.id,e.canonical_name,0 FROM requested r
 JOIN entity e ON e.kind='performer' AND e.normalized_name=r.normalized AND e.canonical_name=r.name
 UNION SELECT r.name,e.id,e.canonical_name,1 FROM requested r
 JOIN entity_alias a ON a.normalized_alias=r.normalized AND a.alias=r.name
 JOIN entity e ON e.id=a.entity_id AND e.kind='performer'";

pub type Person = (String, i64, String, i64);
pub fn resolve(rows: Vec<Person>) -> Vec<(String, i64, String)> {
    let mut groups: BTreeMap<String, (i64, BTreeSet<(i64, String)>)> = BTreeMap::new();
    for (name, key, canonical, rank) in rows {
        let (best, owners) = groups
            .entry(name)
            .or_insert_with(|| (rank, BTreeSet::new()));
        if rank < *best {
            *best = rank;
            owners.clear();
        }
        if rank == *best {
            owners.insert((key, canonical));
        }
    }
    groups
        .into_iter()
        .filter_map(|(name, (_, owners))| {
            if owners.len() != 1 {
                return None;
            }
            let (id, display) = owners.into_iter().next()?;
            Some((name, id, display))
        })
        .collect()
}

pub const SELECTED: &str = "SELECT d.id,d.code,d.discovered_at,d.ignored_at,w.id AS wanted
 FROM json_each(?1) j JOIN feed_discovery d ON d.id=j.value
 LEFT JOIN want_item w ON w.code_key=normalise_code_key(d.code)
 ORDER BY j.key";

pub const ADD:&str="WITH wanted(position,id,code,code_key) AS (
 SELECT key,json_extract(value,'$[0]'),json_extract(value,'$[1]'),json_extract(value,'$[2]') FROM json_each(?1))
 INSERT INTO want_item(code,code_key,origin,created_at,updated_at,
 title,link,cover_url,release_date,studio,performers,scraped_at,scrape_error)
 SELECT w.code,w.code_key,'feed',?2,?2,d.title,d.link,d.cover_url,d.release_date,d.studio,d.performers,d.scraped_at,d.scrape_error
 FROM wanted w JOIN feed_discovery d ON d.id=w.id
 WHERE d.ignored_at IS NULL AND NOT EXISTS (SELECT 1 FROM want_item prior WHERE prior.code_key=w.code_key)
 ORDER BY w.position RETURNING code_key";

pub fn mark(action: &str) -> Option<String> {
    let (column, condition) = match action {
        "read" => ("read_at", "IS NULL"),
        "unread" => ("read_at", "IS NOT NULL"),
        "ignore" => ("ignored_at", "IS NULL"),
        "unignore" => ("ignored_at", "IS NOT NULL"),
        _ => return None,
    };
    Some(format!(
        "UPDATE feed_discovery SET {column}=?1
          WHERE id IN (SELECT value FROM json_each(?2)) AND {column} {condition} RETURNING id"
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ambiguous_aliases_are_skipped_and_a_canonical_match_wins_in_either_order() {
        let mut rows = vec![
            ("Lake".into(), 2, "Hill".into(), 1),
            ("Lake".into(), 3, "River".into(), 1),
        ];
        assert!(resolve(rows.clone()).is_empty());
        rows.push(("Lake".into(), 7, "Lake".into(), 0));
        let expected = vec![("Lake".to_owned(), 7, "Lake".to_owned())];
        assert_eq!(resolve(rows.clone()), expected);
        rows.reverse();
        assert_eq!(resolve(rows), expected);
    }
    #[test]
    fn mark_actions_are_explicit() {
        for action in ["read", "unread", "ignore", "unignore"] {
            assert!(mark(action).is_some());
        }
        assert!(mark("unknown").is_none());
        assert!(mark("delete").is_none());
    }
}
