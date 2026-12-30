use peach_jobs::targets;
use pyo3::prelude::*;

#[pyfunction]
pub fn channel_directory(value: &str, local: bool) -> Option<String> {
    targets::directory(value, local)
}

#[pyfunction]
pub fn channel_hours(value: &str, maximum: u32) -> Option<u32> {
    match targets::wait(value, maximum) {
        Ok(n) => Some(n),
        Err(targets::WaitError::Number) => None,
        Err(targets::WaitError::Range) => Some(0),
    }
}

#[pyfunction]
pub fn channel_preferences(values: Vec<Option<String>>, order: Vec<String>) -> Vec<usize> {
    targets::preference_positions(&values, &order)
}
