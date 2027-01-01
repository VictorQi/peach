use peach_auth as auth;
use pyo3::prelude::*;

#[pyfunction]
pub fn access_setup(configured: bool, docker: bool, local: bool, host: bool) -> &'static str {
    auth::setup(configured, docker, local, host)
}

#[pyfunction]
pub fn access_login(legacy: bool, docker: bool, local: bool) -> &'static str {
    auth::login(legacy, docker, local)
}

#[pyfunction]
pub fn access_consent(version: u32, legacy: bool, current: u32) -> bool {
    auth::consent(version, legacy, current)
}

#[pyfunction]
pub fn access_lifetime(days: u32) -> Option<u32> {
    auth::lifetime(days)
}

#[pyfunction]
pub fn access_session(legacy: bool, revoked: bool, record: Option<(bool, bool)>) -> &'static str {
    auth::session(legacy, revoked, record)
}

#[pyfunction]
pub fn access_sessions(rows: Vec<(bool, bool, i64)>) -> Vec<usize> {
    auth::sessions(&rows)
}

#[pyfunction]
pub fn access_revoke(others: bool, rows: Vec<(bool, bool)>) -> Vec<usize> {
    auth::revoke(others, &rows)
}

#[pyfunction]
pub fn access_tutorial(
    read: Vec<String>,
    skipped: Vec<String>,
    step: String,
    skip: bool,
) -> Option<(Vec<String>, Vec<String>)> {
    auth::tutorial(read, skipped, step, skip)
}
