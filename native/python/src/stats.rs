use peach_catalog::{projection, stats as sql};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList, PyTuple},
};
use std::collections::BTreeMap;

type Row<'py> = Bound<'py, PyAny>;
type Db<'a, 'py> = &'a Row<'py>;
type Scope<'py> = (String, Row<'py>);
type Rows<'py> = Bound<'py, PyList>;
type Data<'py> = Bound<'py, PyDict>;

fn one<'py>(db: Db<'_, 'py>, query: &str, params: &Row<'py>) -> PyResult<Row<'py>> {
    db.call_method1("execute", (query, params))?
        .call_method0("fetchone")
}
fn all<'py>(db: Db<'_, 'py>, query: &str, params: &Row<'py>) -> PyResult<Rows<'py>> {
    Ok(db
        .call_method1("execute", (query, params))?
        .call_method0("fetchall")?
        .cast_into()?)
}

#[pyfunction]
pub fn stats_coverage<'py>(
    db: Db<'_, 'py>,
    scope: Scope<'py>,
    filter: (&str, bool, &str),
    sort: (&str, &str),
    pagination: (i64, i64),
    region: &str,
) -> PyResult<(i64, i64, Rows<'py>)> {
    let (predicate, missing, term) = filter;
    let order = sql::coverage_order(sort.0, sort.1).map_err(PyValueError::new_err)?;
    let (clause, bindings) = scope;
    let filter = sql::coverage(&clause, predicate, missing, !term.is_empty());
    let params = bindings.call_method0("copy")?.cast_into::<PyList>()?;
    if !term.is_empty() {
        for _ in 0..3 {
            params.append(term)?;
        }
    }
    let total: i64 = one(db, &format!("SELECT count(*){filter}"), &params)?
        .get_item(0)?
        .extract()?;
    let limit = pagination.0.clamp(1, 100);
    let (page, offset) = sql::page(total, limit, pagination.1);
    params.append(limit)?;
    params.append(offset)?;
    let projection = projection(region);
    let items = all(
        db,
        &format!("{projection}{filter} ORDER BY {order} LIMIT ? OFFSET ?"),
        &params,
    )?;
    Ok((total, page, items))
}

#[pyfunction]
pub fn stats_inventory<'py>(
    db: Db<'_, 'py>,
    scope: Scope<'py>,
    libraries: Vec<Scope<'py>>,
    fields: Vec<String>,
    visible: &str,
    content: &str,
) -> PyResult<Data<'py>> {
    let (clause, params) = scope;
    let data = PyDict::new(db.py());
    data.set_item("by_loc", all(db, &sql::locations(&clause), &params)?)?;
    data.set_item("by_medium", all(db, &sql::media(&clause), &params)?)?;
    data.set_item("by_length", all(db, &sql::bands(&clause, false), &params)?)?;
    data.set_item("by_quality", all(db, &sql::bands(&clause, true), &params)?)?;
    let groups = PyList::empty(db.py());
    for (condition, values) in libraries {
        groups.append(one(db, &sql::library(visible, &condition), &values)?)?;
    }
    data.set_item("by_library", groups)?;
    data.set_item(
        "attribution",
        one(db, &sql::attribution(&clause, &fields), &params)?,
    )?;
    data.set_item(
        "tag_source",
        all(db, sql::SOURCES, &PyTuple::empty(db.py()))?,
    )?;
    data.set_item(
        "top_tags",
        all(db, &sql::top_tags(&clause, content), &params)?,
    )?;
    Ok(data)
}

fn count_plays<'py>(
    db: Db<'_, 'py>,
    scope: &str,
    params: &Row<'py>,
    online: bool,
    counts: &mut BTreeMap<i64, i64>,
) -> PyResult<i64> {
    let mut total = 0;
    for row in all(db, &sql::replays(scope, online), params)?.iter() {
        let plays = row.get_item(0)?.extract::<i64>()?;
        let count = row.get_item(1)?.extract::<i64>()?;
        *counts.entry(plays).or_default() += count;
        total += count;
    }
    Ok(total)
}

fn activity<'py>(
    db: Db<'_, 'py>,
    follow: bool,
    local_slot: Db<'_, 'py>,
) -> PyResult<sql::Activity> {
    let mut result = sql::Activity::default();
    for query in [
        Some(sql::LOCAL_ACTIVITY),
        follow.then_some(sql::ONLINE_ACTIVITY),
    ]
    .into_iter()
    .flatten()
    {
        for row in db.call_method1("execute", (query,))?.try_iter()? {
            let stamp = row?.get_item(0)?.extract::<f64>()?;
            if !stamp.is_finite() || stamp <= 0.0 {
                continue;
            }
            if let Some((date, day, hour)) = local_slot
                .call1((stamp,))?
                .extract::<Option<(String, u8, u8)>>()?
            {
                result.record(date, day, hour);
            }
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn stats_playback<'py>(
    db: Db<'_, 'py>,
    scope: Scope<'py>,
    filters: (&str, &str, &str, &str),
    local_slot: Db<'_, 'py>,
) -> PyResult<Data<'py>> {
    let (clause, params) = scope;
    let empty = PyTuple::empty(db.py());
    let mut follow = false;
    let mut preferences = false;
    for row in all(db, sql::TABLES, &empty)?.iter() {
        let name = row.get_item(0)?.extract::<String>()?;
        follow |= name == "follow_playback";
        preferences |= name == "asset_preference";
    }
    let data = PyDict::new(db.py());
    let query = sql::consumption(&clause, filters, preferences);
    data.set_item("library", one(db, &query, &params)?)?;
    data.set_item("totals", one(db, sql::TOTALS, &empty)?)?;
    let mut counts = BTreeMap::new();
    count_plays(db, &clause, &params, false, &mut counts)?;
    let online = if follow {
        count_plays(db, &clause, &params, true, &mut counts)?
    } else {
        0
    };
    data.set_item("online_played", online)?;
    if follow {
        data.set_item(
            "online_play_seconds",
            one(db, sql::ONLINE_SECONDS, &empty)?.get_item(0)?,
        )?;
    } else {
        data.set_item("online_play_seconds", 0)?;
    }
    data.set_item("replays", counts)?;
    data.set_item("recent", all(db, &sql::recent(follow), &empty)?)?;
    let stamps = activity(db, follow, local_slot)?;
    data.set_item("days", stamps.days)?;
    data.set_item("hours", stamps.hours)?;
    Ok(data)
}

type Volume = (usize, bool, Option<(u64, u64, u64)>);
#[pyfunction]
pub fn stats_storage(rows: Vec<Volume>) -> Vec<u128> {
    let mut volumes = sql::Volumes::default();
    for (key, online, readings) in rows {
        volumes.add(key, online, readings);
    }
    volumes.summary().to_vec()
}
