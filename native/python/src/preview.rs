use peach_catalog::preview;
use pyo3::{prelude::*, pybacked::PyBackedBytes};

#[pyfunction]
pub fn preview_image(
    py: Python<'_>,
    body: PyBackedBytes,
    validator: String,
) -> Option<(&'static str, String, bool)> {
    py.detach(move || preview::image(&body, &validator))
}

#[pyfunction]
pub fn preview_ref(identity: &str) -> String {
    preview::preview_ref(identity)
}

#[pyfunction]
pub fn preview_source(code: &str, key: &str) -> Option<(String, String)> {
    preview::preview_source(code, key)
}

#[pyfunction]
pub fn preview_mp4(value: &str) -> bool {
    preview::mp4(value)
}

#[pyfunction]
pub fn preview_playlist_valid(py: Python<'_>, body: PyBackedBytes) -> bool {
    py.detach(move || preview::playlist(&body))
}
