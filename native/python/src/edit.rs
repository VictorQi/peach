use peach_edit::{self as edit, Invalid};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::BTreeMap;
type Db<'a, 'py> = &'a Bound<'py, PyAny>;
type Revisions = BTreeMap<i64, i64>;
type Receipt = (usize, Vec<String>, Vec<String>, Revisions);

fn check_versions(py: Python<'_>, expected: i64, rows: Revisions) -> PyResult<()> {
    let stale = rows
        .into_iter()
        .filter(|(_, revision)| *revision != expected)
        .collect::<Revisions>();
    if !stale.is_empty() {
        let conflict = py
            .import("peach.field_owners")?
            .getattr("RevisionConflict")?;
        return Err(PyErr::from_value(conflict.call1((expected, stale))?));
    }
    Ok(())
}

pub(super) fn revisions(db: Db<'_, '_>, sql: &str, ids: &[i64]) -> PyResult<Revisions> {
    let mut data = Revisions::new();
    for row in db
        .call_method1("execute", (sql, ids.to_vec()))?
        .try_iter()?
    {
        let row = row?;
        data.insert(row.get_item(0)?.extract()?, row.get_item(1)?.extract()?);
    }
    Ok(data)
}

#[pyfunction]
pub fn edit_revision(db: Db<'_, '_>, ids: Vec<i64>, expected: i64) -> PyResult<()> {
    check_versions(
        db.py(),
        expected,
        revisions(db, &edit::revisions(ids.len()), &ids)?,
    )
}

#[pyfunction]
pub fn edit_fields(
    db: Db<'_, '_>,
    ids: Vec<i64>,
    values: &Bound<'_, PyDict>,
    owner: &str,
    empty: bool,
    expected: Option<i64>,
) -> PyResult<Receipt> {
    let py = db.py();
    let names = values.keys().extract::<Vec<String>>()?;
    let sql = edit::owned(&names, owner, ids.len(), empty)
        .ok_or_else(|| PyValueError::new_err("invalid ownership write"))?;
    let params = values.values();
    for id in &ids {
        params.append(*id)?;
    }
    let mut before = Revisions::new();
    let mut written = vec![false; names.len()];
    let mut refused = vec![false; names.len()];
    for row in db
        .call_method1("execute", (sql.inspect, params))?
        .try_iter()?
    {
        let row = row?;
        before.insert(row.get_item(0)?.extract()?, row.get_item(1)?.extract()?);
        for index in 0..names.len() {
            match row.get_item(index + 2)?.extract::<Option<i64>>()? {
                None => refused[index] = true,
                Some(0) => {}
                Some(_) => written[index] = true,
            }
        }
    }
    if let Some(expected) = expected {
        check_versions(py, expected, before)?;
    }
    let params = PyList::empty(py);
    for value in values.values() {
        params.append(value)?;
    }
    for _ in &names {
        params.append(owner)?;
    }
    for value in values.values() {
        params.append(value)?;
    }
    for id in &ids {
        params.append(*id)?;
    }
    let count = db
        .call_method1("execute", (sql.update, params))?
        .getattr("rowcount")?
        .extract()?;
    let saved = revisions(db, &sql.revisions, &ids)?;
    let included = |selected: Vec<bool>| {
        names
            .iter()
            .zip(selected)
            .filter(|(_, yes)| *yes)
            .map(|(name, _)| name.clone())
            .collect()
    };
    Ok((count, included(written), included(refused), saved))
}

#[pyfunction]
pub fn edit_command(py: Python<'_>, fields: Vec<String>, restore: Vec<String>) -> PyResult<()> {
    if let Err(error) = edit::validate(&fields, &restore) {
        let (code, fields) = match error {
            Invalid::Unknown(names) => ("errors.itemEdit.unknownField", names),
            Invalid::Overlap(names) => ("errors.itemEdit.restoreAndEdit", names),
        };
        let args = PyDict::new(py);
        args.set_item("fields", fields)?;
        let invalid = py
            .import("peach.user_messages")?
            .getattr("UserValueError")?;
        return Err(PyErr::from_value(invalid.call1((code, args))?));
    }
    Ok(())
}

#[pyfunction]
pub fn edit_text(py: Python<'_>, raw: &str) -> PyResult<Option<String>> {
    match edit::normalize(raw) {
        Ok(text) => Ok(text),
        Err(code) => {
            let invalid = py
                .import("peach.user_messages")?
                .getattr("UserValueError")?;
            Err(PyErr::from_value(invalid.call1((code,))?))
        }
    }
}

#[pyfunction]
pub fn edit_restore(db: Db<'_, '_>, asset_id: i64, column: &str) -> PyResult<()> {
    if !edit::COLUMNS.contains(&column) {
        return Err(PyValueError::new_err("invalid field"));
    }
    db.call_method1(
        "execute",
        (edit::UNOWN, (format!("$.\"{column}\""), asset_id)),
    )?;
    if matches!(column, "studio" | "series") {
        db.call_method1("execute", (edit::DETACH, (asset_id, column)))?;
    }
    Ok(())
}

#[pyfunction]
pub fn edit_performer(
    db: Db<'_, '_>,
    asset: i64,
    entity: i64,
    name: &str,
    stamp: &str,
    added: bool,
) -> PyResult<()> {
    let key = format!("{asset}:{entity}");
    if added {
        db.call_method1("execute", (edit::ADD_PERSON, (key,)))?;
        db.call_method1(
            "execute",
            (edit::LINK_PERSON, (asset, format!("performer:{name}"))),
        )?;
    } else {
        db.call_method1("execute", (edit::REMOVE_PERSON, (key, name, stamp)))?;
    }
    Ok(())
}

#[pyfunction]
pub fn edit_tag(
    db: Db<'_, '_>,
    profile: &str,
    asset: i64,
    tag: &str,
    normalized: &str,
    stamp: &str,
    hide: bool,
) -> PyResult<()> {
    if hide {
        db.call_method1("execute", (edit::HIDE, (profile, asset, normalized, stamp)))?;
    } else {
        db.call_method1("execute", (edit::UNHIDE, (profile, asset, normalized)))?;
        db.call_method1("execute", (edit::TAG, (asset, tag)))?;
    }
    Ok(())
}
