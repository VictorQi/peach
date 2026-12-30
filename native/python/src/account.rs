use peach_jobs::account::{self, Decision};
use pyo3::prelude::*;

#[pyfunction]
pub fn account_action(
    command: &str,
    writable: bool,
    waiting: bool,
    pending: bool,
    current: bool,
) -> &'static str {
    match account::action(command, writable, waiting, pending, current) {
        Decision::Apply => "apply",
        Decision::Keep => "keep",
        Decision::CancelFirst => "cancel",
        Decision::ReadOnly => "readonly",
        Decision::Busy => "busy",
        Decision::Changed => "changed",
        Decision::Invalid => "invalid",
    }
}
