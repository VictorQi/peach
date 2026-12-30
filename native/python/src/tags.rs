use peach_edit::tags::{self, Filter, OnlineTag, Tag};
use pyo3::{exceptions::PyValueError, prelude::*};
use std::collections::BTreeMap;

#[pyfunction]
pub fn follow_item_labels(
    added: Vec<(String, String)>,
    removed: Vec<(String, String)>,
    key: &str,
    name: String,
    action: &str,
) -> PyResult<(Vec<String>, Vec<String>)> {
    tags::item_labels(added, removed, key, name, action).map_err(PyValueError::new_err)
}

type Row = (
    String,
    String,
    String,
    String,
    String,
    i64,
    bool,
    bool,
    Vec<String>,
);
type Sort = (String, String, String, bool, String, usize, usize);

#[pyclass(frozen, module = "_peach_native")]
pub struct FollowRoster(Vec<Tag>);

#[pyfunction]
pub fn follow_roster(py: Python<'_>, rows: Vec<Row>) -> FollowRoster {
    py.detach(move || FollowRoster(prepare(rows)))
}

fn prepare(rows: Vec<Row>) -> Vec<Tag> {
    rows.into_iter()
        .map(
            |(name, folded, key, id, category, uses, hidden, blocked, aliases)| Tag {
                name,
                folded,
                key,
                id,
                category,
                uses,
                hidden,
                blocked,
                aliases,
            },
        )
        .collect()
}

fn page(rows: &[Tag], filter: Sort) -> tags::Page {
    let (state, query, category, cloud, order, offset, limit) = filter;
    tags::page(
        rows,
        Filter {
            state: &state,
            query: &query,
            category: &category,
            cloud,
            order: &order,
            offset,
            limit,
        },
    )
}

#[pyfunction]
pub fn edit_tag_page(
    py: Python<'_>,
    rows: &Bound<'_, PyAny>,
    filter: Sort,
) -> PyResult<tags::Page> {
    if let Ok(roster) = rows.cast::<FollowRoster>() {
        let saved = &roster.get().0;
        return Ok(py.detach(move || page(saved, filter)));
    }
    let rows = rows.extract::<Vec<Row>>()?;
    Ok(py.detach(move || page(&prepare(rows), filter)))
}

#[pyfunction]
pub fn edit_tag_merges(
    py: Python<'_>,
    groups: Vec<Vec<i64>>,
    ranks: BTreeMap<i64, (bool, i64)>,
    target: Option<i64>,
) -> PyResult<Vec<(i64, i64)>> {
    py.detach(move || tags::merges(groups, ranks, target))
        .ok_or_else(|| PyValueError::new_err("errors.tagManagement.mergeSelection"))
}

#[pyfunction]
pub fn edit_online_tags(
    py: Python<'_>,
    target: OnlineTag,
    others: Vec<OnlineTag>,
) -> (Vec<String>, Vec<String>, Vec<String>) {
    py.detach(move || tags::merge_online(target, others))
}

#[pyfunction]
pub fn edit_sources(
    ids: Vec<String>,
    chosen: &str,
    deleting: bool,
    limit: usize,
) -> PyResult<usize> {
    tags::source_index(&ids, chosen, deleting, limit).map_err(PyValueError::new_err)
}
