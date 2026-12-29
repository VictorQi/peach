use peach_scan::{self as scan, Disposition, Registration};
use pyo3::{
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::{HashMap, HashSet};

#[pyfunction]
pub fn scan_scope(
    incremental: bool,
    restricted: bool,
    scoped: Option<bool>,
) -> Option<&'static str> {
    scan::scope(incremental, scoped, restricted)
}

#[pyfunction]
pub fn scan_entries(
    names: Vec<String>,
    children: Vec<String>,
    pending: Vec<String>,
) -> (Vec<usize>, Vec<String>) {
    scan::order(&names, children, pending)
}

type Index = (
    HashMap<String, String>,
    Vec<(String, Vec<(i64, String)>)>,
    HashSet<String>,
);

#[pyfunction]
pub fn scan_index(records: Vec<scan::Record>) -> Index {
    let mut paths = HashMap::new();
    let mut conflicts = vec![];
    let mut missing = HashSet::new();
    for (key, entry) in scan::group(records) {
        match entry {
            Registration::Single(path, state) => {
                if scan::resolve(true, Some(state)) == Disposition::Observe {
                    missing.insert(key.clone());
                }
                paths.insert(key, path);
            }
            Registration::Conflict(entries) => conflicts.push((key, entries)),
        }
    }
    conflicts.sort_unstable_by_key(|(_, entries)| entries[0].0);
    (paths, conflicts, missing)
}

#[pyfunction]
pub fn scan_resume(parts: Vec<Vec<String>>) -> bool {
    scan::resume(&parts)
}

#[pyfunction]
pub fn scan_unique(ids: Vec<i64>) -> Vec<usize> {
    scan::unique(&ids)
}

#[pyfunction]
pub fn scan_closest(duration: Option<f64>, candidates: Vec<(i64, Option<f64>)>) -> Option<i64> {
    scan::closest(duration, &candidates)
}

#[pyfunction]
pub fn scan_sidecar(
    stem: &str,
    suffix: &str,
    videos: &Bound<'_, PyAny>,
    artwork: &Bound<'_, PyAny>,
    excluded: bool,
    image: bool,
    derived: bool,
) -> PyResult<bool> {
    if excluded || suffix == ".nfo" {
        return Ok(true);
    }
    if !image {
        return Ok(false);
    }
    if derived {
        return Ok(true);
    }
    if videos.is_empty()? {
        return Ok(false);
    }
    if artwork.contains(stem)? {
        return Ok(true);
    }
    let Some((head, tail)) = stem.rsplit_once('-') else {
        return Ok(false);
    };
    Ok(artwork.contains(tail)? && videos.contains(head)?)
}

#[pyfunction]
pub fn scan_relocate(
    connection: &Bound<'_, PyAny>,
    location: &str,
    path: &str,
    name: &str,
    missing: Vec<(i64, String, String)>,
) -> PyResult<bool> {
    let [(id, old_location, old_path)] = missing.as_slice() else {
        return Ok(false);
    };
    let args = (
        location,
        path,
        name,
        *id,
        old_location,
        old_path,
        location,
        path,
    );
    let cursor = connection.call_method1("execute", (scan::RELOCATE, args))?;
    Ok(cursor.getattr("rowcount")?.extract::<i64>()? == 1)
}

type Observation = (
    String,
    String,
    String,
    String,
    String,
    i64,
    String,
    String,
    String,
);

#[pyfunction]
pub fn scan_batch(
    connection: &Bound<'_, PyAny>,
    records: Vec<Observation>,
    registered: &Bound<'_, PyDict>,
    conflicts: &Bound<'_, PyDict>,
    added: Option<&Bound<'_, PyList>>,
) -> PyResult<Vec<i64>> {
    let mut inserted = vec![];
    let execute = connection.getattr("execute")?;
    for (key, location, path, name, medium, size, mtime, first, last) in records {
        if let Some(conflict) = conflicts.get_item(&key)? {
            for id in conflict.getattr("asset_ids")?.extract::<Vec<i64>>()? {
                execute.call1((scan::CONFLICT, (&last, id)))?;
            }
            continue;
        }
        let existing = registered.get_item(&key)?;
        let stored = match &existing {
            Some(original) => original.extract::<String>()?,
            None => {
                registered.set_item(&key, &path)?;
                if let Some(log) = added {
                    log.append(&key)?;
                }
                path
            }
        };
        let args = (
            &location, &stored, &name, &medium, size, &mtime, &first, &last,
        );
        if existing.is_none() {
            let row = execute
                .call1((scan::INSERT, args))?
                .call_method0("fetchone")?;
            if !row.is_none() {
                inserted.push(row.get_item(0)?.extract()?);
                continue;
            }
        }
        execute.call1((scan::UPSERT, args))?;
    }
    Ok(inserted)
}

#[pyfunction]
pub fn scan_transfer<'py>(
    connection: &Bound<'py, PyAny>,
    table: &str,
    old_id: i64,
    new_id: i64,
) -> PyResult<Bound<'py, PyAny>> {
    let sql = scan::transfer(table)
        .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("unknown record type"))?;
    connection
        .call_method1("execute", (sql, (new_id, old_id)))?
        .call_method0("fetchall")
}

type PersonalCounts = (Option<i64>, Option<i64>);

#[pyfunction]
pub fn scan_counts(old: PersonalCounts, new: PersonalCounts) -> PyResult<PersonalCounts> {
    let count = |a, b| {
        scan::combined(a, b)
            .map_err(|_| pyo3::exceptions::PyOverflowError::new_err("count exceeds SQLite limit"))
    };
    Ok((count(old.0, new.0)?, count(old.1, new.1)?))
}
