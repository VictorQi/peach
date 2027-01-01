use peach_backup::{self as backup, InvalidPlan};
use pyo3::prelude::*;
use std::collections::HashMap;

#[pyfunction]
pub fn backup_plan(
    available: Vec<(String, String)>,
    applied: HashMap<String, String>,
) -> (Vec<usize>, Option<String>) {
    match backup::pending(&available, applied) {
        Ok(pending) => (pending, None),
        Err(InvalidPlan::Unknown) => (vec![], Some(String::new())),
        Err(InvalidPlan::Changed(version)) => (vec![], Some(version)),
    }
}

#[pyfunction]
pub fn backup_retention(
    files: Vec<(f64, f64, bool)>,
    recent: usize,
    age: f64,
    live: f64,
) -> Vec<bool> {
    backup::retention(&files, recent, age, live)
}

#[pyfunction]
pub fn backup_name(location: &str, name: &str) -> bool {
    backup::valid_name(location, name)
}

#[pyfunction]
pub fn backup_recovery(live: bool, staged: bool, saved: bool) -> &'static str {
    backup::recovery(live, staged, saved)
}

#[pyfunction]
pub fn backup_history(
    db: &Bound<'_, PyAny>,
    target: Vec<String>,
    saved: Vec<String>,
    revisions: bool,
) -> PyResult<()> {
    for sql in backup::history(&target, &saved, revisions) {
        db.call_method1("execute", (sql,))?;
    }
    Ok(())
}
