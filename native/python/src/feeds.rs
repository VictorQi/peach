use peach_catalog::feeds;
use pyo3::prelude::*;
use std::collections::HashSet;

type Db<'a, 'py> = &'a Bound<'py, PyAny>;

#[pyfunction]
pub fn feed_fresh(
    py: Python<'_>,
    db: Db<'_, '_>,
    source_id: i64,
    keys: &str,
    entries: Vec<feeds::Entry>,
) -> PyResult<(Vec<usize>, usize)> {
    let seen = feed_seen(db, source_id, keys)?;
    Ok(py.detach(move || feeds::fresh(&entries, &seen)))
}

#[pyfunction]
pub fn feed_seen(db: Db<'_, '_>, source_id: i64, keys: &str) -> PyResult<HashSet<String>> {
    let mut seen = HashSet::<String>::new();
    for row in db
        .call_method1("execute", (feeds::SEEN, (source_id, keys)))?
        .try_iter()?
    {
        seen.insert(row?.get_item(0)?.extract()?);
    }
    Ok(seen)
}

#[pyfunction]
pub fn feed_existing(
    db: Db<'_, '_>,
    keys: &str,
    include_discoveries: bool,
) -> PyResult<HashSet<String>> {
    let mut known = HashSet::new();
    for sql in [
        Some(feeds::IN_LIBRARY),
        include_discoveries.then_some(feeds::RECORDED),
    ]
    .into_iter()
    .flatten()
    {
        for row in db.call_method1("execute", (sql, (keys,)))?.try_iter()? {
            known.insert(row?.get_item(0)?.extract::<String>()?);
        }
    }
    Ok(known)
}

#[pyfunction]
pub fn feed_cards(py: Python<'_>, page: String, limit: usize) -> Option<feeds::Page> {
    py.detach(move || feeds::cards(&page, limit))
}
