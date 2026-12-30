use peach_catalog::bindings::{self, Decision};
use pyo3::prelude::*;
use std::collections::BTreeMap;

type Db<'a, 'py> = &'a Bound<'py, PyAny>;

#[pyfunction]
pub fn creator_owners(
    py: Python<'_>,
    db: Db<'_, '_>,
    names: &str,
) -> PyResult<BTreeMap<String, Vec<i64>>> {
    let mut rows = Vec::new();
    for row in db
        .call_method1("execute", (bindings::OWNERS, (names,)))?
        .try_iter()?
    {
        let row = row?;
        rows.push((row.get_item(0)?.extract()?, row.get_item(1)?.extract()?));
    }
    Ok(py.detach(move || bindings::owners(rows)))
}

#[pyfunction]
pub fn creator_decision(
    bound: Vec<i64>,
    known: Vec<i64>,
    named: bool,
) -> (&'static str, Option<i64>) {
    match bindings::decide(&bound, &known, named) {
        Decision::Join(id) => ("join", Some(id)),
        Decision::Hold(id) => ("hold", Some(id)),
        Decision::Conflict => ("conflict", None),
        Decision::Create => ("create", None),
        Decision::Skip => ("skip", None),
    }
}

#[pyfunction]
pub fn creator_bind(db: Db<'_, '_>, id: i64, stamp: &str, selection: &str) -> PyResult<usize> {
    db.call_method1("execute", (bindings::BIND, (id, stamp, selection)))?
        .getattr("rowcount")?
        .extract()
}

fn group(db: Db<'_, '_>, name: &str) -> PyResult<Option<(String, String)>> {
    let row = db
        .call_method1("execute", (bindings::GROUP, (name,)))?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some((
        row.get_item(0)?.extract()?,
        row.get_item(1)?.extract()?,
    )))
}

#[pyfunction]
pub fn creator_alias(
    db: Db<'_, '_>,
    canonical: (String, String),
    spelling: (String, String),
    source: &str,
    stamp: &str,
) -> PyResult<(String, Option<String>)> {
    let (canonical_key, chosen) = canonical;
    let (alias_key, alias) = spelling;
    let root = group(db, &canonical_key)?.unwrap_or((canonical_key, chosen));
    let previous = group(db, &alias_key)?;
    let manual = source == "manual";
    if !manual && previous.is_some() {
        return Ok(("kept".into(), None));
    }
    if root.0 == alias_key {
        return Ok(("same".into(), None));
    }
    if manual
        && let Some((key, _)) = previous
        && key != root.0
    {
        db.call_method1(
            "execute",
            (bindings::REGROUP, (&root.0, &root.1, stamp, key)),
        )?;
    }
    let statement = if manual {
        bindings::MANUAL
    } else {
        bindings::ADD
    };
    db.call_method1(
        "execute",
        (
            statement,
            (&root.0, &root.1, &root.0, &root.1, source, stamp, stamp),
        ),
    )?;
    let changed = db.call_method1(
        "execute",
        (
            statement,
            (alias_key, alias, &root.0, &root.1, source, stamp, stamp),
        ),
    )?;
    if !manual && changed.getattr("rowcount")?.extract::<usize>()? == 0 {
        return Ok(("kept".into(), None));
    }
    Ok(("applied".into(), Some(root.1)))
}
