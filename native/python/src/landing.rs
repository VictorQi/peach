use peach_jobs::landing::{self, Outcome};
use pyo3::prelude::*;

#[pyfunction]
pub fn landing_status(
    hash: &str,
    expected: &str,
    state: &str,
    progress: f64,
    left: Option<i64>,
    size: Option<i64>,
) -> &'static str {
    match landing::status(hash, expected, state, progress, left, size) {
        Outcome::Running => "running",
        Outcome::Error => "error",
        Outcome::Mismatch => "mismatch",
        Outcome::Done => "done",
    }
}

#[pyfunction]
pub fn landing_main(
    py: Python<'_>,
    rows: Vec<landing::Video>,
    allow_untitled: bool,
) -> Option<i64> {
    py.detach(move || landing::choose(&rows, allow_untitled))
}
