use peach_catalog::work::{self, Evidence, Header};
use pyo3::prelude::*;

type Values = (Option<String>, Option<String>, Option<String>);
type CommentRow = (usize, String, bool, String);
type CommentPage = (Vec<(usize, String, bool)>, bool);

fn header((title, day, studio): Values) -> Header {
    Header { title, day, studio }
}

#[pyfunction]
pub fn work_input(raw: &str, source: bool) -> bool {
    if source {
        work::valid_source(raw)
    } else {
        work::valid_code(raw)
    }
}

#[pyfunction]
pub fn work_evidence(current: Option<Vec<String>>, saved: Option<&str>) -> &'static str {
    match work::evidence(current.as_deref(), saved) {
        Evidence::Compatible => "compatible",
        Evidence::Ambiguous => "ambiguous",
        Evidence::Changed => "changed",
    }
}

#[pyfunction]
pub fn work_header(
    code: String,
    saved: Values,
    remote: Values,
    original: Option<String>,
) -> Values {
    let fields = header(saved).overlay(code, header(remote), original);
    (fields.title, fields.day, fields.studio)
}

#[pyfunction]
pub fn work_local<'py>(db: &Bound<'py, PyAny>, code: &str) -> PyResult<Bound<'py, PyAny>> {
    db.call_method1("execute", (work::LOCAL, work::lookup(code)))?
        .call_method0("fetchone")
}

#[pyfunction]
pub fn work_wanted(db: &Bound<'_, PyAny>, code: &str) -> PyResult<Option<i64>> {
    let hit = db
        .call_method1("execute", (work::WANTED, (code,)))?
        .call_method0("fetchone")?;
    if hit.is_none() {
        Ok(None)
    } else {
        Ok(Some(hit.get_item(0)?.extract()?))
    }
}

#[pyfunction]
pub fn work_review(
    py: Python<'_>,
    rows: Vec<CommentRow>,
    page: usize,
    size: usize,
    last: usize,
) -> CommentPage {
    py.detach(move || {
        let (items, more) = work::reviews(rows, page, size, last);
        (
            items
                .into_iter()
                .map(|r| (r.index, r.id, r.anonymous))
                .collect(),
            more,
        )
    })
}
