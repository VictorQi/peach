use peach_catalog::{
    facets,
    search::{self, Search},
};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList},
};

fn rows<'py>(
    db: &Bound<'py, PyAny>,
    sql: &str,
    bindings: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    Ok(db
        .call_method1("execute", (sql, bindings))?
        .call_method0("fetchall")?
        .cast_into()?)
}

#[pyfunction]
pub fn facet_groups<'py>(
    db: &Bound<'py, PyAny>,
    group: &str,
    scope: &str,
    values: &Bound<'py, PyAny>,
    expression: &str,
) -> PyResult<Bound<'py, PyList>> {
    let sql = facets::group(group, scope, expression)
        .ok_or_else(|| PyValueError::new_err("invalid facet group"))?;
    rows(db, &sql, values)
}

#[pyfunction]
pub fn facet_column<'py>(
    db: &Bound<'py, PyAny>,
    kind: &str,
    scope: &str,
    values: &Bound<'py, PyAny>,
    expression: &str,
    search: &str,
) -> PyResult<Bound<'py, PyList>> {
    let sql = facets::column(kind, scope, expression, search)
        .ok_or_else(|| PyValueError::new_err("invalid facet column"))?;
    rows(db, &sql, values)
}

#[pyfunction]
pub fn catalog_tops(scope: &str, solo: &str) -> String {
    facets::tops(scope, solo)
}

#[pyfunction]
pub fn recent_searches(db: &Bound<'_, PyAny>, limit: i64) -> PyResult<Vec<String>> {
    let records = db.call_method1("execute", (search::HISTORY, (limit.clamp(1, 50),)))?;
    records
        .try_iter()?
        .map(|r| r?.get_item(0)?.extract())
        .collect()
}

#[pyfunction]
pub fn recommend_words(terms: Vec<String>) -> Vec<String> {
    search::words(terms)
}

#[pyfunction]
pub fn shortcut_filters<'py>(
    entries: &Bound<'py, PyList>,
    clean: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let result = PyList::empty(entries.py());
    for entry in entries.iter().take(100) {
        let Ok(item) = entry.cast::<PyDict>() else {
            continue;
        };
        let field = |key: &str| -> PyResult<Option<String>> {
            Ok(item.get_item(key)?.and_then(|v| v.extract().ok()))
        };
        let (Some(id), Some(name), Some(raw)) = (field("id")?, field("name")?, field("href")?)
        else {
            continue;
        };
        let href = match clean.call1((raw,)) {
            Ok(href) => href,
            Err(e) if e.is_instance_of::<PyValueError>(entries.py()) => continue,
            Err(e) => return Err(e),
        };
        let row = PyDict::new(entries.py());
        row.set_item("id", id.chars().take(80).collect::<String>())?;
        row.set_item("name", name.chars().take(80).collect::<String>())?;
        row.set_item("href", href)?;
        result.append(row)?;
    }
    Ok(result)
}

type SuggestionRows<'py> = (Bound<'py, PyList>, Bound<'py, PyList>, i64);
type Expressions<'a> = (&'a str, &'a str, &'a str, &'a str, &'a str);

#[pyfunction]
pub fn suggest<'py>(
    db: &Bound<'py, PyAny>,
    query: &str,
    limit: i64,
    kinds: Vec<String>,
    expressions: Expressions<'_>,
    lengths: Vec<String>,
    hosts: Vec<String>,
) -> PyResult<SuggestionRows<'py>> {
    let py = db.py();
    let search = Search {
        work: expressions.0,
        visible: expressions.1,
        tags: expressions.2,
        members: expressions.3,
        jav: expressions.4,
    };
    let params = PyDict::new(py);
    let [head, tail, prefix] = search::patterns(query);
    params.set_item("head", head)?;
    params.set_item("tail", tail)?;
    params.set_item("prefix", prefix)?;
    params.set_item("limit", limit.clamp(1, 20))?;
    for (i, tag) in lengths.iter().enumerate() {
        params.set_item(format!("lt{i}"), tag)?;
    }
    for (i, host) in hosts.iter().enumerate() {
        params.set_item(format!("host{i}"), host)?;
    }
    let entities = if kinds.iter().any(|k| k != "agency" && k != "asset") {
        rows(db, &search.entities(lengths.len()), &params)?
    } else {
        PyList::empty(py)
    };
    if kinds.iter().any(|k| k == "agency") {
        for agency in rows(db, &search.agencies(hosts.len()), &params)?.iter() {
            entities.append(agency)?;
        }
    }
    let (assets, total) = if kinds.iter().any(|k| k == "asset") {
        let (select, count) = search.assets();
        let assets = rows(db, &select, &params)?;
        let total = if assets.is_empty() {
            0
        } else {
            db.call_method1("execute", (&count, &params))?
                .call_method0("fetchone")?
                .get_item(0)?
                .extract()?
        };
        (assets, total)
    } else {
        (PyList::empty(py), 0)
    };
    Ok((entities, assets, total))
}
