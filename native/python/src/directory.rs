use peach_catalog::directory::{self, Choices, Counts, Entry, Query, Ranges, Relation, Rule};
use pyo3::{exceptions::PyValueError, prelude::*, pybacked::PyBackedBytes};

type Row = (
    String,
    String,
    bool,
    String,
    String,
    Option<u64>,
    Option<f64>,
    Option<f64>,
    Option<f64>,
    Option<i128>,
);
type Options = (String, bool, String, usize, usize);
type Listing = (Vec<usize>, usize, usize, Counts, Counts);

#[pyfunction]
pub fn directory_page(
    py: Python<'_>,
    rows: Vec<Row>,
    options: Options,
    choices: Choices,
    ranges: Ranges,
) -> PyResult<Listing> {
    let (sort, descending, focus, offset, limit) = options;
    if !(1..=500).contains(&limit) {
        return Err(PyValueError::new_err("invalid page size"));
    }
    Ok(py.detach(move || {
        let entries = rows
            .into_iter()
            .map(
                |(
                    name,
                    folded,
                    folder,
                    kind,
                    resolution,
                    size,
                    modified,
                    created,
                    duration,
                    pixels,
                )| Entry {
                    name,
                    folded,
                    folder,
                    kind,
                    resolution,
                    size,
                    modified,
                    created,
                    duration,
                    pixels,
                },
            )
            .collect::<Vec<_>>();
        let page = Query {
            sort,
            descending,
            focus,
            offset,
            limit,
            choices,
            ranges,
        }
        .page(&entries);
        (
            page.indices,
            page.total,
            page.offset,
            page.types,
            page.resolutions,
        )
    }))
}

#[pyfunction]
pub fn directory_rule(rules: Vec<Rule>, location: &str, parent: Vec<String>) -> Option<usize> {
    directory::effective(&rules, location, &parent)
}

#[pyfunction]
pub fn directory_conflict(
    kind: &str,
    name: &str,
    source: &str,
    field: &str,
    owner: &str,
    removed: bool,
    relations: Vec<Relation>,
) -> &'static str {
    directory::conflict(kind, name, source, field, owner, removed, &relations)
}

#[pyfunction]
pub fn directory_plan(
    py: Python<'_>,
    payload: PyBackedBytes,
    previous: Vec<i64>,
    blocked: Vec<bool>,
) -> (String, usize, usize, Vec<usize>) {
    py.detach(move || directory::plan(&payload, previous, &blocked))
}

#[pyfunction]
pub fn directory_parts(value: &str, folded: &str, trash: &str) -> Option<Vec<String>> {
    directory::parts(value, folded, trash)
        .map(|parts| parts.into_iter().map(str::to_owned).collect())
}

#[pyfunction]
pub fn directory_changes(
    py: Python<'_>,
    action: &str,
    destination: String,
    rows: Vec<directory::Before>,
    previous: std::collections::HashMap<String, directory::Status>,
) -> PyResult<Vec<directory::Change>> {
    use directory::Operation;
    let operation = match action {
        "move" | "rename" => Operation::Move,
        "trash" => Operation::Trash,
        "restore" => Operation::Restore(previous),
        _ => return Err(PyValueError::new_err("invalid operation")),
    };
    py.detach(move || operation.changes(&destination, rows))
        .ok_or_else(|| PyValueError::new_err("invalid subpath"))
}
