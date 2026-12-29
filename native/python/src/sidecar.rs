use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
pub fn sidecar_document(
    py: Python<'_>,
    raw: &[u8],
) -> PyResult<(String, Vec<String>, Vec<String>)> {
    let meta = py
        .detach(|| peach_sidecar::document(raw))
        .map_err(PyValueError::new_err)?;
    Ok((meta.payload, meta.identifiers, meta.generic))
}

#[pyfunction]
pub fn sidecar_select(
    stem: &str,
    exact: bool,
    matches: Vec<String>,
    shared: bool,
    single: bool,
    numbered: bool,
) -> (Option<String>, Vec<String>) {
    peach_sidecar::select(stem, exact, matches, shared, single, numbered)
}

#[pyfunction]
pub fn sidecar_poster(py: Python<'_>, data: &[u8]) -> PyResult<Option<super::EncodedCover>> {
    py.detach(|| peach_picture::sidecar_poster(data))
        .map(|value| value.map(|image| (image.data, (image.width, image.height))))
        .map_err(|_| PyValueError::new_err("errors.localPoster.unreadable"))
}

#[pyfunction]
pub fn sidecar_current(
    db: &Bound<'_, PyAny>,
    id: i64,
    path: &str,
    location: &str,
    code: Option<&str>,
) -> PyResult<bool> {
    Ok(!db
        .call_method1(
            "execute",
            (peach_sidecar::CURRENT, (id, path, location, code)),
        )?
        .call_method0("fetchone")?
        .is_none())
}
