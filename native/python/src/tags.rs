use peach_edit::tags::{self, Filter, OnlineTag, Tag};
use pyo3::{exceptions::PyValueError, prelude::*};
use std::collections::BTreeMap;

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

#[pyfunction]
pub fn edit_tag_page(py: Python<'_>, rows: Vec<Row>, filter: Sort) -> tags::Page {
    py.detach(move || {
        let (state, query, category, cloud, order, offset, limit) = filter;
        let rows: Vec<_> = rows
            .into_iter()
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
            .collect();
        tags::page(
            &rows,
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
    })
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
