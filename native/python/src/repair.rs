use peach_repair as repair;
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

fn invalid(code: &'static str) -> PyErr {
    PyValueError::new_err(code)
}

#[pyfunction]
pub fn repair_decode(py: Python<'_>, data: &[u8]) -> PyResult<Vec<u64>> {
    py.detach(|| repair::decode(data)).map_err(invalid)
}

#[pyfunction]
pub fn repair_rank(
    py: Python<'_>,
    times: Vec<u64>,
    output: &[u8],
    allowed: usize,
) -> PyResult<(Vec<usize>, Vec<usize>)> {
    py.detach(|| repair::rank(&times, output, allowed))
        .map_err(invalid)
}

#[pyfunction]
pub fn repair_timing<'py>(
    py: Python<'py>,
    times: Vec<u64>,
    rank: Vec<usize>,
) -> PyResult<(Bound<'py, PyBytes>, u64, u64)> {
    let result = py
        .detach(|| repair::timing(&times, &rank))
        .map_err(invalid)?;
    Ok((
        PyBytes::new(py, &result.ctts),
        result.shift,
        result.tolerance,
    ))
}

#[pyfunction]
pub fn repair_inspect<'py>(
    py: Python<'py>,
    data: &[u8],
    body: usize,
) -> PyResult<(Bound<'py, PyBytes>, Option<Bound<'py, PyBytes>>, u64)> {
    let found = py.detach(|| repair::inspect(data, body)).map_err(invalid)?;
    Ok((
        PyBytes::new(py, &found.stts),
        found.edits.map(|raw| PyBytes::new(py, &raw)),
        found.duration,
    ))
}

#[pyfunction]
pub fn repair_rebuild<'py>(
    py: Python<'py>,
    data: &[u8],
    body: usize,
    tail: bool,
    ctts: &[u8],
    edits: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let rebuilt = py
        .detach(|| repair::rebuild(data, body, tail, ctts, edits))
        .map_err(invalid)?;
    Ok(PyBytes::new(py, &rebuilt))
}

#[pyfunction]
pub fn repair_edits<'py>(
    py: Python<'py>,
    payload: Option<&[u8]>,
    shift: u64,
    duration: u64,
    tolerance: u64,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = py
        .detach(|| repair::edits(payload, shift, duration, tolerance))
        .map_err(invalid)?;
    Ok(PyBytes::new(py, &out))
}

#[pyfunction]
pub fn repair_acceptable(
    video: f64,
    audio: Option<f64>,
    errors: i64,
    maximum: i64,
    drift: f64,
) -> bool {
    repair::acceptable(video, audio, errors, maximum, drift)
}

#[pyfunction]
pub fn repair_references(
    py: Python<'_>,
    target: &str,
    candidates: Vec<(String, bool)>,
    limit: usize,
) -> Vec<usize> {
    py.detach(|| repair::references(target, candidates, limit))
}

#[pyfunction]
pub fn repair_current(db: &Bound<'_, PyAny>, id: i64, path: &str) -> PyResult<bool> {
    Ok(!db
        .call_method1("execute", (repair::LEDGER_MATCH, (id, path)))?
        .call_method0("fetchone")?
        .is_none())
}

#[pyfunction]
pub fn repair_replaced(
    db: &Bound<'_, PyAny>,
    id: i64,
    path: &str,
    size: u64,
    date: &str,
) -> PyResult<i64> {
    db.call_method1("execute", (repair::REPLACED, (size, date, id, path)))?
        .getattr("rowcount")?
        .extract()
}
