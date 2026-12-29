use peach_catalog::{entity, lists as sql};
use pyo3::{
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::HashMap;

type Row<'py> = Bound<'py, PyAny>;
type Db<'a, 'py> = &'a Row<'py>;
type Rows<'py> = Bound<'py, PyList>;
type Members = HashMap<i64, Vec<(i64, Option<String>, Option<String>)>>;
type Ranked = HashMap<i64, Vec<sql::Identity>>;

#[pyfunction]
pub fn playlist_cards<'py>(db: Db<'_, 'py>, profile: &str) -> PyResult<(Rows<'py>, Members)> {
    let cards = db
        .call_method1("execute", (sql::CARDS, (profile,)))?
        .call_method0("fetchall")?
        .cast_into()?;
    let mut members = Members::new();
    for row in db
        .call_method1("execute", (sql::MEMBERS, (profile,)))?
        .try_iter()?
    {
        let row = row?;
        let list = row.get_item(0)?.extract()?;
        members.entry(list).or_default().push((
            row.get_item(1)?.extract()?,
            row.get_item(2)?.extract()?,
            row.get_item(3)?.extract()?,
        ));
    }
    Ok((cards, members))
}

#[pyfunction]
pub fn playlist_detail<'py>(
    db: Db<'_, 'py>,
    id: i64,
    profile: &str,
) -> PyResult<Option<(Row<'py>, Rows<'py>)>> {
    let header = db
        .call_method1("execute", (sql::HEADER, (id, profile)))?
        .call_method0("fetchone")?;
    if header.is_none() {
        return Ok(None);
    }
    let items = db
        .call_method1("execute", (sql::ITEMS, (id, profile)))?
        .call_method0("fetchall")?
        .cast_into()?;
    Ok(Some((header, items)))
}

#[pyfunction]
pub fn playlist_selection(
    live: Vec<i64>,
    current: Option<i64>,
) -> (Option<i64>, Option<i64>, Vec<i64>) {
    let (bookmark, preview) = sql::selection(current, &live);
    (bookmark, preview, sql::ordered(&live, preview))
}

#[pyfunction]
pub fn playlist_faces(batches: HashMap<i64, Vec<i64>>, owners: Ranked, max: usize) -> Ranked {
    batches
        .into_iter()
        .map(|(id, ids)| (id, sql::faces(&ids, &owners, max)))
        .collect()
}

#[pyfunction]
pub fn favorite_identity<'py>(db: Db<'_, 'py>, id: i64) -> PyResult<Row<'py>> {
    db.call_method1("execute", (entity::identity(false), (id,)))?
        .call_method0("fetchone")
}

#[pyfunction]
pub fn favorite_art<'py>(
    db: Db<'_, 'py>,
    ids: Vec<i64>,
    visible: &str,
    solo: &str,
) -> PyResult<Rows<'py>> {
    let sql = sql::favorite_art(ids.len(), visible, solo);
    Ok(db
        .call_method1("execute", (sql, ids))?
        .call_method0("fetchall")?
        .cast_into()?)
}

#[pyfunction]
pub fn favorite_entries<'py>(
    db: Db<'_, 'py>,
    raw: &Bound<'py, PyList>,
    policy: Db<'_, 'py>,
    resolve: Db<'_, 'py>,
) -> PyResult<Rows<'py>> {
    let found = PyDict::new(db.py());
    for item in raw.iter().take(1000) {
        let current = resolve.call1((db, item, policy))?;
        if !current.is_none() {
            found.set_item(current.get_item("key")?, current)?;
        }
    }
    Ok(found.values())
}
