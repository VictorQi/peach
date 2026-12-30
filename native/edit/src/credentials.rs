//! Select fields by declared name and location. Secret values never cross this boundary.
use std::collections::BTreeSet;

#[derive(Debug, Eq, PartialEq)]
pub struct State {
    pub effective: Vec<String>,
    pub local_fields: Vec<String>,
    pub shared_fields: Vec<String>,
    pub missing: Vec<String>,
}

pub fn describe(declared: &[String], local: &[String], shared: &[String]) -> State {
    let known: BTreeSet<_> = declared.iter().cloned().collect();
    let saved: BTreeSet<_> = local
        .iter()
        .filter(|key| known.contains(*key))
        .cloned()
        .collect();
    let fallback: BTreeSet<_> = shared
        .iter()
        .filter(|key| known.contains(*key) && !saved.contains(*key))
        .cloned()
        .collect();
    State {
        effective: saved.union(&fallback).cloned().collect(),
        missing: declared
            .iter()
            .filter(|k| !saved.contains(*k) && !fallback.contains(*k))
            .cloned()
            .collect(),
        local_fields: saved.into_iter().collect(),
        shared_fields: fallback.into_iter().collect(),
    }
}

#[derive(Debug, Eq, PartialEq)]
pub enum Edit {
    Clear,
    Save {
        keep_local: Vec<String>,
        share: Vec<String>,
    },
}

/// Only an explicit empty map requests removal. A partial write keeps the other
/// fields at their existing location and only updates the allowed shared subset.
pub fn plan(
    declared: &[String],
    syncable: &[String],
    filled: &[String],
    submitted: usize,
) -> Option<Edit> {
    if declared.is_empty() || submitted > declared.len() || filled.len() > submitted {
        return None;
    }
    if submitted == 0 {
        return Some(Edit::Clear);
    }
    let keys: BTreeSet<_> = filled.iter().collect();
    if keys.is_empty()
        || keys.len() != filled.len()
        || !keys.iter().all(|key| declared.contains(key))
    {
        return None;
    }
    let keep_local = declared
        .iter()
        .filter(|name| !keys.contains(name))
        .cloned()
        .collect();
    let share = filled
        .iter()
        .filter(|name| syncable.contains(name))
        .cloned()
        .collect();
    Some(Edit::Save { keep_local, share })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn empty_edit_clear_and_partial_updates_are_distinct() {
        let keys = vec!["account".into(), "key".into()];
        assert_eq!(plan(&keys, &[], &[], 0), Some(Edit::Clear));
        assert!(plan(&keys, &[], &[], 1).is_none());
        assert!(plan(&keys, &[], &["unknown".into()], 1).is_none());
        assert!(plan(&keys, &[], &["key".into(), "key".into()], 2).is_none());
        assert!(plan(&[], &[], &[], 0).is_none());
        assert_eq!(
            plan(&keys, &keys, &keys[1..], 1),
            Some(Edit::Save {
                keep_local: vec!["account".into()],
                share: vec!["key".into()]
            })
        );
        assert_eq!(
            plan(&keys, &[], &keys[1..], 2),
            Some(Edit::Save {
                keep_local: vec!["account".into()],
                share: vec![]
            })
        );
    }

    #[test]
    fn each_declared_field_has_one_origin_and_unknown_names_stay_private() {
        let names = ["id", "key", "cookie", "profile", "unused"];
        for mask in 0..1024 {
            let subset = |shift: usize| -> Vec<String> {
                names
                    .iter()
                    .enumerate()
                    .filter(|(i, _)| (mask >> (i + shift)) & 1 == 1)
                    .map(|(_, s)| (*s).to_owned())
                    .collect()
            };
            let declared = names[..4].iter().map(|s| s.to_string()).collect::<Vec<_>>();
            let local = subset(0);
            let shared = subset(5);
            let state = describe(&declared, &local, &shared);
            assert_eq!(state.effective.len() + state.missing.len(), 4);
            assert_eq!(
                state.local_fields.len() + state.shared_fields.len(),
                state.effective.len()
            );
            for name in &declared {
                assert_eq!(state.local_fields.contains(name), local.contains(name));
                assert_eq!(
                    state.shared_fields.contains(name),
                    shared.contains(name) && !local.contains(name)
                );
            }
            assert!(!state.effective.iter().any(|name| name == "unused"));
        }
    }
}
