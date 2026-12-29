use peach_catalog::wants::{self, Outcome, Search, State, sql};
use pyo3::{exceptions::PyValueError, prelude::*};

type Row<'py> = Bound<'py, PyAny>;
type Db<'a, 'py> = &'a Row<'py>;

fn state(value: &str) -> PyResult<State> {
    State::parse(value).ok_or_else(|| PyValueError::new_err("invalid want state"))
}

#[pyfunction]
pub fn want_input(raw: &str) -> bool {
    wants::valid_input(raw)
}

#[pyfunction]
pub fn want_status(value: &str, age: Option<i32>) -> PyResult<(&'static str, bool)> {
    Ok(state(value)?.status(age))
}

#[pyfunction]
pub fn want_register(
    db: Db<'_, '_>,
    code: &str,
    key: &str,
    origin: &str,
    now: &str,
    feed: Option<i64>,
) -> PyResult<Option<(i64, bool)>> {
    let owned = db
        .call_method1("execute", (sql::OWNED, (key,)))?
        .call_method0("fetchone")?;
    if !owned.is_none() {
        return Ok(None);
    }
    let shell = match feed {
        Some(id) => Some(id),
        None => {
            let row = db
                .call_method1("execute", (sql::SHELL, (key,)))?
                .call_method0("fetchone")?;
            if row.is_none() {
                None
            } else {
                Some(row.get_item(0)?.extract::<i64>()?)
            }
        }
    };
    if let Some(id) = shell {
        db.call_method1("execute", (sql::CLEAR_IGNORE, (id,)))?;
    }
    let prior = db
        .call_method1("execute", (sql::PRIOR, (key,)))?
        .call_method0("fetchone")?;
    if prior.is_none() {
        let cursor =
            db.call_method1("execute", (sql::REGISTER, (code, key, origin, now, shell)))?;
        return Ok(Some((cursor.getattr("lastrowid")?.extract()?, true)));
    }
    let id = prior.get_item(0)?.extract::<i64>()?;
    if state(&prior.get_item(1)?.extract::<String>()?)? == State::Acquired {
        db.call_method1("execute", (sql::REOPEN, (now, id)))?;
    }
    if let Some(shell_id) = shell {
        db.call_method1("execute", (sql::FILL, (now, id, shell_id)))?;
    }
    Ok(Some((id, false)))
}

#[pyfunction]
pub fn want_follow(db: Db<'_, '_>, item: i64, now: &str) -> PyResult<Option<(i64, bool)>> {
    let prior = db
        .call_method1("execute", (sql::FOLLOW, (item,)))?
        .call_method0("fetchone")?;
    if prior.is_none() {
        return Ok(None);
    }
    if prior.get_item(0)?.extract::<String>()? == "ignored" {
        db.call_method1("execute", (sql::SEEN, (item,)))?;
    }
    if let Some(id) = prior.get_item(1)?.extract::<Option<i64>>()? {
        return Ok(Some((id, false)));
    }
    let cursor = db.call_method1("execute", (sql::REGISTER_FOLLOW, (now, item)))?;
    Ok(Some((cursor.getattr("lastrowid")?.extract()?, true)))
}

#[pyfunction]
pub fn want_list<'py>(
    db: Db<'_, 'py>,
    follow: Option<i64>,
    item: Option<i64>,
    ids: Option<&str>,
) -> PyResult<Row<'py>> {
    use sql::Filter;
    match (follow, item, ids) {
        (None, None, None) => db.call_method1("execute", (sql::list(Filter::All),)),
        (Some(id), None, None) => db.call_method1("execute", (sql::list(Filter::Follow), (id,))),
        (None, Some(id), None) => db.call_method1("execute", (sql::list(Filter::Item), (id,))),
        (None, None, Some(selection)) => {
            db.call_method1("execute", (sql::list(Filter::Selected), (selection,)))
        }
        _ => Err(PyValueError::new_err("invalid want selection")),
    }
}

#[pyfunction]
pub fn want_pending<'py>(db: Db<'_, 'py>) -> PyResult<Row<'py>> {
    db.call_method1("execute", (sql::PENDING,))
}

#[pyfunction]
pub fn want_change(db: Db<'_, '_>, ids: &str, reset_at: Option<&str>) -> PyResult<usize> {
    let cursor = match reset_at {
        Some(now) => db.call_method1("execute", (sql::RESET, (now, ids)))?,
        None => db.call_method1("execute", (sql::REMOVE, (ids,)))?,
    };
    cursor.getattr("rowcount")?.extract()
}

#[pyfunction]
pub fn want_restore(db: Db<'_, '_>, rows: Db<'_, '_>, reset: bool) -> PyResult<usize> {
    let statement = if reset {
        sql::RESTORE_RESET
    } else {
        sql::RESTORE_REMOVED
    };
    db.call_method1("executemany", (statement, rows))?
        .getattr("rowcount")?
        .extract()
}

#[pyfunction]
pub fn want_search(
    db: Db<'_, '_>,
    want_id: i64,
    prior: (&str, i64, Option<&str>),
    result: (&str, Option<&str>),
    now: &str,
    fresh: bool,
    limit: i64,
) -> PyResult<&'static str> {
    let outcome =
        Outcome::parse(result.0).ok_or_else(|| PyValueError::new_err("invalid want search"))?;
    let before = Search {
        state: state(prior.0)?,
        attempts: prior.1,
        paused: prior.2,
    };
    if before.state == State::Acquired {
        return Ok(before.state.name());
    }
    let next = before.record(outcome, fresh, limit, now);
    db.call_method1(
        "execute",
        (
            sql::SEARCH,
            (
                next.attempts,
                next.state.name(),
                next.paused,
                now,
                result.0,
                result.1,
                want_id,
            ),
        ),
    )?;
    Ok(next.state.name())
}
