//! Upgrade dispatch, ownership and retry decisions.

use std::collections::{HashMap, HashSet};

pub mod sql;

pub fn retry_at(attempt: u32, now: f64, base: u64, cap: u64, limit: u32) -> Option<f64> {
    if attempt > limit {
        return None;
    }
    let factor = 1_u64
        .checked_shl(attempt.saturating_sub(1))
        .unwrap_or(u64::MAX);
    Some(now + base.saturating_mul(factor).min(cap) as f64)
}

pub fn settled(state: &str, same_version: bool, due: Option<f64>, now: f64) -> bool {
    same_version
        && match state {
            "done" | "queued" | "cancelled" => true,
            "failed" | "deferred" => due.is_none_or(|deadline| deadline > now),
            _ => false,
        }
}

pub fn needs_scope(started: bool, complete: bool, active: bool) -> bool {
    !started || (complete && !active)
}

#[derive(Clone, Copy)]
pub struct Work {
    pub active: bool,
    pub failed: bool,
    pub waiting: bool,
    pub review: bool,
}

#[derive(Clone, Copy)]
pub struct Scope {
    pub enabled: bool,
    pub started: bool,
    pub complete: bool,
    pub local: bool,
    pub blocked: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Status {
    Failed,
    Running,
    Deferred,
    Review,
    Complete,
    Pending,
    Paused,
    Idle,
}

impl Status {
    pub fn name(self) -> &'static str {
        match self {
            Self::Failed => "failed",
            Self::Running => "running",
            Self::Deferred => "deferred",
            Self::Review => "review",
            Self::Complete => "complete",
            Self::Pending => "pending",
            Self::Paused => "paused",
            Self::Idle => "idle",
        }
    }
}

impl Scope {
    // The dispatcher's switch and the progress of already-issued work are shown separately.
    pub fn summary(&self, work: Work) -> (Status, Status) {
        let background = if self.blocked {
            Status::Failed
        } else if work.active {
            Status::Running
        } else if work.failed {
            Status::Failed
        } else if work.waiting {
            Status::Deferred
        } else if work.review {
            Status::Review
        } else if self.complete && self.local {
            Status::Complete
        } else {
            Status::Pending
        };
        let visible = if self.enabled || self.complete || self.blocked || work.failed {
            background
        } else if self.started || work.active {
            Status::Paused
        } else {
            Status::Idle
        };
        (visible, background)
    }
}

pub fn selected_ids(changes: &[(i64, String, String)]) -> Result<String, serde_json::Error> {
    let ids: Vec<_> = changes.iter().map(|row| row.0).collect();
    serde_json::to_string(&ids)
}

pub fn approved_codes(
    changes: Vec<(i64, String, String)>,
    current: &HashMap<i64, (String, bool, String)>,
) -> Vec<(i64, String, String)> {
    let mut seen = HashSet::new();
    changes
        .into_iter()
        .filter_map(|(id, old, new)| {
            let (value, auto, filename) = current.get(&id)?;
            (old != new && !new.is_empty() && *auto && value == &old && seen.insert(id))
                .then(|| (id, new, filename.clone()))
        })
        .collect()
}

#[cfg(test)]
mod tests;
