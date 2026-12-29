use peach_avatarpick as picker;
use pyo3::prelude::*;
use std::collections::HashSet;

#[pyfunction]
pub fn avatar_cast(db: &Bound<'_, PyAny>, person: i64) -> PyResult<Vec<(String, i64)>> {
    db.call_method1("execute", (picker::CAST, (person,)))?
        .try_iter()?
        .map(|item| {
            let row = item?;
            Ok((row.get_item(0)?.extract()?, row.get_item(1)?.extract()?))
        })
        .collect()
}

#[pyfunction]
pub fn avatar_asset(db: &Bound<'_, PyAny>, person: i64, asset: i64) -> PyResult<Option<String>> {
    let row = db
        .call_method1("execute", (picker::OWNED, (person, asset)))?
        .call_method0("fetchone")?;
    if row.is_none() {
        Ok(None)
    } else {
        row.get_item(0)?.extract()
    }
}

#[pyfunction]
pub fn avatar_names(entries: Vec<(String, String, bool)>) -> Vec<String> {
    picker::names(entries)
}

#[pyfunction]
pub fn alias_plan(
    have: HashSet<String>,
    candidates: Vec<(String, bool, bool)>,
) -> Vec<&'static str> {
    use picker::Verdict::*;
    picker::plan(have, candidates)
        .into_iter()
        .map(|v| match v {
            Skip => "skip",
            Have => "have",
            Taken => "taken",
            Write => "write",
        })
        .collect()
}

#[pyfunction]
pub fn alias_write(db: &Bound<'_, PyAny>, person: i64, batch: &str, rows: &str) -> PyResult<()> {
    db.call_method1("execute", (picker::WRITE, (person, batch, rows)))?;
    Ok(())
}

#[pyfunction]
pub fn avatar_replace(manual: bool, incoming_manual: bool) -> bool {
    picker::replace(manual, incoming_manual)
}

#[pyfunction]
pub fn avatar_face(faces: Vec<(f64, f64)>, margin: f64) -> Option<usize> {
    picker::face(&faces, margin)
}

#[pyfunction]
pub fn avatar_model(active: bool, failed: bool, present: bool) -> &'static str {
    use picker::Model::*;
    match picker::model(active, failed, present) {
        Downloading => "downloading",
        Failed => "failed",
        Ready => "ready",
        Missing => "missing",
    }
}

#[pyfunction]
pub fn avatar_square(
    w: u32,
    h: u32,
    cx: f64,
    cy: f64,
    relative: f64,
    span: f64,
) -> Option<picker::Square> {
    picker::square(w, h, cx, cy, relative, span)
}

#[pyfunction]
pub fn avatar_groups(items: Vec<picker::Item>) -> Vec<picker::Choice> {
    picker::groups(items)
}
