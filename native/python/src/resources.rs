use peach_catalog::resources::{self, Quality};
use pyo3::prelude::*;

type Input = (bool, usize, bool, i128, i128, i128, i128, String);

#[pyfunction]
pub fn resource_titles(title: &str) -> Vec<String> {
    resources::titles(title)
}

#[pyfunction]
pub fn resource_order(rows: Vec<Input>, limit: usize) -> Vec<usize> {
    let values: Vec<_> = rows
        .into_iter()
        .map(
            |(trailer, edition, preferred, resolution, seeders, promotions, size, key)| Quality {
                trailer,
                edition,
                preferred,
                resolution,
                seeders,
                promotions,
                size,
                key,
            },
        )
        .collect();
    resources::rank(&values, limit)
}
