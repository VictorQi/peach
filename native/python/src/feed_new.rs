use peach_catalog::feed_new;
use pyo3::{exceptions::PyValueError, prelude::*};
use std::collections::HashSet;
type Db<'a, 'py> = &'a Bound<'py, PyAny>;

#[pyfunction]
pub fn feed_new_page<'py>(
    db: Db<'_, 'py>,
    state: &str,
    filtered: bool,
    limit: usize,
    person: Option<i64>,
) -> PyResult<Bound<'py, PyAny>> {
    if !(1..=100).contains(&limit) {
        return Err(PyValueError::new_err("invalid page size"));
    }
    db.call_method1(
        "execute",
        (feed_new::page(state, filtered), (person, limit + 1)),
    )?
    .call_method0("fetchall")
}

#[pyfunction]
pub fn feed_new_targets<'py>(db: Db<'_, 'py>, ids: &str) -> PyResult<Bound<'py, PyAny>> {
    db.call_method1("execute", (feed_new::SELECTED, (ids,)))?
        .call_method0("fetchall")
}

#[pyfunction]
pub fn feed_new_people(db: Db<'_, '_>, names: &str) -> PyResult<Vec<(String, i64, String)>> {
    let mut rows = Vec::new();
    for result in db
        .call_method1("execute", (feed_new::PEOPLE, (names,)))?
        .try_iter()?
    {
        let row = result?;
        rows.push((
            row.get_item(0)?.extract()?,
            row.get_item(1)?.extract()?,
            row.get_item(2)?.extract()?,
            row.get_item(3)?.extract()?,
        ));
    }
    Ok(feed_new::resolve(rows))
}

#[pyfunction]
pub fn feed_new_mark(
    db: Db<'_, '_>,
    ids: &str,
    action: &str,
    moment: &str,
) -> PyResult<HashSet<i64>> {
    let sql = feed_new::mark(action).ok_or_else(|| PyValueError::new_err("invalid action"))?;
    let setting = matches!(action, "read" | "ignore").then_some(moment);
    let mut changes = HashSet::new();
    for result in db
        .call_method1("execute", (sql, (setting, ids)))?
        .try_iter()?
    {
        changes.insert(result?.get_item(0)?.extract::<i64>()?);
    }
    Ok(changes)
}

#[pyfunction]
pub fn feed_new_wants(db: Db<'_, '_>, selected: &str, moment: &str) -> PyResult<HashSet<String>> {
    let mut created = HashSet::new();
    for row in db
        .call_method1("execute", (feed_new::ADD, (selected, moment)))?
        .try_iter()?
    {
        created.insert(row?.get_item(0)?.extract::<String>()?);
    }
    Ok(created)
}
