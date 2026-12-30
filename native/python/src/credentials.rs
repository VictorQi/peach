use peach_edit::credentials::{self, Edit};
use pyo3::{exceptions::PyValueError, prelude::*};

type Summary = (Vec<String>, Vec<String>, Vec<String>, Vec<String>);
type Plan = (bool, Vec<String>, Vec<String>);

#[pyfunction]
pub fn source_field_status(
    declared: Vec<String>,
    local: Vec<String>,
    shared: Vec<String>,
) -> Summary {
    let view = credentials::describe(&declared, &local, &shared);
    (
        view.effective,
        view.local_fields,
        view.shared_fields,
        view.missing,
    )
}

#[pyfunction]
pub fn source_field_edit(
    declared: Vec<String>,
    syncable: Vec<String>,
    filled: Vec<String>,
    submitted: usize,
) -> PyResult<Plan> {
    match credentials::plan(&declared, &syncable, &filled, submitted) {
        Some(Edit::Clear) => Ok((true, vec![], vec![])),
        Some(Edit::Save { keep_local, share }) => Ok((false, keep_local, share)),
        None => Err(PyValueError::new_err("invalid fields")),
    }
}
