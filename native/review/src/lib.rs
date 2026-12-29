#![forbid(unsafe_code)]
//! Evidence membership, review decisions and rollback of verified writes.

use serde_json::Value;
use std::collections::{BTreeSet, HashSet};

pub mod sharing;
pub mod sql;
pub mod upgrade;

#[derive(Debug, PartialEq, Eq)]
pub enum Action {
    Record,
    Metadata,
    Creator,
    Portrait,
    Logo,
    Restore,
}

pub fn action(category: &str, key: &str, status: &str) -> Result<Action, &'static str> {
    let approval = match category {
        "metadata_fields" => Action::Metadata,
        "creator_tags" => Action::Creator,
        "performer_avatars" => Action::Portrait,
        "studio_logos" => Action::Logo,
        "western_identity" | "code_creators" | "cover_sources" | "fc2_markings"
        | "fc2_similarity" | "video_endcards" => Action::Record,
        _ => return Err("invalid review category"),
    };
    match status {
        _ if key.is_empty() => Err("invalid review decision"),
        "approved" => Ok(approval),
        "rejected" | "skipped" => Ok(Action::Record),
        "restore" => Ok(Action::Restore),
        _ => Err("invalid review decision"),
    }
}

pub fn candidates(keys: Vec<String>) -> (Vec<usize>, usize) {
    // Partitions precede batches; the first row owns the evidence for this key.
    let mut seen = HashSet::new();
    let mut kept = Vec::new();
    let mut dropped = 0;
    for (position, key) in keys.into_iter().enumerate() {
        if key.is_empty() {
            dropped += 1;
        } else if seen.insert(key) {
            kept.push(position);
        }
    }
    (kept, dropped)
}

fn note(raw: &str) -> Value {
    // Historic notes can be plain text. Only explicit boolean flags denote an automatic decision.
    serde_json::from_str(raw).unwrap_or(Value::Null)
}

pub fn automatic(raw: &str) -> bool {
    let record = note(raw);
    record["auto_applied"] == true || record["auto_rejected"] == true
}

#[derive(Debug, PartialEq, Eq)]
pub enum Queue {
    Pending,
    Later,
    Ignored,
}

pub fn queue(status: &str, raw: &str) -> Option<Queue> {
    match status {
        "pending" => Some(Queue::Pending),
        "skipped" => Some(Queue::Later),
        "rejected" if !automatic(raw) => Some(Queue::Ignored),
        _ => None,
    }
}

pub fn restorable(status: &str, raw: &str) -> bool {
    matches!(status, "skipped" | "rejected") && !automatic(raw)
}

#[derive(Debug, PartialEq, Eq)]
pub enum Evidence {
    Current,
    Reopen,
    CheckPriority,
}

fn strings(item: &Value) -> impl Iterator<Item = &str> {
    item.as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
}

pub fn evidence(status: &str, raw: &str, entries: &[(String, bool)]) -> Evidence {
    let keys: HashSet<_> = entries
        .iter()
        .map(|(key, _)| key.trim())
        .filter(|key| !key.is_empty())
        .collect();
    if keys.is_empty() {
        return Evidence::Current;
    }
    let record = note(raw);
    match status {
        "rejected" if record["auto_rejected"] == true => {
            let rejected = strings(&record["candidate_keys"]).map(str::trim).collect();
            if keys.is_subset(&rejected) {
                Evidence::Current
            } else {
                Evidence::Reopen
            }
        }
        "approved" => {
            let selected = record["candidate_key"].as_str().unwrap_or_default();
            let refreshed = record["refreshed_candidate_key"]
                .as_str()
                .unwrap_or_default();
            let mut reviewed: HashSet<_> = strings(&record["reviewed_candidate_keys"]).collect();
            let explicit = !reviewed.is_empty();
            reviewed.extend([selected, refreshed]);
            if entries
                .iter()
                .any(|(key, required)| *required && !reviewed.contains(key.as_str()))
            {
                return Evidence::Reopen;
            }
            if explicit && keys.is_subset(&reviewed) {
                return Evidence::Current;
            }
            if !selected.trim().is_empty()
                && !keys.contains(selected.trim())
                && !keys.contains(refreshed.trim())
            {
                return Evidence::Reopen;
            }
            // Provider identity and the preferred source for this code use the shared catalogue rules.
            Evidence::CheckPriority
        }
        _ => Evidence::Current,
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum ScopeError {
    Empty,
    Outside,
    TooMany(usize),
}

pub fn creator_scope(
    available: Vec<i64>,
    selected: Vec<i64>,
    limit: usize,
) -> Result<Vec<i64>, ScopeError> {
    let available: BTreeSet<_> = available.into_iter().collect();
    let selected: BTreeSet<_> = selected.into_iter().collect();
    if !selected.is_subset(&available) {
        return Err(ScopeError::Outside);
    }
    if available.is_empty() {
        return Err(ScopeError::Empty);
    }
    if !selected.is_empty() {
        return Ok(selected.into_iter().collect());
    }
    if available.len() > limit {
        return Err(ScopeError::TooMany(available.len()));
    }
    Ok(available.into_iter().collect())
}

pub fn requested(items: Vec<String>) -> Vec<String> {
    let mut seen = HashSet::new();
    items
        .into_iter()
        .filter(|key| !key.is_empty() && seen.insert(key.clone()))
        .collect()
}

#[cfg(test)]
mod tests;
