use peach_scrape::release::{self, Avbase, Dmm, Selection};
use pyo3::prelude::*;

type Match = (&'static str, Option<usize>, Vec<usize>);
type Parts = (String, String, String, String);

#[pyfunction]
pub fn release_filename(stem: &str) -> Option<String> {
    release::filename(stem)
}

#[pyfunction]
pub fn release_product(code: &str, original: &str) -> String {
    release::product(code, original)
}

#[pyfunction]
pub fn release_fc2(code: &str) -> Option<String> {
    release::fc2(code).map(str::to_owned)
}

#[pyfunction]
pub fn release_content(code: &str, cid: &str) -> Option<bool> {
    release::content(code, cid)
}

#[pyfunction]
pub fn release_dmm(code: &str) -> Option<Parts> {
    let parts = Dmm::new(code)?;
    Some((
        parts.prefix.to_owned(),
        parts.label.to_ascii_uppercase(),
        format!("{}{}", parts.number, parts.suffix.to_ascii_uppercase()),
        parts.guess(),
    ))
}

#[pyfunction]
pub fn release_cids(py: Python<'_>, code: String, cids: Vec<String>) -> Vec<usize> {
    py.detach(move || {
        Dmm::new(&code)
            .map(|p| p.candidates(&cids))
            .unwrap_or_default()
    })
}

#[pyfunction]
pub fn release_alias(code: &str) -> Option<String> {
    Avbase::new(code, false).map(|key| key.alias().to_owned())
}

#[pyfunction]
pub fn release_avbase(
    py: Python<'_>,
    code: String,
    equivalent: bool,
    works: Vec<(String, Vec<String>)>,
) -> Option<Match> {
    py.detach(move || {
        let edition = Avbase::new(&code, equivalent)?;
        Some(match edition.select(&works) {
            Selection::Found(row, indices) => ("found", Some(row), indices),
            Selection::Absent => ("absent", None, vec![]),
            Selection::Mismatch => ("mismatch", None, vec![]),
            Selection::Ambiguous => ("ambiguous", None, vec![]),
        })
    })
}
