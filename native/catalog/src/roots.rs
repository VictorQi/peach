//! Stable storage identities on the original Peach settings format.
//! Paths arrive lexically normalized. Matching never probes an offline mount.
use std::collections::{HashMap, HashSet};

pub const STAGES: [&str; 5] = ["probe", "metadata", "cover", "people", "preview"];
pub type Fields = HashMap<String, String>;

pub fn group_seed(keys: &[&str]) -> String {
    let mut ordered = keys.to_owned();
    ordered.sort_unstable();
    format!("peach:library:{}", ordered.join("\0"))
}

pub fn steps(policy: &str, selection: &str) -> Result<Vec<&'static str>, &'static str> {
    match policy {
        "local" => Ok(vec!["probe", "preview"]),
        "custom" => {
            let chosen = selection
                .split(',')
                .filter(|s| !s.is_empty())
                .collect::<HashSet<_>>();
            if chosen.iter().any(|item| !STAGES.contains(item)) {
                return Err("stagesInvalid");
            }
            Ok(STAGES
                .into_iter()
                .filter(|item| chosen.contains(item))
                .collect())
        }
        _ => Ok(STAGES.to_vec()),
    }
}

pub fn overlap(first: &[String], second: &[String]) -> bool {
    first.starts_with(second) || second.starts_with(first)
}

#[derive(Debug)]
pub struct Existing {
    pub id: String,
    pub library: String,
    pub location: String,
    pub key: String,
    pub actual: String,
}

#[derive(Default)]
pub struct Source {
    pub root_id: String,
    pub key: String,
    pub location: String,
    pub actual: String,
    pub relocate: bool,
}

impl Source {
    pub fn matching<'a>(
        &self,
        previous: &'a [Existing],
    ) -> Result<Option<&'a Existing>, &'static str> {
        let old = if self.root_id.is_empty() {
            let Some(value) = previous
                .iter()
                .rev()
                .find(|item| self.key == item.key && self.location == item.location)
            else {
                return Ok(None);
            };
            value
        } else {
            previous
                .iter()
                .find(|item| item.id == self.root_id)
                .ok_or("rootChanged")?
        };
        if old.location != self.location || old.key != self.key {
            return Err("rootIdentityFixed");
        }
        if !old.actual.is_empty() && self.actual != old.actual && !self.relocate {
            return Err("relocateOrAdd");
        }
        Ok(Some(old))
    }
}

#[derive(Clone, PartialEq, Eq, Default)]
pub struct Library {
    pub name: String,
    pub icon: String,
    pub color: String,
    pub policy: String,
    pub stages: Option<String>,
}
impl Library {
    pub fn edit(input: &Fields, known: &Fields, default_name: &str) -> Result<Self, &'static str> {
        let value = |key: &str| {
            input
                .get(key)
                .or_else(|| known.get(key))
                .cloned()
                .unwrap_or_default()
        };
        let name = input
            .get("name")
            .filter(|s| !s.is_empty())
            .or_else(|| known.get("name").filter(|s| !s.is_empty()))
            .map_or(default_name, String::as_str)
            .trim()
            .to_owned();
        let mut policy = value("policy");
        if policy == "auto" {
            policy.clear();
        }
        let stages = if policy == "custom" {
            Some(steps(&policy, &value("stages"))?.join(","))
        } else {
            None
        };
        Ok(Self {
            name,
            icon: value("icon"),
            color: value("color"),
            policy,
            stages,
        })
    }
}

#[derive(Default)]
pub struct Declarations {
    roots: HashSet<String>,
    libraries: HashMap<String, Library>,
}
impl Declarations {
    pub fn claim(&mut self, id: &str) -> Result<(), &'static str> {
        if !self.roots.insert(id.to_owned()) {
            return Err("rootDuplicate");
        }
        Ok(())
    }
    pub fn assign(&mut self, id: &str, library: Library) -> Result<(), &'static str> {
        if self
            .libraries
            .get(id)
            .is_some_and(|value| *value != library)
        {
            return Err("libraryMismatch");
        }
        self.libraries.insert(id.to_owned(), library);
        Ok(())
    }
}

pub type Components = Vec<String>;
pub fn validate_positions(rows: &[(Components, Components, bool)]) -> Result<(), &'static str> {
    for (i, (root, mount, _)) in rows.iter().enumerate() {
        if rows[..i].iter().any(|(other, _, _)| overlap(root, other)) {
            return Err("rootOverlap");
        }
        if rows[..i].iter().any(|(_, other, _)| overlap(mount, other)) {
            return Err("mountOverlap");
        }
    }
    for (i, (_, mount, windows)) in rows.iter().enumerate() {
        if *windows
            && rows
                .iter()
                .enumerate()
                .any(|(j, (root, _, _))| (i != j || root != mount) && overlap(root, mount))
        {
            return Err("mountOverlapsRoot");
        }
    }
    Ok(())
}

#[derive(Default)]
pub struct Projection {
    pub paths: Vec<(String, Vec<String>, Vec<String>)>,
    pub names: Vec<(String, String)>,
    pub icons: Vec<(String, String)>,
    pub costs: Vec<(String, String)>,
}
impl Projection {
    pub fn add(
        &mut self,
        location: String,
        root: String,
        mount: String,
        name: String,
        icon: String,
        cost: String,
    ) {
        let i = self
            .paths
            .iter()
            .position(|(key, _, _)| key == &location)
            .unwrap_or_else(|| {
                self.paths.push((location, vec![], vec![]));
                self.paths.len() - 1
            });
        self.paths[i].1.push(root.clone());
        self.paths[i].2.push(mount);
        self.names.push((root.clone(), name));
        if !icon.is_empty() {
            self.icons.push((root.clone(), icon));
        }
        if !cost.is_empty() {
            self.costs.push((root, cost));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row() -> Source {
        Source {
            key: "d:\\movie".into(),
            location: "local".into(),
            actual: "d:\\movie".into(),
            ..Source::default()
        }
    }
    fn original() -> Existing {
        Existing {
            id: "a".into(),
            library: "shared".into(),
            key: "d:\\movie".into(),
            location: "local".into(),
            actual: "d:\\movie".into(),
        }
    }

    #[test]
    fn new_sources_get_new_ids_and_moves_require_an_explicit_choice() {
        let saved = [original()];
        let mut r = row();
        assert_eq!(r.matching(&saved).unwrap().unwrap().id, "a");
        r.actual = "e:\\relocated".into();
        assert_eq!(r.matching(&saved).unwrap_err(), "relocateOrAdd");
        r.relocate = true;
        assert_eq!(r.matching(&saved).unwrap().unwrap().library, "shared");
        r.location = "115".into();
        assert!(r.matching(&saved).unwrap().is_none());
        r.root_id = "a".into();
        assert_eq!(r.matching(&saved).unwrap_err(), "rootIdentityFixed");
        r.root_id = "abandoned".into();
        assert_eq!(r.matching(&saved).unwrap_err(), "rootChanged");
    }

    #[test]
    fn legacy_group_seeds_are_order_independent_and_collision_free() {
        assert_eq!(
            group_seed(&["d:\\a", "e:\\b"]),
            group_seed(&["e:\\b", "d:\\a"])
        );
        assert_ne!(group_seed(&["a", "bc"]), group_seed(&["ab", "c"]));
        assert_eq!(
            group_seed(&["e:\\b", "d:\\a"]),
            "peach:library:d:\\a\0e:\\b"
        );
    }

    #[test]
    fn all_processing_choices_are_ordered_and_deduplicated() {
        for mask in 0..(1usize << STAGES.len()) {
            let stages = STAGES
                .iter()
                .enumerate()
                .filter(|(i, _)| mask & (1 << i) != 0)
                .map(|(_, s)| *s)
                .collect::<Vec<_>>();
            let reversed = stages.iter().rev().copied().collect::<Vec<_>>().join(",");
            let doubled = format!("{reversed},{reversed}");
            assert_eq!(steps("custom", &doubled).unwrap(), stages);
            assert_eq!(steps("local", &doubled).unwrap(), ["probe", "preview"]);
            assert_eq!(steps("auto", &doubled).unwrap(), STAGES);
        }
        assert_eq!(steps("custom", "probe,all").unwrap_err(), "stagesInvalid");
    }

    #[test]
    fn order_of_root_appearance_never_changes_mount_overlap_detection() {
        for n in 1..=128 {
            let parts = vec!["d:\\".to_owned(), format!("row-{n}")];
            let mut child = parts.clone();
            child.push("child".to_owned());
            let other = vec!["d:\\".to_owned(), format!("row-{n}-extra")];
            assert!(overlap(&parts, &child));
            assert!(overlap(&child, &parts));
            assert!(!overlap(&other, &parts));
            assert!(overlap(&parts, &parts));
        }
    }
}
