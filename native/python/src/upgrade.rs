use peach_review::upgrade::{self, Scope, Work, sql};
use pyo3::{
    exceptions::{PyKeyError, PyValueError},
    prelude::*,
};
use std::collections::HashMap;

type Db<'a, 'py> = &'a Bound<'py, PyAny>;

#[pyfunction]
pub fn repair_retry_at(attempt: u32, now: f64, limits: (u64, u64, u32)) -> Option<f64> {
    upgrade::retry_at(attempt, now, limits.0, limits.1, limits.2)
}

#[pyfunction]
pub fn repair_settled(state: &str, same_version: bool, due: Option<f64>, now: f64) -> bool {
    upgrade::settled(state, same_version, due, now)
}

#[pyfunction]
pub fn repair_needs_scope(started: bool, complete: bool, active: bool) -> bool {
    upgrade::needs_scope(started, complete, active)
}

#[pyfunction]
pub fn repair_summary(
    state: (bool, bool, bool, bool, bool),
    counts: (usize, usize, usize, usize),
) -> (&'static str, &'static str) {
    let (enabled, started, complete, local, blocked) = state;
    let (active, failed, waiting, review) = counts;
    let (visible, tasks) = Scope {
        enabled,
        started,
        complete,
        local,
        blocked,
    }
    .summary(Work {
        active: active > 0,
        failed: failed > 0,
        waiting: waiting > 0,
        review: review > 0,
    });
    (visible.name(), tasks.name())
}

#[pyfunction]
pub fn repair_items(db: Db<'_, '_>, mode: &str, rows: Db<'_, '_>) -> PyResult<()> {
    let command = sql::items(mode).ok_or_else(|| PyKeyError::new_err(mode.to_owned()))?;
    db.call_method1("executemany", (command, rows))?;
    Ok(())
}

#[pyfunction]
pub fn repair_probes(db: Db<'_, '_>) -> PyResult<Vec<i64>> {
    db.call_method1("execute", (sql::PROBES,))?
        .try_iter()?
        .map(|row| row?.get_item(0)?.extract())
        .collect()
}

#[pyfunction]
pub fn repair_retry(db: Db<'_, '_>, now: &str) -> PyResult<()> {
    db.call_method1("execute", (sql::RETRY, (now,)))?;
    Ok(())
}

#[pyfunction]
pub fn repair_scope(db: Db<'_, '_>) -> PyResult<(i64, i64)> {
    let row = db
        .call_method1("execute", (sql::SCOPE,))?
        .call_method0("fetchone")?;
    Ok((row.get_item(0)?.extract()?, row.get_item(1)?.extract()?))
}

#[pyfunction]
pub fn repair_counts(db: Db<'_, '_>) -> PyResult<HashMap<String, i64>> {
    let mut counts = HashMap::new();
    for row in db.call_method1("execute", (sql::COUNTS,))?.try_iter()? {
        let row = row?;
        counts.insert(row.get_item(0)?.extract()?, row.get_item(1)?.extract()?);
    }
    Ok(counts)
}

#[pyfunction]
pub fn repair_codes(
    db: Db<'_, '_>,
    changes: Vec<(i64, String, String)>,
    owner: &str,
) -> PyResult<Vec<(i64, String, String)>> {
    let mut current = HashMap::new();
    for batch in changes.chunks(400) {
        let selected =
            upgrade::selected_ids(batch).map_err(|e| PyValueError::new_err(e.to_string()))?;
        for row in db
            .call_method1("execute", (sql::CODES, (selected, owner)))?
            .try_iter()?
        {
            let row = row?;
            let code: Option<String> = row.get_item(1)?.extract()?;
            let owned = row.get_item(2)?.extract::<i64>()? == 1;
            current.insert(
                row.get_item(0)?.extract()?,
                (code.unwrap_or_default(), owned, row.get_item(3)?.extract()?),
            );
        }
    }
    Ok(db
        .py()
        .detach(move || upgrade::approved_codes(changes, &current)))
}
