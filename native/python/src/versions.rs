use peach_catalog::{
    clusters,
    parts::{self, File},
    versions::{self, LabelPart, Signature},
};
use pyo3::prelude::*;

type Item = (i64, String, String, String, f64, i64, String, i64, i64);
type Group = (Vec<usize>, Signature, bool, f64, i128);

fn files(items: Vec<Item>) -> Vec<File> {
    items
        .into_iter()
        .map(
            |(id, name, code, stem, seconds, size, edition, width, height)| File {
                id,
                name,
                code,
                stem,
                seconds,
                size,
                edition,
                width,
                height,
            },
        )
        .collect()
}

#[pyfunction]
pub fn part_marker(name: &str) -> String {
    parts::marker(name)
}
#[pyfunction]
pub fn collection_label(code: &str, name: &str) -> String {
    parts::collection_label(code, name)
}
#[pyfunction]
pub fn strip_part_tail(names: Vec<String>) -> Vec<String> {
    parts::strip_tail(&names.iter().map(String::as_str).collect::<Vec<_>>())
}
#[pyfunction]
pub fn resolution_label(name: &str, width: i64, height: i64) -> String {
    versions::resolution(name, width, height)
}

#[pyfunction]
pub fn ordered_parts(py: Python<'_>, items: Vec<Item>) -> Vec<usize> {
    py.detach(move || {
        let indices: Vec<_> = (0..items.len()).collect();
        parts::ordered(&files(items), &indices)
    })
}
#[pyfunction]
pub fn duration_clusters(py: Python<'_>, items: Vec<Item>) -> Vec<Vec<usize>> {
    py.detach(move || {
        let indices: Vec<_> = (0..items.len()).collect();
        clusters::clusters(&files(items), &indices)
    })
}
#[pyfunction]
pub fn partition_versions(py: Python<'_>, items: Vec<Item>) -> Vec<Group> {
    py.detach(move || {
        versions::partition(&files(items))
            .into_iter()
            .map(|v| (v.items, v.signature, v.multipart, v.duration, v.size))
            .collect()
    })
}

#[pyfunction]
pub fn foldable_versions(
    signatures: Vec<Signature>,
    forms: Vec<bool>,
    durations: Vec<f64>,
) -> &'static str {
    match versions::foldable(&signatures, &forms, &durations) {
        versions::Fold::Separate => "separate",
        versions::Fold::Edition => "edition",
        versions::Fold::VerifyNames => "verify",
    }
}
#[pyfunction]
pub fn version_label_parts(signatures: Vec<Signature>, forms: Vec<bool>) -> Vec<Vec<LabelPart>> {
    versions::labels(&signatures, &forms)
}
