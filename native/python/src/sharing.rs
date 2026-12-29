use peach_review::sharing::{self, Attempt, Preview, Scope};
use pyo3::{prelude::*, types::PyDict};
use std::collections::HashMap;

type Reference = (String, String, String);
type Cast = Vec<(String, Option<Vec<String>>)>;
type Totals = (usize, usize, usize);

#[pyfunction]
pub fn sharing_validate(
    consent: bool,
    schema: u32,
    version: Option<u32>,
    issued: Option<(bool, f64)>,
    now: f64,
) -> bool {
    Preview { schema, issued }.accepts(consent, version, now)
}

#[pyfunction]
pub fn sharing_changes(
    enabled: bool,
    usage: (bool, bool),
    library: (bool, bool),
    metadata: bool,
) -> Option<Vec<&'static str>> {
    sharing::changes(enabled, usage, library, metadata).map(|plan| {
        plan.into_iter()
            .map(|scope| match scope {
                Scope::Usage => "product_usage",
                Scope::Library => "library",
                Scope::Metadata => "metadata",
            })
            .collect()
    })
}

#[pyfunction]
pub fn sharing_budget(sizes: (usize, usize), limits: (usize, usize)) -> bool {
    sharing::budget(sizes, limits)
}

#[pyfunction]
pub fn sharing_snapshot<'py>(
    names: Vec<(bool, bool)>,
    receipt: &Bound<'py, PyDict>,
) -> PyResult<(Totals, Bound<'py, PyDict>)> {
    let filtered = PyDict::new(receipt.py());
    for key in sharing::PUBLIC_FIELDS {
        if let Some(value) = receipt.get_item(key)? {
            filtered.set_item(key, value)?;
        }
    }
    Ok((sharing::totals(names), filtered))
}

#[pyfunction]
pub fn sharing_reserve(revision: bool, stopped: bool, state: (&str, bool, bool)) -> bool {
    let (status, attempted, same_week) = state;
    Attempt {
        status,
        attempted,
        same_week,
    }
    .reserve(revision, stopped)
}

#[pyfunction]
pub fn sharing_send(matched: (bool, bool), stopped: bool, state: (&str, bool, bool)) -> bool {
    let (status, attempted, same_week) = state;
    Attempt {
        status,
        attempted,
        same_week,
    }
    .send(matched.0, matched.1, stopped)
}

#[pyfunction]
pub fn sharing_delivery(
    matched: (bool, bool),
    prior: &str,
    status: &str,
    reason: &str,
) -> Option<(String, String)> {
    sharing::delivery(matched, prior, status, reason).map(|(s, r)| (s.to_owned(), r.to_owned()))
}

#[pyfunction]
pub fn sharing_identity(
    db: &Bound<'_, PyAny>,
    id: i64,
) -> PyResult<Option<(String, Vec<Reference>)>> {
    let entity = db
        .call_method1("execute", (sharing::PERFORMER, (id,)))?
        .call_method0("fetchone")?;
    if entity.is_none() {
        return Ok(None);
    }
    let mut refs = vec![];
    for row in db
        .call_method1("execute", (sharing::REFERENCES, (id,)))?
        .try_iter()?
    {
        let row = row?;
        refs.push((
            row.get_item(0)?.extract()?,
            row.get_item(1)?.extract()?,
            row.get_item(2)?.extract()?,
        ));
    }
    Ok(Some((entity.get_item(0)?.extract()?, refs)))
}

#[pyfunction]
pub fn sharing_names(names: Vec<String>) -> Vec<String> {
    peach_review::requested(names)
}

#[pyfunction]
pub fn sharing_cast(db: &Bound<'_, PyAny>, codes: HashMap<i64, String>) -> PyResult<Cast> {
    let mut cast = sharing::Cast::default();
    for row in db.call_method1("execute", (sharing::CAST,))?.try_iter()? {
        let row = row?;
        let id = row.get_item(0)?.extract::<i64>()?;
        if let Some(code) = codes.get(&id) {
            cast.add(code, row.get_item(1)?.extract()?);
        }
    }
    Ok(db.py().detach(move || cast.finish()))
}
