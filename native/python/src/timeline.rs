use peach_picture::timeline::{self, Rect, bif, vtt};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::path::PathBuf;

#[pyfunction]
pub fn bif_index(py: Python<'_>, root: PathBuf, name: PathBuf) -> Option<Vec<bif::Frame>> {
    py.detach(move || bif::index(&root, &name).ok())
}

#[pyfunction]
pub fn bif_jpeg(
    py: Python<'_>,
    root: PathBuf,
    name: PathBuf,
    count: usize,
    number: usize,
    frame: bif::Frame,
) -> Option<Vec<u8>> {
    py.detach(move || bif::jpeg(&root, &name, count, number, frame).ok())
}

#[pyfunction]
pub fn preview_index(
    py: Python<'_>,
    root: PathBuf,
    name: PathBuf,
    limit: usize,
) -> PyResult<String> {
    Ok(py.detach(move || timeline::text(&root, &name, limit))?)
}

#[pyfunction]
pub fn preview_vtt(py: Python<'_>, text: String) -> Option<Vec<vtt::Cue>> {
    py.detach(move || vtt::parse(&text))
}

#[pyfunction]
pub fn preview_size(py: Python<'_>, root: PathBuf, name: PathBuf) -> PyResult<(u32, u32)> {
    Ok(py.detach(move || timeline::dimensions(&root, &name))?)
}

#[pyfunction]
pub fn preview_jpeg(
    py: Python<'_>,
    root: PathBuf,
    name: PathBuf,
    area: Option<Rect>,
) -> PyResult<Vec<u8>> {
    Ok(py.detach(move || timeline::jpeg(&root, &name, area))?)
}

#[pyfunction]
pub fn preview_grid(
    start: f64,
    end: f64,
    interval: f64,
    columns: u32,
    rows: u32,
    width: u32,
    height: u32,
) -> PyResult<Vec<(f64, f64, Rect)>> {
    timeline::grid(start, end, interval, (columns, rows, width, height))
        .ok_or_else(|| PyValueError::new_err("invalid preview grid"))
}

#[pyfunction]
pub fn preview_manifest(
    py: Python<'_>,
    kind: String,
    root: PathBuf,
    path: PathBuf,
    duration: f64,
) -> Option<(Vec<vtt::Cue>, bool)> {
    py.detach(move || match kind.as_str() {
        "hls" => timeline::hls::read(&root, &path).map(|rows| (rows, false)),
        "dash" => timeline::dash::read(&root, &path).map(|rows| (rows, false)),
        "jellyfin" => timeline::jellyfin::read(&root, &path, duration),
        _ => None,
    })
}
