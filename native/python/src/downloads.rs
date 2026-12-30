use peach_jobs::downloads::{self, Cancel, Submission};
use pyo3::{exceptions::PyValueError, prelude::*};
type Db<'a, 'py> = &'a Bound<'py, PyAny>;

#[pyfunction]
pub fn download_filename(base: &str, candidates: Vec<(String, String)>) -> Option<String> {
    downloads::filename(base, &candidates)
}

#[pyfunction]
pub fn download_submission(blocked: bool, state: Option<&str>) -> &'static str {
    match downloads::submission(state, blocked) {
        Submission::New => "new",
        Submission::Adopt => "adopt",
        Submission::Refuse => "refuse",
    }
}

#[pyfunction]
pub fn download_cancel(state: &str, supported: bool) -> &'static str {
    match downloads::cancel(state, supported) {
        Cancel::Remote => "remote",
        Cancel::Local => "local",
        Cancel::Unavailable => "unavailable",
        Cancel::Finished => "finished",
    }
}

#[pyfunction]
pub fn download_tasks<'py>(
    db: Db<'_, 'py>,
    needle: &str,
    issues: bool,
    states: &str,
    page: i64,
    limit: i64,
    before: Option<i64>,
) -> PyResult<(i64, i64, Bound<'py, PyAny>)> {
    let (count, rows) = downloads::list_sql();
    let pattern = if needle.is_empty() {
        String::new()
    } else {
        format!(
            "%{}%",
            needle
                .replace('!', "!!")
                .replace('%', "!%")
                .replace('_', "!_")
        )
    };
    let total = db
        .call_method1("execute", (count, (&pattern, issues, states)))?
        .call_method0("fetchone")?
        .get_item(0)?
        .extract()?;
    let (number, offset) = downloads::position(total, page, limit)
        .ok_or_else(|| PyValueError::new_err("invalid task page"))?;
    let params = (pattern, issues, states, before, limit + 1, offset);
    let records = db
        .call_method1("execute", (rows, params))?
        .call_method0("fetchall")?;
    Ok((total, number, records))
}

#[pyfunction]
pub fn download_retry(db: Db<'_, '_>, fields: &Bound<'_, pyo3::types::PyTuple>) -> PyResult<bool> {
    Ok(db
        .call_method1("execute", (downloads::RETRY, fields))?
        .getattr("rowcount")?
        .extract::<i64>()?
        > 0)
}
