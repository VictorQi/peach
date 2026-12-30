use peach_catalog::post;
use pyo3::{exceptions::PyValueError, prelude::*};
type Database<'a, 'py> = &'a Bound<'py, PyAny>;

#[pyfunction]
pub fn post_media_key(identity: &str) -> String {
    post::media_key(identity)
}

#[pyfunction]
pub fn post_media_hidden(keys: Vec<String>, hidden: Vec<String>) -> Vec<bool> {
    post::media_order(&keys, &hidden)
}

#[pyfunction]
pub fn post_set_hidden(
    db: Database<'_, '_>,
    id: i64,
    current: Vec<String>,
    key: &str,
    hidden: bool,
) -> PyResult<Vec<String>> {
    let values = post::visibility(current, key, hidden);
    let encoded = if values.is_empty() {
        None
    } else {
        let options = pyo3::types::PyDict::new(db.py());
        options.set_item("ensure_ascii", false)?;
        Some(
            db.py()
                .import("json")?
                .call_method("dumps", (values.clone(),), Some(&options))?
                .extract::<String>()?,
        )
    };
    db.call_method1("execute", (post::HIDE, (encoded, id)))?;
    Ok(values)
}

#[pyfunction]
pub fn post_dimensions(
    db: Database<'_, '_>,
    id: i64,
    width: u16,
    height: u16,
    index: Option<i64>,
) -> PyResult<bool> {
    let Some((x, y, slot)) = post::dimensions(index) else {
        return Ok(false);
    };
    if width == 0 || height == 0 {
        return Ok(false);
    }
    let cursor = db.call_method1(
        "execute",
        (post::DIMENSIONS, (x, width, y, height, id, slot)),
    )?;
    Ok(cursor.getattr("rowcount")?.extract::<i64>()? > 0)
}

#[pyfunction]
pub fn post_play(db: Database<'_, '_>, id: i64, stamp: f64, status: String) -> PyResult<String> {
    db.call_method1("execute", (post::PLAY, (id, stamp)))?;
    if status == "new" {
        db.call_method1("execute", (post::SEEN, (id,)))?;
        return Ok("seen".into());
    }
    Ok(status)
}

#[pyfunction]
pub fn post_activity<'py>(
    db: Database<'_, 'py>,
    id: i64,
    stamp: f64,
    position: f64,
    duration: f64,
    delta: f64,
    ended: bool,
) -> PyResult<Bound<'py, PyAny>> {
    let (seconds, reached) = post::activity(position, duration, delta, ended)
        .ok_or_else(|| PyValueError::new_err("invalid progress"))?;
    db.call_method1("execute", (post::ACTIVITY, (id, seconds, reached, stamp)))?;
    db.call_method1("execute", (post::PROGRESS, (id,)))?
        .call_method0("fetchone")
}
#[pyfunction]
pub fn post_cover(
    py: Python<'_>,
    program: std::path::PathBuf,
    path: std::path::PathBuf,
    identity: super::FileIdentity,
    seconds: u64,
) -> PyResult<Vec<u8>> {
    use peach_playback::job::{Request, Source, Worker};
    use pyo3::exceptions::PyOSError;
    let input = Source {
        program,
        path,
        stamp: super::file_stamp(identity),
    };
    let job = Worker::new(Request::Still { input, seconds });
    let (status, bytes, _) = py
        .detach(move || job.run())
        .ok_or_else(|| PyOSError::new_err("cover job already consumed"))??;
    if status != 0 || !bytes.starts_with(&[0xff, 0xd8, 0xff]) || !bytes.ends_with(&[0xff, 0xd9]) {
        return Err(PyOSError::new_err("no non-black video frame"));
    }
    Ok(bytes)
}
