use peach_scheduler as scheduler;
use pyo3::prelude::*;

#[pyfunction]
pub fn scheduler_recovery(status: Option<&str>, command: &str, library: bool) -> &'static str {
    scheduler::recovery(status, command, library)
}

#[pyfunction]
pub fn scheduler_next(saved_seconds: Option<f64>, interval_seconds: f64) -> f64 {
    scheduler::next(saved_seconds, interval_seconds)
}

#[pyfunction]
pub fn scheduler_fire(current: bool, started: bool, enabled: bool, running: bool) -> bool {
    scheduler::fire(current, started, enabled, running)
}

#[pyfunction]
pub fn scheduler_due(items: Vec<(f64, f64)>, now: f64, timeout: f64) -> Vec<(usize, bool)> {
    scheduler::due(&items, now, timeout)
}

#[pyfunction]
pub fn scheduler_probe(
    previous: Option<u64>,
    current: Option<u64>,
    unavailable: bool,
) -> &'static str {
    scheduler::probe(previous, current, unavailable)
}
