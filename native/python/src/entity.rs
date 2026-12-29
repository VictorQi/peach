use peach_catalog::entity as sql;
use peach_catalog::gallery;
use pyo3::{prelude::*, types::PyList};

type Row<'py> = Bound<'py, PyAny>;
type Db<'a, 'py> = &'a Row<'py>;
type Rows<'py> = Bound<'py, PyList>;

fn one<'py>(db: Db<'_, 'py>, statement: &str, ids: &[i64]) -> PyResult<Row<'py>> {
    db.call_method1("execute", (statement, ids.to_vec()))?
        .call_method0("fetchone")
}
fn rows<'py>(db: Db<'_, 'py>, statement: &str, ids: &[i64]) -> PyResult<Rows<'py>> {
    Ok(db
        .call_method1("execute", (statement, ids.to_vec()))?
        .call_method0("fetchall")?
        .cast_into()?)
}
fn unique(matches: Row<'_>) -> PyResult<Row<'_>> {
    if matches.len()? == 1 {
        matches.get_item(0)
    } else {
        Ok(matches.py().None().into_bound(matches.py()))
    }
}

#[pyfunction]
pub fn entity_profile<'py>(
    db: Db<'_, 'py>,
    kind: &str,
    name: &str,
    key: &str,
    studio_ids: Db<'_, 'py>,
    id: Option<i64>,
) -> PyResult<Row<'py>> {
    if let Some(id) = id {
        return db
            .call_method1("execute", (sql::identity(true), (id, kind)))?
            .call_method0("fetchone");
    }
    let params = (kind, key, name);
    let exact = db
        .call_method1("execute", (sql::CANONICAL, params))?
        .call_method0("fetchone")?;
    if !exact.is_none() {
        return Ok(exact);
    }
    if kind == "studio" {
        let ids = studio_ids
            .call1((db, name))?
            .try_iter()?
            .map(|v| v?.extract::<i64>())
            .collect::<PyResult<Vec<_>>>()?;
        return match ids.as_slice() {
            [id] => one(db, "SELECT * FROM entity WHERE id=?", &[*id]),
            _ => Ok(exact),
        };
    }
    unique(
        db.call_method1("execute", (sql::ALIAS, params))?
            .call_method0("fetchall")?,
    )
}

#[pyfunction]
pub fn entity_redirect<'py>(
    db: Db<'_, 'py>,
    kind: &str,
    name: &str,
    id: Option<i64>,
) -> PyResult<Row<'py>> {
    let source = format!("user:identity-merge:{kind}");
    if let Some(id) = id {
        return db
            .call_method1("execute", (sql::REDIRECT_ID, (id, source, kind)))?
            .call_method0("fetchone");
    }
    unique(
        db.call_method1("execute", (sql::REDIRECT_NAME, (name, source)))?
            .call_method0("fetchall")?,
    )
}

#[pyfunction]
pub fn entity_scope(kind: &str, column: &str, subject: &str) -> String {
    sql::scope(kind, column, subject)
}

type Assets<'py> = (Rows<'py>, Rows<'py>, Rows<'py>, Rows<'py>, Rows<'py>);
#[pyfunction]
pub fn entity_records<'py>(db: Db<'_, 'py>, id: i64, user_source: &str) -> PyResult<Assets<'py>> {
    let user = db
        .call_method1("execute", (sql::USER_ALIASES, (id, user_source)))?
        .call_method0("fetchall")?
        .cast_into()?;
    Ok((
        rows(db, sql::ALIASES, &[id])?,
        user,
        rows(db, sql::LINKS, &[id])?,
        rows(db, sql::TERMS, &[id])?,
        rows(db, sql::REFS, &[id])?,
    ))
}

#[pyfunction]
pub fn entity_labels<'py>(
    db: Db<'_, 'py>,
    id: i64,
    work: &str,
    counted: &str,
) -> PyResult<(Row<'py>, Rows<'py>)> {
    Ok((
        one(db, sql::MAKER, &[id])?,
        rows(db, &sql::labels(work, counted), &[id])?,
    ))
}

type Relations<'py> = (Row<'py>, Rows<'py>, Rows<'py>, Row<'py>);
#[pyfunction]
pub fn entity_relations<'py>(
    db: Db<'_, 'py>,
    id: i64,
    profile: (&str, &str, &str),
    visibility: (&str, &str, &str, &str),
    solo: (&str, &str),
    tags: (&str, &str),
    lengths: Vec<String>,
) -> PyResult<Relations<'py>> {
    let (kind, work, counted) = profile;
    let (asset, rep, scope, person) = visibility;
    let sql = sql::Profile {
        kind,
        work,
        counted,
    };
    let summary = one(db, &sql.summary(asset, rep, solo.0), &[id, id])?;
    let query = sql.tags(scope, tags.0, tags.1, lengths.len());
    let args = PyList::new(db.py(), [id])?;
    for name in lengths {
        args.append(name)?;
    }
    let tags = db
        .call_method1("execute", (query, args))?
        .call_method0("fetchall")?
        .cast_into()?;
    let params = [id, id];
    let roster = rows(
        db,
        &sql.roster(scope, person, solo.1),
        if kind == "agency" {
            &params[..1]
        } else {
            &params
        },
    )?;
    Ok((summary, tags, roster, one(db, sql::HOME, &[id])?))
}

#[pyfunction]
pub fn entity_shape<'py>(
    db: Db<'_, 'py>,
    counted: &str,
    jav: &str,
    id: Option<i64>,
) -> PyResult<(Rows<'py>, Rows<'py>)> {
    let (people, works) = sql::shapes(id.is_some(), counted, jav);
    Ok((
        rows(db, &people, id.as_slice())?,
        rows(db, &works, id.as_slice())?,
    ))
}

#[pyfunction]
pub fn entity_latest<'py>(db: Db<'_, 'py>, ids: Vec<i64>, visible: &str) -> PyResult<Rows<'py>> {
    rows(db, &sql::latest(ids.len(), visible), &ids)
}

#[pyfunction]
pub fn entity_index<'py>(
    db: Db<'_, 'py>,
    kind: &str,
    query: &str,
    page: (i64, i64, &str),
    rules: (&str, &str, &str),
    columns: (&str, &str, &str),
    values: Vec<String>,
) -> PyResult<Rows<'py>> {
    let (work, counted, hidden) = rules;
    let (limit, offset, sort) = page;
    let index = sql::Index {
        work,
        counted,
        hidden,
        sort,
        search: !query.is_empty(),
    };
    let (first, second, solo) = columns;
    let statement = match kind {
        "agencies" => index.agencies(values.len()),
        "studios" => index.studios(),
        "performers" | "creators" | "series" => index.people(first, second, solo),
        _ => index.tags(first, second, values.len()),
    };
    let params = PyList::new(db.py(), values)?;
    if !query.is_empty() {
        params.append(format!("%{query}%"))?;
    }
    if matches!(
        kind,
        "agencies" | "studios" | "performers" | "creators" | "series"
    ) {
        params.append(limit.saturating_add(1))?;
        params.append(offset)?;
    }
    Ok(db
        .call_method1("execute", (statement, params))?
        .call_method0("fetchall")?
        .cast_into()?)
}

#[pyfunction]
pub fn entity_samples<'py>(
    db: Db<'_, 'py>,
    kind: &str,
    id: i64,
    visible: &str,
    tags: &str,
) -> PyResult<Rows<'py>> {
    rows(db, &gallery::works(kind, visible, tags), &[id])
}

#[pyfunction]
pub fn entity_photos<'py>(
    db: Db<'_, 'py>,
    kind: &str,
    id: i64,
    directory: &str,
    tags: &str,
    page: (i64, i64),
    seed: Option<i64>,
) -> PyResult<(Rows<'py>, Rows<'py>)> {
    let (groups, items) = gallery::photos(kind, directory, tags, seed);
    Ok((
        rows(db, &groups, &[id])?,
        rows(db, &items, &[id, page.0, page.1])?,
    ))
}

type Album<'py> = (Row<'py>, i64, Rows<'py>);
#[pyfunction]
pub fn photo_set<'py>(
    db: Db<'_, 'py>,
    id: i64,
    directory: &str,
    page: (i64, i64),
    seed: Option<i64>,
) -> PyResult<Option<Album<'py>>> {
    let anchor = one(db, &gallery::anchor(directory), &[id])?;
    if anchor.is_none() {
        return Ok(None);
    }
    let (count, items) = gallery::album(directory, seed);
    let dir = anchor.get_item("dir")?;
    let loc = anchor.get_item("location")?;
    let total = db
        .call_method1("execute", (count, (&dir, &loc)))?
        .call_method0("fetchone")?
        .get_item(0)?
        .extract()?;
    let photos = db
        .call_method1("execute", (items, (dir, loc, page.0, page.1)))?
        .call_method0("fetchall")?
        .cast_into()?;
    Ok(Some((anchor, total, photos)))
}
