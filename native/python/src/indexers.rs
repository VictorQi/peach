use peach_catalog::indexers;
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
pub fn indexer_retain(rows: Vec<indexers::Field>) -> PyResult<Vec<bool>> {
    indexers::retained(&rows).map_err(PyValueError::new_err)
}

#[pyfunction]
pub fn indexer_query(code: &str) -> String {
    indexers::term(code).to_owned()
}

#[pyfunction]
pub fn indexer_candidates(py: Python<'_>, rows: Vec<indexers::Hit>) -> Vec<indexers::Combined> {
    py.detach(move || indexers::combine(&rows))
}
