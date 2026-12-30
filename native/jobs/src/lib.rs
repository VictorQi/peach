#![forbid(unsafe_code)]
//! Task state changes for the original task_run ledger and control receipts.

pub mod account;
pub mod downloads;
pub mod landing;
pub mod schedule;
pub mod targets;

use std::collections::{BTreeMap, HashSet};

#[derive(Debug, Clone, Copy, Eq, PartialEq)]
pub enum Status {
    Pending,
    Running,
    Succeeded,
    Failed,
    Interrupted,
    Cancelled,
}

impl Status {
    pub fn parse(s: &str) -> Option<Self> {
        Some(match s {
            "pending" => Self::Pending,
            "running" => Self::Running,
            "succeeded" => Self::Succeeded,
            "failed" => Self::Failed,
            "cancelled" => Self::Cancelled,
            "interrupted" => Self::Interrupted,
            _ => return None,
        })
    }

    pub fn terminal(self) -> bool {
        !matches!(self, Self::Pending | Self::Running)
    }
}

#[derive(Clone, Copy)]
pub enum Event {
    Progress,
    Suspend,
    Resume,
    Finish(Status),
}

pub fn transition(current: Status, event: Event) -> Option<Status> {
    use Status::*;
    match current {
        Failed | Succeeded | Interrupted | Cancelled => None,
        Pending | Running => match event {
            Event::Finish(next) => next.terminal().then_some(next),
            Event::Progress => (current == Running).then_some(Running),
            Event::Resume => (current == Pending).then_some(Running),
            Event::Suspend => (current == Running).then_some(Pending),
        },
    }
}

// Only the status predicate and columns generated here enter the statement.
// The existing write transaction owns the row lock, rollback and after-commit hooks.
pub fn statement(event: Event, fields: &[String]) -> Option<String> {
    let guard = match (
        transition(Status::Pending, event),
        transition(Status::Running, event),
    ) {
        (Some(_), Some(_)) => "status IN ('pending','running')",
        (Some(_), None) => "status='pending'",
        (None, Some(_)) => "status='running'",
        (None, None) => return None,
    };
    let update = match event {
        Event::Finish(_) => "status=?,finished_at=?,heartbeat_at=?,result_summary=?,\
                             error=?,error_code=?,error_params=?"
            .to_owned(),
        Event::Progress => {
            const COLUMNS: [&str; 6] = [
                "heartbeat_at=?",
                "progress_current=?",
                "progress_total=?",
                "progress_label=?",
                "progress_code=?",
                "progress_params=?",
            ];
            if fields.is_empty() || fields.iter().any(|k| !COLUMNS.contains(&k.as_str())) {
                return None;
            }
            fields.join(",")
        }
        Event::Resume => "status='running',pid=?,host=?,heartbeat_at=?,\
                           result_summary=json_remove(result_summary,'$.paused_for_update')"
            .to_owned(),
        Event::Suspend => {
            "status='pending',pid=0,progress_label=?,progress_code=?,progress_params=?,\
                            result_summary=json_patch(result_summary,?)"
                .to_owned()
        }
    };
    let same = if matches!(event, Event::Resume) {
        " AND task_key=? AND json_extract(result_summary,'$.paused_for_update')=1"
    } else {
        ""
    };
    Some(format!(
        "UPDATE task_run SET {update} WHERE id=? AND {guard}{same}"
    ))
}

#[derive(Clone, Copy, Eq, PartialEq, Debug)]
pub enum Intent {
    Pause,
    Resume,
    Cancel,
}

impl Intent {
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "pause" => Some(Self::Pause),
            "resume" => Some(Self::Resume),
            "cancel" => Some(Self::Cancel),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, Eq, PartialEq, Debug)]
pub enum Command {
    Pause,
    Resume,
    Cancel,
    Speed,
}

#[derive(Clone, Copy, Eq, PartialEq, Debug)]
pub enum Effect {
    Publish(Intent),
    Speed,
    Unchanged,
    Reconcile,
    Reject,
}

pub fn command(intent: Intent, event: Command) -> Effect {
    use Effect::*;
    match (intent, event) {
        (Intent::Cancel, Command::Cancel) => Reconcile,
        (Intent::Cancel, _) => Reject,
        (Intent::Resume, Command::Resume) | (Intent::Pause, Command::Pause) => Unchanged,
        (_, Command::Cancel) => Publish(Intent::Cancel),
        (_, Command::Speed) => Speed,
        (Intent::Pause, Command::Resume) => Publish(Intent::Resume),
        (Intent::Resume, Command::Pause) => Publish(Intent::Pause),
    }
}

pub fn winner(events: &[(Intent, i128)]) -> Option<usize> {
    events
        .iter()
        .enumerate()
        .rev()
        .max_by_key(|(_, (intent, time))| (*intent == Intent::Cancel, *time))
        .map(|(i, _)| i)
}

#[derive(Eq, PartialEq, Debug)]
pub enum Phase {
    Running,
    Pausing,
    Paused,
    Cancelling,
}

pub fn phase(intent: Intent, acknowledged: bool) -> Phase {
    match intent {
        Intent::Pause if acknowledged => Phase::Paused,
        Intent::Pause => Phase::Pausing,
        Intent::Cancel => Phase::Cancelling,
        Intent::Resume => Phase::Running,
    }
}

pub fn queue(
    keys: Vec<String>,
    depth: i64,
    max_depth: i64,
    limit: usize,
) -> (Vec<usize>, usize, usize, usize) {
    if depth > max_depth {
        return (vec![], 0, 0, keys.len());
    }
    let mut unique = HashSet::new();
    let mut selected = Vec::new();
    let mut duplicates = 0;
    let mut truncated = 0;
    for (i, key) in keys.into_iter().enumerate() {
        if key.is_empty() || !unique.insert(key) {
            duplicates += 1;
        } else if selected.len() == limit {
            truncated += 1;
        } else {
            selected.push(i);
        }
    }
    (selected, duplicates, truncated, 0)
}

#[derive(Eq, PartialEq, Debug)]
pub enum Recovery {
    Keep,
    Suspend,
    Interrupt,
}

pub fn recover(local: bool, alive: bool, expired: bool, waiting: bool, saved: bool) -> Recovery {
    if alive || (!local && !expired) || (waiting && saved) {
        Recovery::Keep
    } else if local && saved {
        Recovery::Suspend
    } else {
        Recovery::Interrupt
    }
}

pub type Update = (String, String, i64);

pub fn updates(rows: Vec<Update>) -> Vec<Update> {
    let mut active = BTreeMap::new();
    for (key, status, id) in rows {
        let entry = active.entry(key).or_insert_with(|| (status.clone(), id));
        if (status == "running", id) > (entry.0 == "running", entry.1) {
            *entry = (status, id);
        }
    }
    active
        .into_iter()
        .map(|(key, (status, id))| (key, status, id))
        .collect()
}

/// Match the partial unique index in migration 0028. All other constraints remain errors.
pub const OPEN: &str = "INSERT INTO task_run(task_key,trigger,status,mutex_key,pid,host,\
    started_at,heartbeat_at,progress_current,progress_total,progress_label,progress_code,progress_params,result_summary) \
    VALUES(?,?,'running',?,?,?,?,?,0,?,?,?,?,?) \
    ON CONFLICT(mutex_key) WHERE mutex_key IS NOT NULL AND status IN ('pending','running') DO NOTHING RETURNING id";
pub const ENQUEUE: &str = "INSERT INTO task_run(task_key,trigger,status,mutex_key,pid,host,\
    heartbeat_at,progress_label,progress_code,progress_params,result_summary,parent_run_id,root_run_id,followup_key,followup_depth) \
    VALUES(?,?,'pending',?,?,?,?,?,?,?,'{}',?,?,?,?) \
    ON CONFLICT(mutex_key) WHERE mutex_key IS NOT NULL AND status IN ('pending','running') DO NOTHING RETURNING id";
pub const CLAIM: &str = "UPDATE task_run SET status='running',pid=?,host=?,started_at=COALESCE(started_at,?),\
    heartbeat_at=?,result_summary=json_remove(result_summary,'$.paused_for_update') WHERE id=? AND status='pending'";

pub fn retry(attempt: usize, backoff: &[f64], source: f64) -> Option<f64> {
    let delay = *backoff.get(attempt)?;
    (source.is_finite() && source >= 0. && delay.is_finite() && delay >= 0.)
        .then(|| delay.max(source))
}

fn minute(text: &str) -> Option<u16> {
    let [a, b, b':', c, d] = *text.as_bytes() else {
        return None;
    };
    if ![a, b, c, d].iter().all(u8::is_ascii_digit) {
        return None;
    }
    let hours = (a - b'0') * 10 + (b - b'0');
    let minutes = (c - b'0') * 10 + (d - b'0');
    (hours < 24 && minutes < 60).then_some(u16::from(hours) * 60 + u16::from(minutes))
}
pub fn window(start: &str, end: &str, now: u16) -> Option<bool> {
    let (from, to) = (minute(start)?, minute(end)?);
    if from == to || now >= 1440 {
        return None;
    }
    Some(if from < to {
        (from..to).contains(&now)
    } else {
        now >= from || now < to
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_active_work_settles_once_and_progress_requires_an_owner() {
        for current in [Status::Pending, Status::Running] {
            for result in [
                Status::Succeeded,
                Status::Failed,
                Status::Interrupted,
                Status::Cancelled,
            ] {
                assert_eq!(transition(current, Event::Finish(result)), Some(result));
                for stale in [
                    Event::Resume,
                    Event::Suspend,
                    Event::Progress,
                    Event::Finish(Status::Failed),
                ] {
                    assert_eq!(transition(result, stale), None);
                }
            }
        }
        assert_eq!(transition(Status::Pending, Event::Progress), None);
        assert_eq!(
            transition(Status::Running, Event::Progress),
            Some(Status::Running)
        );
        assert_eq!(
            transition(Status::Pending, Event::Resume),
            Some(Status::Running)
        );
        assert_eq!(
            transition(Status::Running, Event::Suspend),
            Some(Status::Pending)
        );
        assert_eq!(
            transition(Status::Running, Event::Finish(Status::Pending)),
            None
        );
    }

    #[test]
    fn cancellation_is_absorbing_even_if_a_new_parent_request_arrives() {
        for seed in 0..256u64 {
            let mut state = Intent::Resume;
            let mut n = seed;
            let mut stopped = false;
            for _ in 0..80 {
                n = n.wrapping_mul(6364136223846793005).wrapping_add(1);
                let event = [
                    Command::Pause,
                    Command::Resume,
                    Command::Cancel,
                    Command::Speed,
                ][(n >> 42) as usize % 4];
                let effect = command(state, event);
                if stopped {
                    assert!(matches!(effect, Effect::Reject | Effect::Reconcile));
                }
                if let Effect::Publish(intent) = effect {
                    state = intent;
                }
                stopped |= event == Command::Cancel;
                assert_eq!(state == Intent::Cancel, stopped);
            }
        }
    }

    #[test]
    fn acknowledgement_and_command_priority_are_independent_of_the_clock() {
        assert_eq!(phase(Intent::Pause, false), Phase::Pausing);
        assert_eq!(phase(Intent::Pause, true), Phase::Paused);
        assert_eq!(phase(Intent::Cancel, true), Phase::Cancelling);
        assert_eq!(
            winner(&[(Intent::Pause, 11), (Intent::Resume, 11)]),
            Some(0)
        );
        assert_eq!(
            winner(&[
                (Intent::Cancel, 8),
                (Intent::Resume, 13),
                (Intent::Cancel, 10)
            ]),
            Some(2)
        );
        assert_eq!(winner(&[]), None);
    }

    #[test]
    fn bounded_followup_selection_keeps_order_and_accounts_for_every_proposal() {
        for count in 0..250 {
            let keys = (0..count)
                .map(|i| {
                    if i % 5 == 0 {
                        String::new()
                    } else {
                        format!("lane-{}", i % 128)
                    }
                })
                .collect::<Vec<_>>();
            let (indices, duplicates, truncated, depth) = queue(keys, 1, 2, 64);
            assert_eq!(indices.len() + duplicates + truncated + depth, count);
            assert!(indices.len() <= 64 && indices.windows(2).all(|pair| pair[0] < pair[1]));
            assert_eq!(depth, 0);
        }
        assert_eq!(
            queue(vec!["a".into(), "b".into()], 3, 2, 64),
            (vec![], 0, 0, 2)
        );
    }
}
