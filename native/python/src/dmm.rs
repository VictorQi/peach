use peach_scrape::catalog;
use pyo3::prelude::*;

#[pyfunction]
pub fn dmm_portraits<'py>(db: &Bound<'py, PyAny>, numbers: &str) -> PyResult<Bound<'py, PyAny>> {
    db.call_method1("execute", (catalog::PORTRAITS, (numbers,)))
}

#[pyfunction]
pub fn dmm_batch(py: Python<'_>, cids: Vec<String>) -> Vec<usize> {
    py.detach(move || catalog::batch(&cids))
}

#[pyfunction]
pub fn dmm_batch_match(requested: &str, returned: &str, publisher: Option<&str>) -> Option<bool> {
    catalog::matches(requested, returned, publisher)
}

#[pyfunction]
pub fn dmm_catalog_page(
    total: usize,
    requested: usize,
    size: usize,
    max_offset: usize,
) -> Option<(usize, usize)> {
    catalog::page(total, requested, size, max_offset)
}

#[pyfunction]
pub fn dmm_catalog_number(value: &str) -> bool {
    catalog::numeric(value)
}

#[pyfunction]
pub fn dmm_catalog_genres(value: &str) -> Option<Vec<&str>> {
    catalog::genres(value)
}

#[pyfunction]
pub fn dmm_listed(
    rows: Vec<(String, Vec<String>, String)>,
    actor: &str,
    maker: &str,
) -> Vec<usize> {
    catalog::listed(&rows, actor, maker)
}
