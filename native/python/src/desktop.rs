use peach_desktop::{self as desktop, Service};
use pyo3::prelude::*;

#[pyfunction]
pub fn desktop_service(
    exiting: bool,
    alive: bool,
    healthy: Option<bool>,
    unready: bool,
) -> &'static str {
    match desktop::service(exiting, alive, healthy, unready) {
        Service::Leave => "leave",
        Service::Probe => "probe",
        Service::Launch => "launch",
        Service::Retry => "retry",
    }
}

#[pyfunction]
pub fn desktop_backoff(streak: u32, base: f64, limit: f64) -> f64 {
    desktop::backoff(streak, base, limit)
}

#[pyfunction]
pub fn desktop_startup(
    enabled: bool,
    silent: bool,
    desktop: bool,
) -> (&'static str, &'static str, &'static str) {
    desktop::startup(enabled, silent, desktop)
}

#[pyfunction]
pub fn desktop_settings(mode: &str, hours: u16) -> Option<&'static str> {
    desktop::settings(mode, hours)
}

#[pyfunction]
pub fn desktop_remaining(hours: u16, last: f64, now: f64) -> f64 {
    desktop::remaining(hours, last, now)
}

#[pyfunction]
pub fn desktop_download(mode: &str, supported: bool, available: bool, stopped: bool) -> bool {
    desktop::download(mode, supported, available, stopped)
}
