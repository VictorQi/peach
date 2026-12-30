use peach_catalog::subscriptions as sub;
use pyo3::prelude::*;

type Db<'a, 'py> = &'a Bound<'py, PyAny>;
type Owner = (String, String, i64, String);
type Alias = (String, i64, String);

#[pyfunction]
pub fn feed_distinct(keys: Vec<String>, limit: usize) -> Vec<usize> {
    sub::first(&keys, limit)
}

#[pyfunction]
pub fn feed_recommend(matches: Vec<sub::Match>, known: Option<i64>) -> Vec<usize> {
    sub::suggest(&matches, known)
}

#[pyfunction]
pub fn feed_directory(
    db: Db<'_, '_>,
    actors: &str,
    numbers: &str,
    names: &str,
) -> PyResult<(Vec<Owner>, Vec<Alias>)> {
    let mut owners = Vec::new();
    let mut aliases = Vec::new();
    for row in db
        .call_method1("execute", (sub::OWNERS, (actors, numbers)))?
        .try_iter()?
    {
        let row = row?;
        owners.push((
            row.get_item(0)?.extract()?,
            row.get_item(1)?.extract()?,
            row.get_item(2)?.extract()?,
            row.get_item(3)?.extract()?,
        ));
    }
    if names != "[]" {
        for row in db
            .call_method1("execute", (sub::MATCHES, (names,)))?
            .try_iter()?
        {
            let row = row?;
            aliases.push((
                row.get_item(0)?.extract()?,
                row.get_item(1)?.extract()?,
                row.get_item(2)?.extract()?,
            ));
        }
    }
    Ok((owners, aliases))
}

#[pyfunction]
pub fn feed_sources<'py>(db: Db<'_, 'py>, kind: &str) -> PyResult<Bound<'py, PyAny>> {
    db.call_method1("execute", (sub::LIST, (kind,)))?
        .call_method0("fetchall")
}

#[pyfunction]
pub fn feed_change_source(db: Db<'_, '_>, id: i64, enabled: Option<bool>) -> PyResult<()> {
    if let Some(on) = enabled {
        db.call_method1("execute", (sub::SWITCH, (on, id)))?;
    } else {
        for sql in sub::REMOVE {
            db.call_method1("execute", (sql, (id,)))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub fn feed_link_source(
    db: Db<'_, '_>,
    kind: &str,
    url: &str,
    performer: i64,
    minutes: i64,
    created: &str,
) -> PyResult<Option<i64>> {
    let item = db
        .call_method1(
            "execute",
            (sub::LINK, (kind, url, performer, minutes, created)),
        )?
        .call_method0("fetchone")?;
    if item.is_none() {
        return Ok(None);
    }
    item.get_item(0)?.extract()
}
