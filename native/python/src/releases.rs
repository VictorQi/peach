use peach_catalog::releases::{self, Candidate, Facet, Filters, Order, Sort};
use pyo3::{exceptions::PyValueError, prelude::*};

type SortRow = (String, i64, Option<String>, Option<f64>);
type Choice = (String, Option<(bool, Vec<String>)>);
type FilterRow = (
    bool,
    String,
    String,
    Vec<String>,
    Option<String>,
    Vec<String>,
);
type Mask = (bool, bool, bool, bool);

#[pyfunction]
pub fn release_compilation(text: &str, cast: &str, excerpt: bool) -> Option<&'static str> {
    releases::compilation(text, cast, excerpt)
}

#[pyfunction]
pub fn release_unique(py: Python<'_>, rows: Vec<(String, String, i64)>) -> Vec<usize> {
    py.detach(move || releases::unique(&rows))
}

#[pyfunction]
pub fn release_order(
    py: Python<'_>,
    rows: Vec<SortRow>,
    field: &str,
    descending: bool,
) -> PyResult<Vec<usize>> {
    let sort = match field {
        "release_date" => Sort::Release,
        "code" => Sort::Code,
        "taste" | "duration" | "source_score" => Sort::Score,
        "random" => Sort::Shuffle,
        _ => return Err(PyValueError::new_err("unknown release order")),
    };
    Ok(py.detach(move || {
        let items = rows
            .into_iter()
            .map(|(day, id, text, value)| Order {
                day,
                id,
                text,
                value,
            })
            .collect::<Vec<_>>();
        releases::order(&items, sort, descending)
    }))
}

#[pyfunction]
pub fn release_matches(
    py: Python<'_>,
    rows: Vec<FilterRow>,
    query: String,
    code: String,
    choices: (Choice, Choice, Choice),
) -> Vec<Mask> {
    py.detach(move || {
        let facet = |(key, choice)| Facet::new(key, choice);
        let filters = Filters {
            query,
            code,
            performer: facet(choices.0),
            studio: facet(choices.1),
            tag: facet(choices.2),
        };
        rows.into_iter()
            .map(|(in_range, text, code, people, studio, tags)| {
                filters.matches(&Candidate {
                    in_range,
                    text,
                    code,
                    people,
                    studio,
                    tags,
                })
            })
            .collect()
    })
}

#[pyfunction]
pub fn release_unread(rows: Vec<(String, bool)>) -> Vec<String> {
    releases::unread(rows)
}

#[pyfunction]
pub fn discovery_codes(keys: Vec<String>, limit: usize) -> Vec<String> {
    releases::codes(keys, limit)
}

#[pyfunction]
pub fn discovery_pending(rows: Vec<(bool, f64, bool)>, now: f64, refresh: bool) -> Vec<usize> {
    rows.into_iter()
        .enumerate()
        .filter_map(|(i, (done, retry, fresh))| {
            releases::pending(done, retry, now, refresh, fresh).then_some(i)
        })
        .collect()
}

#[pyfunction]
pub fn discovery_state(present: bool, complete: bool, fresh: bool, failed: bool) -> &'static str {
    releases::metadata_state(present, complete, fresh, failed)
}

#[pyfunction]
pub fn discovery_active(id: &str, status: &str, requested: Option<&str>) -> bool {
    releases::active(id, requested, status)
}
