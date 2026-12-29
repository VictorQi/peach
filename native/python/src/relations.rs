use peach_edit::relations::{self as edit, Mark};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};
use std::collections::HashSet;
type Db<'a, 'py> = &'a Bound<'py, PyAny>;

#[pyfunction]
pub fn edit_membership(
    py: Python<'_>,
    rows: Vec<(i64, Option<String>)>,
    ids: Vec<i64>,
    linked: edit::Links,
    aliases: Option<HashSet<String>>,
) -> (edit::Changes, usize) {
    py.detach(move || edit::membership(rows, &ids, &linked, aliases))
}

fn returned(cursor: Bound<'_, PyAny>) -> PyResult<Vec<i64>> {
    let mut changed = Vec::new();
    for row in cursor.try_iter()? {
        changed.push(row?.get_item(0)?.extract::<i64>()?);
    }
    changed.sort_unstable();
    Ok(changed)
}

#[pyfunction]
pub fn edit_disposal(db: Db<'_, '_>, ids: &str, trash: bool, now: f64) -> PyResult<Vec<i64>> {
    let sql = if trash { edit::TRASH } else { edit::RESTORE };
    returned(db.call_method1("execute", (sql, (now, ids)))?)
}

#[pyfunction]
pub fn edit_roster(
    db: Db<'_, '_>,
    ids: &str,
    path: &str,
    hidden: bool,
    stamp: &str,
) -> PyResult<Vec<i64>> {
    returned(db.call_method1(
        "execute",
        (edit::ROSTER, (path, i64::from(hidden), stamp, ids)),
    )?)
}

#[pyfunction]
pub fn edit_quality(
    db: Db<'_, '_>,
    profile: &str,
    id: i64,
    wanted: bool,
    reason: &str,
) -> PyResult<()> {
    if wanted {
        db.call_method1("execute", (edit::QUALITY, (profile, id, reason)))?;
    } else {
        db.call_method1("execute", (edit::CLEAR_QUALITY, (profile, id)))?;
    }
    Ok(())
}

fn mark(name: &str) -> PyResult<Mark> {
    Mark::parse(name).ok_or_else(|| PyValueError::new_err("unsupported batch operation"))
}

#[pyfunction]
pub fn edit_mark<'py>(
    db: Db<'_, 'py>,
    profile: &str,
    op: &str,
    ids: Vec<i64>,
    json: &str,
    now: f64,
) -> PyResult<Bound<'py, PyDict>> {
    let selected = mark(op)?;
    let previous = PyDict::new(db.py());
    for id in ids {
        if matches!(selected, Mark::Later) {
            previous.set_item(id.to_string(), false)?;
        } else {
            previous.set_item(id.to_string(), db.py().None())?;
        }
    }
    for row in db
        .call_method1("execute", (selected.read(), (profile, json)))?
        .try_iter()?
    {
        let row = row?;
        let key = row.get_item(0)?.extract::<i64>()?.to_string();
        if matches!(selected, Mark::Later) {
            previous.set_item(key, true)?;
        } else {
            previous.set_item(key, row.get_item(1)?)?;
        }
    }
    match selected {
        Mark::Seen => {
            db.call_method1("execute", (selected.apply(), (profile, json, now)))?;
        }
        Mark::Like | Mark::Later => {
            db.call_method1("execute", (selected.apply(), (profile, json)))?;
        }
    }
    Ok(previous)
}

#[pyfunction]
pub fn edit_revert(
    db: Db<'_, '_>,
    profile: &str,
    op: &str,
    previous: &Bound<'_, PyDict>,
) -> PyResult<()> {
    let selected = mark(op)?;
    for (key, value) in previous.iter() {
        let id = key.extract::<i64>()?;
        match selected {
            Mark::Like if value.is_none() => {
                db.call_method1("execute", (edit::UNLIKE, (profile, id)))?;
            }
            Mark::Like => {
                db.call_method1(
                    "execute",
                    (
                        edit::RESET_LIKE,
                        (i64::from(value.is_truthy()?), profile, id),
                    ),
                )?;
            }
            Mark::Later => {
                if !value.extract::<bool>()? {
                    db.call_method1("execute", (edit::UNQUEUE, (profile, id)))?;
                }
            }
            Mark::Seen => {
                db.call_method1("execute", (edit::RESET_FEEDBACK, (value, id)))?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub fn edit_recycle(
    db: Db<'_, '_>,
    ids: &str,
    restore: bool,
    now: f64,
    reason: Option<&str>,
) -> PyResult<()> {
    if restore {
        db.call_method1("execute", (edit::RECOVER, (now, ids)))?;
    } else {
        db.call_method1("execute", (edit::RECYCLE, (reason, now, ids)))?;
    }
    Ok(())
}

fn changed(db: Db<'_, '_>) -> PyResult<i64> {
    db.call_method1("execute", ("SELECT changes()",))?
        .call_method0("fetchone")?
        .get_item(0)?
        .extract()
}

#[pyfunction]
pub fn edit_merge_relations(
    db: Db<'_, '_>,
    target: i64,
    source: i64,
) -> PyResult<std::collections::BTreeMap<&'static str, i64>> {
    use peach_edit::merge::{RELATIONS, Step};
    let mut result = std::collections::BTreeMap::new();
    for step in RELATIONS {
        let sql = match step {
            Step::Count(_, sql) | Step::Execute(sql) => sql,
        };
        db.call_method1("execute", (*sql, (target, source)))?;
        if let Step::Count(key, _) = step {
            result.insert(*key, changed(db)?);
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn edit_redirect(
    db: Db<'_, '_>,
    target: i64,
    source: i64,
    origin: &str,
    stamp: &str,
) -> PyResult<i64> {
    use peach_edit::merge;
    db.call_method1("execute", (merge::FLATTEN, (target, source)))?;
    let redirects = changed(db)?;
    db.call_method1(
        "execute",
        (merge::REDIRECT, (source, target, origin, stamp)),
    )?;
    db.call_method1("execute", (merge::TOUCH, (stamp, target)))?;
    db.call_method1("execute", (merge::FINISH, (source,)))?;
    Ok(redirects)
}
