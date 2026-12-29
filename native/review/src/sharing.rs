//! Local contribution previews and one-shot consent decisions.

use std::collections::{BTreeSet, HashMap};

pub struct Preview {
    pub schema: u32,
    pub issued: Option<(bool, f64)>,
}

impl Preview {
    pub fn accepts(&self, consent: bool, version: Option<u32>, now: f64) -> bool {
        consent
            && version == Some(self.schema)
            && now.is_finite()
            && matches!(self.issued, Some((true, deadline)) if deadline.is_finite() && now <= deadline)
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Scope {
    Usage,
    Library,
    Metadata,
}

// Preserve independently granted scopes. Disabling also clears obsolete library consent.
pub fn changes(
    enabled: bool,
    (usage, available): (bool, bool),
    (library, stale): (bool, bool),
    metadata: bool,
) -> Option<Vec<Scope>> {
    if enabled && !available {
        return None;
    }
    let mut result = Vec::with_capacity(3);
    if usage != enabled {
        result.push(Scope::Usage);
    }
    if library != enabled || !enabled && stale {
        result.push(Scope::Library);
    }
    if metadata != enabled {
        result.push(Scope::Metadata);
    }
    Some(result)
}

pub fn budget((raw, wire): (usize, usize), (raw_limit, wire_limit): (usize, usize)) -> bool {
    raw <= raw_limit && wire <= wire_limit
}

pub fn totals(names: impl IntoIterator<Item = (bool, bool)>) -> (usize, usize, usize) {
    let mut result = (0, 0, 0);
    for (adopted, withdrawn) in names {
        if adopted {
            result.1 += 1;
        } else if withdrawn {
            result.2 += 1;
        } else {
            result.0 += 1;
        }
    }
    result
}

pub const PUBLIC_FIELDS: [&str; 6] = [
    "status",
    "period",
    "raw_bytes",
    "compressed_bytes",
    "reason",
    "snapshot_id",
];

pub struct Attempt<'a> {
    pub status: &'a str,
    pub attempted: bool,
    pub same_week: bool,
}

impl Attempt<'_> {
    pub fn reserve(&self, revision: bool, stopped: bool) -> bool {
        revision && !stopped && !(self.same_week && (self.attempted || self.status == "queued"))
    }

    pub fn send(&self, revision: bool, snapshot: bool, stopped: bool) -> bool {
        revision
            && snapshot
            && !stopped
            && self.same_week
            && !self.attempted
            && self.status == "queued"
    }
}

pub fn delivery<'a>(
    (revision, snapshot): (bool, bool),
    prior: &str,
    status: &'a str,
    reason: &'a str,
) -> Option<(&'a str, &'a str)> {
    if !revision
        || !snapshot
        || !matches!(prior, "queued" | "unknown")
        || !matches!(status, "accepted" | "failed" | "unknown" | "blocked")
    {
        return None;
    }
    let reason = match reason {
        "network" | "http_status" | "rate_limit" | "queue_full" | "consent" | "disabled" => reason,
        _ => "unknown",
    };
    Some((status, reason))
}

pub const PERFORMER: &str = "SELECT canonical_name FROM entity WHERE id=? AND kind='performer'";
pub const REFERENCES: &str = "SELECT provider,external_kind,external_id FROM entity_external_ref
    WHERE entity_id=? AND provider<>'stash' ORDER BY provider,external_kind,external_id";

pub const CAST: &str = "SELECT ae.asset_id,
    CASE WHEN (json_valid(e.metadata_json)
               AND json_extract(e.metadata_json, '$.name_preference.source') GLOB 'user:*')
              OR EXISTS (SELECT 1 FROM entity_alias a WHERE a.entity_id=e.id
                         AND a.source='user:preferred-name')
         THEN NULL ELSE e.canonical_name END
    FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id
    WHERE e.kind='performer'";

// Preserve the first occurrence of each title. A personal name on any edition
// excludes the entire cast, even when other editions have public names.
#[derive(Default)]
pub struct Cast {
    positions: HashMap<String, usize>,
    rows: Vec<(String, Option<BTreeSet<String>>)>,
}

impl Cast {
    pub fn add(&mut self, code: &str, name: Option<String>) {
        let position = match self.positions.get(code) {
            Some(&i) => i,
            None => {
                let i = self.rows.len();
                self.positions.insert(code.to_owned(), i);
                self.rows.push((code.to_owned(), Some(BTreeSet::new())));
                i
            }
        };
        let names = &mut self.rows[position].1;
        if let Some(value) = name {
            if let Some(set) = names {
                set.insert(value);
            }
        } else {
            *names = None;
        }
    }

    pub fn finish(self) -> Vec<(String, Option<Vec<String>>)> {
        self.rows
            .into_iter()
            .map(|(code, names)| (code, names.map(|set| set.into_iter().collect())))
            .collect()
    }
}

#[cfg(test)]
mod tests;
