use peach_pages as pages;
use pyo3::prelude::*;

#[pyfunction]
pub fn pages_shell(template: &str, runtime: &str, entity: Option<&str>, editing: bool) -> String {
    pages::shell(template, runtime, entity, editing)
}

#[pyfunction]
pub fn pages_editor(available: bool, local: bool) -> u16 {
    pages::editor(available, local)
}

#[pyfunction]
pub fn pages_bundle(name: &str) -> Option<(&'static str, bool)> {
    pages::bundle(name)
}

#[pyfunction]
pub fn pages_gzip(header: &str) -> bool {
    pages::accepts_gzip(header)
}

#[pyfunction]
pub fn pages_asset(
    modified: i128,
    size: u64,
    compressible: bool,
    encoding: &str,
    immutable: bool,
) -> (bool, String, &'static str) {
    pages::asset(modified, size, compressible, encoding, immutable)
}

#[pyfunction]
pub fn pages_redirect(source: &str, destination: Option<&str>, query: &str) -> Option<String> {
    pages::redirect(source, destination, query)
}
