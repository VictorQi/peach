use peach_browser::{self as browser, Command, PairAction, Pairing, Search};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[pyfunction]
pub fn browser_pair(action: &str, phase: &str) -> &'static str {
    let phase = match phase {
        "pending" => Pairing::Pending,
        "offered" => Pairing::Offered,
        "active" => Pairing::Active,
        _ => Pairing::Unknown,
    };
    match browser::pair(action, phase) {
        PairAction::Offer => "offer",
        PairAction::Activate => "activate",
        PairAction::Keep => "keep",
        PairAction::Reject => "reject",
    }
}

#[pyfunction]
pub fn browser_source(
    scheme: &str,
    authority: &str,
    host: &str,
    keys: Vec<String>,
    fields: Vec<(String, String)>,
) -> bool {
    browser::source(scheme, authority, host, &keys, &fields)
}

#[pyfunction]
pub fn browser_queue(
    states: Vec<String>,
    command: &str,
    index: usize,
    active_limit: usize,
    row_limit: usize,
) -> PyResult<Option<Vec<usize>>> {
    let action = match command {
        "restore" => Command::Restore,
        "add" => Command::Add,
        "replace" => Command::Replace,
        "prioritize" => Command::Prioritize(index),
        _ => return Err(PyValueError::new_err("unknown queue operation")),
    };
    Ok(browser::queue(&states, action, active_limit, row_limit).ok())
}

#[pyfunction]
pub fn browser_schedule(
    rows: Vec<(Option<f64>, Option<f64>)>,
    now: f64,
) -> (Option<usize>, Option<f64>) {
    browser::schedule(&rows, now)
}

#[pyfunction]
pub fn browser_search(
    failed: bool,
    missing: bool,
    after: Option<f64>,
    long_pause: f64,
) -> &'static str {
    match browser::search(failed, missing, after, long_pause) {
        Search::Pause => "pause",
        Search::Retry => "retry",
        Search::Recheck => "recheck",
        Search::Failed => "failed",
        Search::Empty => "no_match",
    }
}

#[pyfunction]
pub fn browser_dismiss(keys: Vec<String>, since: &str, limit: usize) -> Vec<String> {
    browser::dismiss(&keys, since, limit)
}
