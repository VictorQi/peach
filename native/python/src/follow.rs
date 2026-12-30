use std::collections::HashMap;

use peach_catalog::follow::{self, Current, Rejected, Status};
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
pub fn follow_avatar_key(provider: &str, reference: &str, service: &str, id: &str) -> String {
    follow::avatar_key(provider, reference, service, id)
}
#[pyfunction]
pub fn follow_suggestions(rows: Vec<(String, usize)>, query: &str, limit: usize) -> Vec<usize> {
    follow::suggestions(&rows, query, limit)
}

type Db<'a, 'py> = &'a Bound<'py, PyAny>;
type Receipt = (&'static str, Vec<(i64, &'static str)>);

#[pyfunction]
pub fn follow_posts<'py>(
    db: Db<'_, 'py>,
    statuses: Option<&str>,
    source: Option<i64>,
    limit: i64,
    offset: i64,
) -> PyResult<Bound<'py, PyAny>> {
    let sql = follow::items(statuses.is_some(), source.is_some());
    db.call_method1("execute", (sql, (statuses, source, limit, offset.max(0))))?
        .call_method0("fetchall")
}

#[pyfunction]
pub fn follow_post<'py>(db: Db<'_, 'py>, id: i64) -> PyResult<Bound<'py, PyAny>> {
    db.call_method1("execute", (format!("{} WHERE i.id=?", follow::ROWS), (id,)))?
        .call_method0("fetchone")
}

#[pyfunction]
pub fn follow_selection<'py>(db: Db<'_, 'py>, ids: Vec<i64>) -> PyResult<Bound<'py, PyAny>> {
    let sql = format!(
        "{} WHERE i.id IN (SELECT value FROM json_each(?))",
        follow::ROWS
    );
    db.call_method1("execute", (sql, (selection(&ids),)))?
        .call_method0("fetchall")
}

#[pyfunction]
pub fn follow_order(
    py: Python<'_>,
    rows: Vec<(i64, f64)>,
    descending: bool,
    scale: Option<u32>,
) -> Vec<usize> {
    py.detach(move || follow::by_score(&rows, descending, scale))
}

pub(super) fn selection(ids: &[i64]) -> String {
    let body = ids.iter().map(i64::to_string).collect::<Vec<_>>().join(",");
    format!("[{body}]")
}

#[pyfunction]
pub fn follow_entry_key(provider: &str, reference: &str, external: &str) -> String {
    follow::entry_key(provider, reference, external)
}

#[pyfunction]
pub fn follow_status(
    db: Db<'_, '_>,
    ids: Vec<i64>,
    target: &str,
    expected: Option<&str>,
    previous: Option<HashMap<i64, String>>,
    keys: Option<HashMap<i64, String>>,
) -> PyResult<Receipt> {
    if ids.is_empty() || ids.len() > 1000 || ids.iter().any(|id| *id <= 0) {
        return Err(PyValueError::new_err("invalid selection"));
    }
    let mut rows = Vec::new();
    for value in db
        .call_method1("execute", (follow::CURRENT, (selection(&ids),)))?
        .try_iter()?
    {
        let row = value?;
        let status: String = row.get_item(1)?.extract()?;
        let id: i64 = row.get_item(0)?.extract()?;
        if let Some(ref keys) = keys {
            let key = follow::entry_key(
                &row.get_item(3)?.extract::<String>()?,
                &row.get_item(4)?.extract::<String>()?,
                &row.get_item(5)?.extract::<String>()?,
            );
            if keys.len() != ids.len() || keys.get(&id) != Some(&key) {
                return Ok(("changed", vec![]));
            }
        }
        rows.push(Current {
            id,
            status: Status::parse(&status)
                .ok_or_else(|| PyValueError::new_err("invalid saved state"))?,
            linked: !row.get_item(2)?.is_none(),
        });
    }
    let changes = match follow::changes(&rows, ids.len(), target, expected, previous.as_ref()) {
        Ok(changes) => changes,
        Err(Rejected::Missing) => return Ok(("missing", vec![])),
        Err(Rejected::Changed) => return Ok(("changed", vec![])),
        Err(Rejected::Invalid) => return Ok(("invalid", vec![])),
    };
    for (status, items) in changes {
        db.call_method1(
            "execute",
            (follow::MARK, (status.name(), selection(&items))),
        )?;
    }
    Ok((
        "ok",
        rows.into_iter().map(|r| (r.id, r.status.name())).collect(),
    ))
}
