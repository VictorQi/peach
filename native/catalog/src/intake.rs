//! One discovery pass per input identity. Registration is a separate, confirmed operation.
use super::follow::entry_key;
use std::collections::HashSet;

pub const SOURCES: &str = "SELECT provider,ref FROM follow_source";
pub const ONE: &str = "SELECT provider,ref,created_at,enabled FROM follow_source WHERE id=?";
pub const ENROLL: &str = "INSERT INTO follow_source \
    (entity_id,provider,ref,label,url,semantics,metadata_json,created_at,updated_at) \
    VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(provider,ref) DO UPDATE SET \
    label=excluded.label, url=excluded.url, semantics=excluded.semantics, \
    entity_id=COALESCE(excluded.entity_id,follow_source.entity_id), \
    metadata_json=CASE WHEN excluded.metadata_json='{}' THEN follow_source.metadata_json \
    ELSE json_patch(follow_source.metadata_json,excluded.metadata_json) END, \
    updated_at=excluded.updated_at RETURNING id";
pub const ENABLE: &str = "UPDATE follow_source SET enabled=?,updated_at=? WHERE id=?";

/// Foreign-key actions are off in some supported connections. Preserve the wanted snapshot.
pub const REMOVE: [&str; 4] = [
    "UPDATE want_item SET follow_item_id=NULL WHERE follow_item_id IN (SELECT id FROM follow_item WHERE source_id=?)",
    "DELETE FROM follow_playback WHERE follow_item_id IN (SELECT id FROM follow_item WHERE source_id=?)",
    "DELETE FROM follow_item WHERE source_id=?",
    "DELETE FROM follow_source WHERE id=?",
];

pub struct Step {
    pub index: usize,
    pub completed: usize,
}

pub fn plan(items: &[(String, String, usize)]) -> Option<Vec<Step>> {
    if items.is_empty() || items.len() > 40 {
        return None;
    }
    let mut seen = HashSet::new();
    let mut completed: usize = 0;
    let mut steps = Vec::new();
    for (index, (kind, reference, cost)) in items.iter().enumerate() {
        if !seen.insert((kind, reference)) {
            continue;
        }
        completed = completed.checked_add(*cost)?;
        steps.push(Step { index, completed });
    }
    Some(steps)
}

pub fn current(
    provider: &str,
    reference: &str,
    created: &str,
    enabled: bool,
    guard: Option<(&str, bool)>,
) -> bool {
    guard.is_none_or(|(key, was)| was == enabled && entry_key(provider, reference, created) == key)
}

/// The compatibility URL is a local page alias, independent of the supplied query fields.
pub fn subscriptions(method: &str, path: &str, query: &str) -> Option<String> {
    if !matches!(method, "GET" | "HEAD") || path != "/follow-manage" {
        return None;
    }
    let mut location = "/subscriptions".to_string();
    if !query.is_empty() {
        location.push('?');
        location.push_str(query);
    }
    Some(location)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn resolution_charges_each_reference_once_and_preserves_first_order() {
        let mut state = 23_u32;
        for length in 1..=40 {
            let mut rows = Vec::new();
            for _ in 0..length {
                state = state.wrapping_mul(1664525).wrapping_add(1013904223);
                rows.push((
                    (state % 3).to_string(),
                    ((state >> 8) % 5).to_string(),
                    (state % 11) as usize,
                ));
            }
            let mut expected = Vec::new();
            let mut completed = 0;
            for (i, (provider, id, cost)) in rows.iter().enumerate() {
                if !rows[..i].iter().any(|(p, r, _)| p == provider && r == id) {
                    completed += cost;
                    expected.push((i, completed));
                }
            }
            let actual: Vec<_> = plan(&rows)
                .unwrap()
                .into_iter()
                .map(|step| (step.index, step.completed))
                .collect();
            assert_eq!(actual, expected);
        }
        assert!(plan(&[]).is_none());
        assert!(plan(&vec![("test".into(), "same".into(), 1); 41]).is_none());
        assert!(
            plan(&[
                ("a".into(), "1".into(), usize::MAX),
                ("a".into(), "2".into(), 1)
            ])
            .is_none()
        );
    }
    #[test]
    fn replacing_or_disabling_a_source_invalidates_old_controls() {
        let key = entry_key("a", "b", "2026");
        let previous = Some((key.as_str(), true));
        assert!(current("a", "b", "2026", true, previous));
        assert!(!current("a", "b", "2027", true, previous));
        assert!(!current("a", "c", "2026", true, previous));
        assert!(!current("a", "b", "2026", false, previous));
    }
    #[test]
    fn old_subscription_links_preserve_repeated_fields_but_never_choose_the_target() {
        assert_eq!(
            subscriptions("HEAD", "/follow-manage", "tab=add&x=1&x=2").as_deref(),
            Some("/subscriptions?tab=add&x=1&x=2")
        );
        assert_eq!(
            subscriptions("GET", "/follow-manage", "").as_deref(),
            Some("/subscriptions")
        );
        assert!(subscriptions("POST", "/follow-manage", "").is_none());
        assert!(subscriptions("GET", "//elsewhere", "").is_none());
    }
}
