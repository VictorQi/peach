use peach_catalog::{
    detail as sql, discovery,
    related::{self, Features},
};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::{HashMap, HashSet};

type Rows<'a> = Bound<'a, PyList>;
type Row<'a> = Bound<'a, PyAny>;
type Db<'a, 'py> = &'a Bound<'py, PyAny>;

fn one<'py>(db: Db<'_, 'py>, query: &str, id: i64) -> PyResult<Row<'py>> {
    db.call_method1("execute", (query, (id,)))?
        .call_method0("fetchone")
}
fn all<'py>(db: Db<'_, 'py>, query: &str, params: &[i64]) -> PyResult<Rows<'py>> {
    Ok(db
        .call_method1("execute", (query, params.to_vec()))?
        .call_method0("fetchall")?
        .cast_into()?)
}

#[pyfunction]
pub fn asset_detail<'py>(db: Db<'_, 'py>, id: i64, region: &str) -> PyResult<Row<'py>> {
    one(db, &sql::detail(region), id)
}
#[pyfunction]
pub fn asset_tags<'py>(
    db: Db<'_, 'py>,
    id: i64,
    visible: &str,
    canonical: &str,
) -> PyResult<(Rows<'py>, Rows<'py>)> {
    let (legacy, entities) = sql::tags(visible, canonical);
    Ok((all(db, &legacy, &[id])?, all(db, &entities, &[id])?))
}
#[pyfunction]
pub fn followed_asset<'py>(db: Db<'_, 'py>, id: i64) -> PyResult<Row<'py>> {
    one(db, sql::FOLLOW, id)
}
#[pyfunction]
pub fn group_rows<'py>(db: Db<'_, 'py>) -> PyResult<(Rows<'py>, Rows<'py>)> {
    let rows = all(db, sql::GROUP_ROWS, &[])?;
    let tags = if rows.is_empty() {
        PyList::empty(db.py())
    } else {
        all(db, sql::GROUP_TAGS, &[])?
    };
    Ok((rows, tags))
}
#[pyfunction]
pub fn queue_seed<'py>(db: Db<'_, 'py>, id: i64) -> PyResult<Row<'py>> {
    one(db, sql::QUEUE_SEED, id)
}
#[pyfunction]
pub fn related_candidates<'py>(
    db: Db<'_, 'py>,
    id: i64,
    region: &str,
) -> PyResult<(Row<'py>, Rows<'py>)> {
    let source = one(db, sql::RELATED_SEED, id)?;
    if source.is_none() {
        return Ok((source, PyList::empty(db.py())));
    }
    let keys = all(db, sql::RELATED_KEYS, &[id])?;
    if keys.is_empty() {
        return Ok((source, PyList::empty(db.py())));
    }
    let mut params = vec![id];
    for row in keys.iter() {
        params.push(row.get_item(0)?.extract()?);
    }
    Ok((
        source,
        all(db, &sql::candidates(region, keys.len()), &params)?,
    ))
}

#[pyfunction]
pub fn related_entities<'py>(db: Db<'_, 'py>, ids: Vec<i64>) -> PyResult<Rows<'py>> {
    let out = PyList::empty(db.py());
    for batch in ids.chunks(800) {
        out.call_method1("extend", (all(db, &sql::entities(batch.len()), batch)?,))?;
    }
    Ok(out)
}

type FeatureRow = (i64, Option<i64>, Option<f64>, Vec<Vec<i64>>);
type Score = (usize, f64, f64, Vec<usize>, Vec<i64>);

type PreferenceRow = (f64, Option<String>, Option<f64>);

#[pyfunction]
pub fn rank_discoveries(
    py: Python<'_>,
    source: FeatureRow,
    candidates: Vec<FeatureRow>,
    limit: usize,
    seed: String,
    diversity: f64,
    options: (Vec<PreferenceRow>, Option<bool>),
) -> PyResult<Vec<Score>> {
    let (scored, descending) = options;
    if candidates.len() != scored.len() {
        return Err(PyValueError::new_err("missing discovery ratings"));
    }
    py.detach(move || {
        let source = feature(source)?;
        let items = candidates
            .into_iter()
            .map(feature)
            .collect::<PyResult<Vec<_>>>()?;
        let ratings = scored
            .into_iter()
            .map(|(score, text, number)| {
                let field = match (text, number) {
                    (Some(v), _) => related::Field::Text(v),
                    (None, Some(v)) => related::Field::Number(v),
                    _ => related::Field::Missing,
                };
                related::Rating { score, field }
            })
            .collect::<Vec<_>>();
        let prefs = related::Preferences {
            ratings: &ratings,
            descending,
        };
        Ok(
            related::select(&source, &items, limit, &seed, diversity, Some(prefs))
                .into_iter()
                .map(|r| (r.index, r.score, r.rank, r.reasons, r.shared))
                .collect(),
        )
    })
}

#[pyfunction]
pub fn discovery_library<'py>(
    db: Db<'_, 'py>,
    region: &str,
    eligible: &str,
) -> PyResult<Rows<'py>> {
    all(db, &discovery::library(region, eligible), &[])
}

#[pyfunction]
pub fn discovery_entities<'py>(
    db: Db<'_, 'py>,
    ids: Vec<i64>,
    visible: &str,
) -> PyResult<Rows<'py>> {
    let result = PyList::empty(db.py());
    for chunk in ids.chunks(800) {
        result.call_method1(
            "extend",
            (all(db, &discovery::entities(chunk.len(), visible), chunk)?,),
        )?;
    }
    Ok(result)
}

#[pyfunction]
pub fn discovery_score(inputs: Vec<(String, f64, Vec<f64>)>) -> f64 {
    let dimensions = inputs
        .into_iter()
        .map(|(kind, weight, scores)| discovery::Dimension {
            kind,
            weight,
            scores,
        })
        .collect::<Vec<_>>();
    discovery::score(&dimensions)
}

#[pyfunction]
pub fn discovery_candidates(py: Python<'_>, rows: Vec<(i64, f64)>) -> Vec<usize> {
    py.detach(move || discovery::candidates(&rows))
}

#[pyfunction]
pub fn discovery_cohort(
    py: Python<'_>,
    rows: Vec<(i64, String)>,
    picked: Vec<String>,
    cursor: usize,
    limit: usize,
) -> Vec<String> {
    py.detach(move || discovery::cohort(rows, picked, cursor, limit))
}

fn feature((id, year, duration, groups): FeatureRow) -> PyResult<Features> {
    let groups: [Vec<i64>; 5] = groups
        .try_into()
        .map_err(|_| PyValueError::new_err("invalid entity groups"))?;
    Ok(Features {
        id,
        year,
        duration,
        entities: groups.map(|ids| ids.into_iter().collect()),
    })
}

#[pyfunction]
pub fn rank_related(
    py: Python<'_>,
    source: FeatureRow,
    candidates: Vec<FeatureRow>,
    limit: usize,
    seed: String,
    diversity: f64,
) -> PyResult<Vec<Score>> {
    py.detach(move || {
        let source = feature(source)?;
        let candidates = candidates
            .into_iter()
            .map(feature)
            .collect::<PyResult<Vec<_>>>()?;
        Ok(related::rank(&source, &candidates, limit, &seed, diversity)
            .into_iter()
            .map(|r| (r.index, r.score, r.rank, r.reasons, r.shared))
            .collect())
    })
}

#[pyfunction]
pub fn quality_goals<'py>(db: Db<'_, 'py>, profile: &str) -> PyResult<Rows<'py>> {
    Ok(db
        .call_method1("execute", (sql::QUALITY, (profile,)))?
        .call_method0("fetchall")?
        .cast_into()?)
}

fn increment(counts: &Bound<'_, PyDict>, key: &str) -> PyResult<()> {
    let current = counts
        .get_item(key)?
        .map(|v| v.extract::<usize>())
        .transpose()?
        .unwrap_or(0);
    counts.set_item(key, current + 1)
}

#[pyfunction]
pub fn link_summary<'py>(
    db: Db<'_, 'py>,
    hostname: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = db.py();
    let links = all(db, sql::LINKS, &[])?;
    let kinds = PyDict::new(py);
    let roles = PyDict::new(py);
    let mut entities = HashSet::new();
    let mut hosts: HashMap<String, (usize, i64)> = HashMap::new();
    for row in links.iter() {
        entities.insert(row.get_item(7)?.extract::<i64>()?);
        increment(&kinds, &row.get_item(1)?.extract::<String>()?)?;
        increment(&roles, &row.get_item(5)?.extract::<String>()?)?;
        let mut host = row
            .get_item(4)?
            .extract::<Option<String>>()?
            .unwrap_or_default();
        if host.is_empty() {
            host = hostname.call1((row.get_item(3)?,))?.extract()?;
        }
        if !host.is_empty() {
            hosts
                .entry(host)
                .or_insert((0, row.get_item(0)?.extract()?))
                .0 += 1;
        }
    }
    let mut ordered: Vec<_> = hosts.into_iter().collect();
    ordered.sort_by(|(a, (na, _)), (b, (nb, _))| nb.cmp(na).then(a.cmp(b)));
    let top = PyList::empty(py);
    let first = PyDict::new(py);
    for (host, (count, id)) in ordered.into_iter().take(12) {
        first.set_item(&host, id)?;
        top.append((host, count))?;
    }
    let result = PyDict::new(py);
    result.set_item("ok", true)?;
    result.set_item("total", links.len())?;
    result.set_item("entities", entities.len())?;
    result.set_item("by_kind", kinds)?;
    result.set_item("by_entity_kind", roles)?;
    result.set_item("top_hosts", top)?;
    result.set_item("top_host_link_ids", first)?;
    Ok(result)
}

#[pyfunction]
pub fn saved_sources<'py>(records: Db<'_, 'py>, limit: usize) -> PyResult<Rows<'py>> {
    let invalid = || PyValueError::new_err("errors.customMetadata.invalidSavedConfig");
    let list = records.cast::<PyList>().map_err(|_| invalid())?;
    if list.len() > limit {
        return Err(invalid());
    }
    let out = PyList::empty(records.py());
    for item in list.iter() {
        let fields = item.cast::<PyDict>().map_err(|_| invalid())?;
        if let Some(id) = fields.get_item("id")?
            && let Ok(value) = id.extract::<String>()
            && sql::source_id(&value)
        {
            out.append(item)?;
        }
    }
    Ok(out)
}
