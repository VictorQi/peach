use peach_catalog::intake;
use pyo3::{exceptions::PyValueError, prelude::*};

type Connection<'a, 'py> = &'a Bound<'py, PyAny>;

#[pyfunction]
pub fn follow_candidates(items: Vec<(String, String, usize)>) -> PyResult<Vec<(usize, usize)>> {
    let plan =
        intake::plan(&items).ok_or_else(|| PyValueError::new_err("invalid discovery plan"))?;
    Ok(plan
        .into_iter()
        .map(|step| (step.index, step.completed))
        .collect())
}

#[pyfunction]
pub fn follow_source_keys(db: Connection<'_, '_>) -> PyResult<Vec<(String, String)>> {
    db.call_method1("execute", (intake::SOURCES,))?
        .call_method0("fetchall")?
        .try_iter()?
        .map(|row| {
            let item = row?;
            Ok((item.get_item(0)?.extract()?, item.get_item(1)?.extract()?))
        })
        .collect()
}

#[pyfunction]
pub fn follow_register(
    db: Connection<'_, '_>,
    fields: &Bound<'_, pyo3::types::PyTuple>,
) -> PyResult<i64> {
    db.call_method1("execute", (intake::ENROLL, fields))?
        .call_method0("fetchone")?
        .get_item(0)?
        .extract()
}

#[pyfunction]
pub fn follow_change_source(
    db: Connection<'_, '_>,
    id: i64,
    stamp: &str,
    enabled: Option<bool>,
    guard: Option<(String, bool)>,
) -> PyResult<&'static str> {
    let row = db
        .call_method1("execute", (intake::ONE, (id,)))?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Ok("missing");
    }
    let current = guard.as_ref().map(|(key, flag)| (key.as_str(), *flag));
    if !intake::current(
        &row.get_item(0)?.extract::<String>()?,
        &row.get_item(1)?.extract::<String>()?,
        &row.get_item(2)?.extract::<String>()?,
        row.get_item(3)?.extract::<i64>()? != 0,
        current,
    ) {
        return Ok("changed");
    }
    if let Some(enable) = enabled {
        db.call_method1("execute", (intake::ENABLE, (enable, stamp, id)))?;
    } else {
        for query in intake::REMOVE {
            db.call_method1("execute", (query, (id,)))?;
        }
    }
    Ok("ok")
}

#[pyfunction]
pub fn follow_location(method: &str, path: &str, query: &str) -> Option<String> {
    intake::subscriptions(method, path, query)
}
