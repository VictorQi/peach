use peach_cleanup::{self as clean, File};
use pyo3::{exceptions::PyValueError, prelude::*};
use std::collections::HashMap;
type Db<'a, 'py> = &'a Bound<'py, PyAny>;
type Row = (i64, f64, Option<String>, String, bool);
type Group = (Vec<usize>, usize, usize, bool, Vec<String>, i128, bool);
type Selection<'py> = (Bound<'py, PyAny>, Bound<'py, PyAny>, i64);

#[pyfunction]
pub fn cleanup_candidates(
    py: Python<'_>,
    duration: f64,
    pool: Vec<(i64, f64)>,
    limit: usize,
) -> Vec<usize> {
    py.detach(move || clean::candidates(duration, pool, limit))
}

#[pyfunction]
pub fn cleanup_duplicates(
    py: Python<'_>,
    rows: Vec<Row>,
    groups: Vec<Vec<usize>>,
    threshold: i64,
) -> PyResult<Vec<Group>> {
    py.detach(move || {
        let rows: Vec<_> = rows
            .into_iter()
            .map(|(size, duration, hash, drive, part)| File {
                size,
                duration,
                hash,
                drive,
                part,
            })
            .collect();
        clean::duplicates(&rows, groups, threshold).map(|sets| {
            sets.into_iter()
                .map(|g| {
                    (
                        g.files,
                        g.largest,
                        g.longest,
                        g.identical,
                        g.drives,
                        g.reclaimable,
                        g.short_copy,
                    )
                })
                .collect()
        })
    })
    .ok_or_else(|| PyValueError::new_err("invalid duplicate cluster"))
}

#[pyfunction]
pub fn cleanup_recheck(
    py: Python<'_>,
    items: Vec<clean::Staged>,
    current: HashMap<i64, (Option<String>, bool)>,
) -> Vec<bool> {
    py.detach(move || clean::recheck(items, current))
}

#[pyfunction]
pub fn cleanup_selection<'py>(
    db: Db<'_, 'py>,
    ids: &str,
    include_shared: bool,
) -> PyResult<Selection<'py>> {
    let fetch = |sql: &str| {
        db.call_method1("execute", (sql, (ids,)))?
            .call_method0("fetchall")
    };
    let people = fetch(clean::PEOPLE)?;
    let rows = fetch(clean::WORKS)?;
    let shared = if include_shared {
        db.call_method1("execute", (clean::SHARED, (ids,)))?
            .call_method0("fetchone")?
            .get_item(0)?
            .extract()?
    } else {
        0
    };
    Ok((people, rows, shared))
}

#[pyfunction]
pub fn cleanup_delete(db: Db<'_, '_>, ids: Vec<i64>) -> PyResult<()> {
    if ids.is_empty() {
        return Ok(());
    }
    let selected = db
        .py()
        .import("json")?
        .call_method1("dumps", (ids.clone(),))?;
    for sql in clean::DETACH {
        db.call_method1("execute", (*sql, (&selected,)))?;
    }
    for table in clean::REFERENCES {
        let sql = format!("DELETE FROM {table} WHERE asset_id IN (SELECT value FROM json_each(?))");
        db.call_method1("execute", (sql, (&selected,)))?;
    }
    let keys = ids
        .into_iter()
        .map(|id| (format!("asset:{id}:*"),))
        .collect::<Vec<_>>();
    db.call_method1("executemany", (clean::REVIEW, keys))?;
    db.call_method1("execute", (clean::REMOVE, (&selected,)))?;
    Ok(())
}

use peach_cleanup::maintenance as policy;

#[pyfunction]
pub fn cleanup_missing(
    py: Python<'_>,
    items: Vec<policy::Item>,
    live: HashMap<i64, (String, String, Option<String>)>,
) -> Vec<i64> {
    py.detach(move || policy::missing(items, live))
}

#[pyfunction]
pub fn cleanup_mark(db: Db<'_, '_>, selected: &str, stamp: f64, keep: bool) -> PyResult<Vec<i64>> {
    let sql = if keep {
        policy::VANISH
    } else {
        policy::TRASH_MISSING
    };
    let mut result = Vec::new();
    for row in db
        .call_method1("execute", (sql, (stamp, selected)))?
        .try_iter()?
    {
        result.push(row?.get_item(0)?.extract::<i64>()?);
    }
    result.sort_unstable();
    Ok(result)
}

#[pyfunction]
pub fn cleanup_link_state(status: i64, parked: bool) -> &'static str {
    policy::link_state(status, parked)
}

#[pyfunction]
pub fn cleanup_link_resume(
    py: Python<'_>,
    planned: Vec<(i64, String)>,
    saved: Vec<(i64, String)>,
    completed: std::collections::HashSet<i64>,
) -> Vec<usize> {
    py.detach(move || policy::checked_links(planned, saved, completed))
}

#[pyfunction]
pub fn cleanup_link(
    db: Db<'_, '_>,
    id: i64,
    owner: i64,
    url: &str,
    stamp: &str,
    metadata: Option<&str>,
) -> PyResult<usize> {
    let cursor = match metadata {
        Some(value) => db.call_method1(
            "execute",
            (policy::LINK_MARK, (id, owner, url, value, stamp)),
        )?,
        None => db.call_method1("execute", (policy::LINK_DELETE, (id, owner, url)))?,
    };
    cursor.getattr("rowcount")?.extract()
}

#[pyfunction]
pub fn cleanup_retention(
    value: &Bound<'_, PyAny>,
    choices: Vec<i64>,
    default: i64,
    strict: bool,
) -> Option<i64> {
    let number = if value.is_exact_instance_of::<pyo3::types::PyInt>() {
        value.extract::<i64>().ok()
    } else {
        None
    };
    policy::retention(number, &choices, default, strict)
}

#[pyfunction]
pub fn cleanup_reserve(enabled: bool, gib: u64, total: u128) -> u128 {
    policy::reserve(enabled, gib, total)
}

#[pyfunction]
pub fn cleanup_cache_order(
    py: Python<'_>,
    entries: Vec<(usize, u8, f64, String)>,
    recent: f64,
) -> Vec<usize> {
    py.detach(move || policy::cache_order(entries, recent))
}
