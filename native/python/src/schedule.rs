use peach_jobs::schedule::{self, Outcome};
use pyo3::prelude::*;

#[pyfunction]
pub fn schedule_interval(minutes: i64) -> Option<u32> {
    schedule::interval(minutes)
}

#[pyfunction]
pub fn schedule_delay(tick: u32, failures: u32) -> u32 {
    schedule::delay(tick, failures)
}

#[pyfunction]
pub fn scheduled_sources(
    py: Python<'_>,
    rows: Vec<schedule::Source>,
    requested: Option<Vec<i64>>,
    base: Option<i64>,
) -> Vec<usize> {
    py.detach(move || schedule::selected(&rows, requested.as_deref(), base))
}

#[pyfunction]
pub fn schedule_result(
    busy: bool,
    idle: bool,
    pending: bool,
    results: Vec<(bool, u64)>,
) -> (&'static str, usize, u64) {
    match schedule::summarize(busy, idle, pending, &results) {
        Outcome::Busy => ("busy", 0, 0),
        Outcome::Idle => ("idle", 0, 0),
        Outcome::Pending => ("running", 0, 0),
        Outcome::Finished { failures, added } => ("finished", failures, added),
    }
}
