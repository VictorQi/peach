use peach_diag::{self as diag, Delivery, ExportAction};
use pyo3::prelude::*;

#[pyfunction]
pub fn diag_client(kind: &str, playback: bool) -> &'static str {
    use diag::ClientRecord;
    match diag::client_record(kind, playback) {
        ClientRecord::Context => "context",
        ClientRecord::Timing => "performance",
        ClientRecord::Playback => "playback",
        ClientRecord::Fault => "fault",
    }
}

#[pyfunction]
pub fn diag_timing(phase: &str, elapsed_ms: f64) -> bool {
    diag::valid_timing(phase, elapsed_ms)
}

#[pyfunction]
pub fn diag_export(status: &str, event: &str, current: bool) -> &'static str {
    match diag::export(status, event, current) {
        ExportAction::Start => "start",
        ExportAction::Cancel => "cancel",
        ExportAction::Keep => "keep",
        ExportAction::Publish => "publish",
        ExportAction::Download => "download",
        ExportAction::Reject => "reject",
    }
}

#[pyfunction]
pub fn diag_delivery(reply: &str, backup: bool, public: bool, unchanged: bool) -> &'static str {
    match diag::delivery(reply, backup, public, unchanged) {
        Delivery::Backup => "backup",
        Delivery::Private => "private",
        Delivery::Publish => "publish",
        Delivery::Reject => "reject",
    }
}

#[pyfunction]
pub fn diag_access(local: bool, loopback: bool, authenticated: bool) -> &'static str {
    diag::access(local, loopback, authenticated)
}

#[pyfunction]
pub fn diag_public_images(count: usize, selected: Vec<usize>, publish: bool) -> bool {
    diag::public_images(count, &selected, publish)
}

#[pyfunction]
pub fn diag_codes(values: Vec<String>, limit: usize) -> Option<Vec<String>> {
    diag::codes(values, limit)
}

#[pyfunction]
pub fn diag_edit_ignored(existing: Vec<i64>, selection: Vec<i64>, ignore: bool) -> Vec<i64> {
    diag::edit_ignored(existing, selection, ignore)
}

#[pyfunction]
pub fn diag_group(items: Vec<i64>, ignored: Vec<i64>, show_ignored: bool) -> (Vec<i64>, usize) {
    diag::group(items, ignored, show_ignored)
}

#[pyfunction]
pub fn diag_severity(statuses: Vec<String>) -> &'static str {
    diag::severity(&statuses)
}

#[pyfunction]
pub fn diag_retain(
    status: &str,
    elapsed_ms: i64,
    threshold: i64,
    requested: bool,
    stages: Vec<String>,
    mount_issue: bool,
) -> bool {
    diag::retain(
        status,
        elapsed_ms,
        threshold,
        requested,
        &stages,
        mount_issue,
    )
}

#[pyfunction]
pub fn diag_fits(offset: u64, size: u64, limit: u64) -> bool {
    diag::fits(offset, size, limit)
}
