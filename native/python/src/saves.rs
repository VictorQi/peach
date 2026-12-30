use peach_catalog::{
    follow::entry_key,
    saves::{self, Rejection, Target},
};
use pyo3::prelude::*;
use std::collections::{HashMap, HashSet};

type SavePlan = (&'static str, Vec<Option<i64>>, Vec<i64>);

#[pyfunction]
pub fn follow_save_plan(
    db: &Bound<'_, PyAny>,
    ids: Vec<i64>,
    expected: Option<HashMap<i64, String>>,
) -> PyResult<SavePlan> {
    let mut rows = Vec::new();
    let mut seen = HashSet::new();
    let mut details = Vec::new();
    let selection = super::follow::selection(&ids);
    for row in db
        .call_method1("execute", (saves::TARGETS, (selection,)))?
        .try_iter()?
    {
        let r = row?;
        let id = r.get_item(0)?.extract::<i64>()?;
        seen.insert(id);
        if let Some(keys) = &expected {
            let key = entry_key(
                &r.get_item(8)?.extract::<String>()?,
                &r.get_item(9)?.extract::<String>()?,
                &r.get_item(10)?.extract::<String>()?,
            );
            if keys.get(&id) != Some(&key) {
                return Ok(("changed", vec![], vec![]));
            }
        }
        if r.get_item(11)?.extract::<i64>()? != 0 {
            details.push(id);
        }
        rows.push(Target {
            id,
            enabled: r.get_item(1)?.extract::<i64>()? == 1,
            linked: r.get_item(2)?.extract()?,
            existing: r.get_item(3)?.extract()?,
            removed: r.get_item(4)?.extract::<i64>()? != 0,
            has_url: r.get_item(5)?.extract::<i64>()? != 0,
            matched: r.get_item(6)?.extract()?,
            withdrawn: r.get_item(7)?.extract::<i64>()? != 0,
        });
    }
    if let Some(id) = ids.iter().find(|id| !seen.contains(*id)) {
        return Ok(("absent", vec![], vec![*id]));
    }
    Ok(match saves::plan(&ids, rows) {
        Ok(ids) => ("ok", ids, details),
        Err(Rejection::Unavailable) => ("unavailable", Vec::new(), vec![]),
        Err(Rejection::MissingUrl) => ("missing", Vec::new(), vec![]),
    })
}

fn associations(links: &[(i64, i64)]) -> PyResult<String> {
    if links.is_empty()
        || links.len() > 1000
        || links.iter().any(|(id, asset)| *id <= 0 || *asset <= 0)
    {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "invalid asset selection",
        ));
    }
    let fields = links
        .iter()
        .map(|(id, asset)| format!(r#""{id}":{asset}"#))
        .collect::<Vec<_>>()
        .join(",");
    Ok(format!("{{{fields}}}"))
}

#[pyfunction]
pub fn follow_save_links(db: &Bound<'_, PyAny>, links: Vec<(i64, i64)>) -> PyResult<usize> {
    db.call_method1("execute", (saves::ATTACH, (associations(&links)?,)))?
        .getattr("rowcount")?
        .extract()
}

#[pyfunction]
pub fn want_acquire(
    db: &Bound<'_, PyAny>,
    links: Vec<(i64, i64)>,
    moment: &str,
    source: &str,
    batch: &str,
) -> PyResult<Vec<i64>> {
    let params = (associations(&links)?, moment, source, batch);
    db.call_method1("execute", (saves::ACQUIRE, params))?
        .try_iter()?
        .map(|row| row?.get_item(0)?.extract())
        .collect()
}
