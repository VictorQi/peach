use peach_cleanup::resource::{self, Directory, Entry};
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
pub fn resource_listing(
    py: Python<'_>,
    expected: Vec<(Vec<u8>, Vec<i64>)>,
    state: &str,
    entries: Vec<(Vec<u8>, bool, bool)>,
) -> PyResult<(Vec<i64>, usize)> {
    let listing = match state {
        "missing" => Directory::Missing,
        "unavailable" => Directory::Unavailable,
        "listed" => Directory::Entries(
            entries
                .into_iter()
                .map(|(key, folder, error)| {
                    let entry = if error {
                        Entry::Unreadable
                    } else if folder {
                        Entry::Directory
                    } else {
                        Entry::File
                    };
                    (key, entry)
                })
                .collect(),
        ),
        _ => return Err(PyValueError::new_err("unknown directory state")),
    };
    Ok(py.detach(move || resource::compare(expected, listing)))
}

#[pyfunction]
pub fn resource_scan_valid(id: &str, current: &str, status: &str, applied: bool) -> bool {
    resource::valid(id, current, status, applied)
}

#[pyfunction]
pub fn resource_apply_fields(keys: Vec<String>) -> Vec<String> {
    keys.into_iter()
        .filter(|k| resource::public_field(k))
        .collect()
}

#[pyfunction]
pub fn resource_pending(py: Python<'_>, ids: Vec<i64>, processed: Vec<i64>) -> Vec<i64> {
    py.detach(move || resource::pending(ids, processed))
}

#[pyfunction]
pub fn resource_summary(
    py: Python<'_>,
    ids: Vec<i64>,
    kept: Vec<i64>,
    sources: Vec<(usize, usize)>,
) -> (Vec<i64>, usize, usize, usize) {
    py.detach(move || resource::summary(ids, kept, sources))
}

#[pyfunction]
pub fn resource_holders(db: &Bound<'_, PyAny>, ids: &str) -> PyResult<Vec<i64>> {
    db.call_method1("execute", (resource::HOLDERS, (ids,)))?
        .try_iter()?
        .map(|row| row?.get_item(0)?.extract())
        .collect()
}
