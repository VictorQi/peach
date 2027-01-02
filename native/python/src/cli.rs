use std::collections::HashSet;

use peach_cli as cli;
use pyo3::prelude::*;

#[pyfunction]
pub fn cli_entry(first: &str, commands: HashSet<String>) -> bool {
    cli::entry(first, &commands)
}

#[pyfunction]
pub fn cli_scan(configured: bool, explicit: bool, known: bool) -> &'static str {
    cli::scan(configured, explicit, known)
}

#[pyfunction]
pub fn cli_process(initialized: bool, configured: bool) -> &'static str {
    cli::process(initialized, configured)
}

#[pyfunction]
pub fn cli_progress(total: bool, scanning: bool, status: &str) -> (&'static str, bool) {
    cli::progress(total, scanning, status)
}

#[pyfunction]
pub fn cli_outcome(status: &str) -> (&'static str, u8) {
    cli::outcome(status)
}
