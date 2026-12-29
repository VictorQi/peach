//! DMM catalog request bounds and exact pairing of batched product responses.
use crate::release;
use std::collections::HashSet;

/// DMM and r18.dev can name the same performer. Do not choose between conflicting local identities.
pub const PORTRAITS: &str = "SELECT r.external_id,e.id,e.canonical_name
    FROM entity_external_ref r JOIN entity e ON e.id=r.entity_id
    WHERE e.kind='performer' AND r.external_kind='performer' AND r.provider IN ('dmm','r18dev')
    AND r.external_id IN (SELECT value FROM json_each(?))
    GROUP BY r.external_id HAVING count(DISTINCT e.id)=1";

fn valid_id(id: &str) -> bool {
    (1..=96).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

pub fn batch(keys: &[String]) -> Vec<usize> {
    let mut seen = HashSet::new();
    keys.iter()
        .enumerate()
        .filter_map(|(index, key)| (valid_id(key) && seen.insert(key)).then_some(index))
        .collect()
}

/// GraphQL aliases identify a slot only. The returned product and any supplied
/// release number must both identify that slot's requested product.
pub fn matches(requested: &str, returned: &str, publisher: Option<&str>) -> Option<bool> {
    if requested != returned || !valid_id(requested) {
        return Some(false);
    }
    let Some(publisher) = publisher else {
        return Some(true);
    };
    let value = publisher.trim().to_ascii_uppercase();
    if value.is_empty() {
        return Some(true);
    }
    if value.len() > 96 || value.chars().any(char::is_control) {
        return Some(false);
    }
    let key = if requested.ends_with(['v', 'V']) {
        value.strip_suffix("-V").unwrap_or(&value)
    } else {
        &value
    };
    release::content(key, requested)
}

pub fn listed(rows: &[(String, Vec<String>, String)], actor: &str, maker: &str) -> Vec<usize> {
    let mut seen = HashSet::new();
    rows.iter()
        .enumerate()
        .filter_map(|(i, (cid, cast, studio))| {
            let actor_ok = actor.is_empty() || cast.is_empty() || cast.iter().any(|id| id == actor);
            let maker_ok = maker.is_empty() || studio.is_empty() || studio == maker;
            (actor_ok && maker_ok && valid_id(cid) && seen.insert(cid)).then_some(i)
        })
        .collect()
}

pub fn page(
    total: usize,
    requested: usize,
    size: usize,
    max_offset: usize,
) -> Option<(usize, usize)> {
    if size == 0 {
        return None;
    }
    let pages = total
        .div_ceil(size)
        .clamp(1, (max_offset / size).saturating_add(1));
    Some((requested.clamp(1, pages), pages))
}

pub fn numeric(value: &str) -> bool {
    (1..=10).contains(&value.len()) && value.bytes().all(|c| c.is_ascii_digit())
}

pub fn genres(raw: &str) -> Option<Vec<&str>> {
    if raw.is_empty() {
        return Some(vec![]);
    }
    let mut ids = vec![];
    for id in raw.split(',') {
        if !numeric(id) {
            return None;
        }
        if !ids.contains(&id) {
            if ids.len() >= 24 {
                return None;
            }
            ids.push(id);
        }
    }
    Some(ids)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_and_conflicting_slots_can_never_replace_a_neighbor() {
        for i in 1..=2048 {
            let requested = format!("pchx{i:05}");
            let other = format!("pchx{:05}", i + 1);
            let number = format!("PCHX-{i:03}");
            let next = format!("PCHX-{:03}", i + 1);
            assert_eq!(matches(&requested, &requested, Some(&number)), Some(true));
            assert_eq!(matches(&requested, &other, Some(&number)), Some(false));
            assert_eq!(matches(&requested, &requested, Some(&next)), Some(false));
            assert_eq!(matches(&requested, "", Some(&number)), Some(false));
        }
    }

    #[test]
    fn aliases_keep_the_short_serial_and_special_editions() {
        for (id, code, ok) in [
            ("1sdjs00304v", "SDJS-304-V", true),
            ("1dandy00851c", "DANDY-851C", true),
            ("1dandy00851c", "DANDY-851", false),
            ("mcdv00024", "MCDV-24", false),
            ("mcdv24", "MCDV-24", true),
            ("h_068mxdlp00343", "MXDLP-0343", true),
        ] {
            assert_eq!(matches(id, id, Some(code)), Some(ok));
        }
    }

    #[test]
    fn paging_and_distinct_source_keys_have_stable_limits() {
        assert_eq!(page(483364, 20141, 24, 10000), Some((417, 417)));
        assert_eq!(page(152, 20141, 24, 10000), Some((7, 7)));
        assert_eq!(page(0, 0, 24, 10000), Some((1, 1)));
        assert_eq!(page(100, 1, 0, 10000), None);
        assert_eq!(genres("2,1,2"), Some(vec!["2", "1"]));
        assert_eq!(genres("1,,2"), None);
        assert_eq!(genres("１２"), None);
        let keys = ["aaa", "aaa", "../a", "h_123abc", "bad?x", "", "a#c"].map(String::from);
        assert_eq!(batch(&keys), [0, 3]);
        let items = vec![
            ("p1".into(), vec!["42".into()], "17".into()),
            ("p1".into(), vec!["8".into()], "17".into()),
            ("p2".into(), vec!["8".into()], "15".into()),
        ];
        assert_eq!(listed(&items, "8", "17"), [1]);
        assert_eq!(listed(&items, "", ""), [0, 2]);
    }
}
