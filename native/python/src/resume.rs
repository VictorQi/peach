use peach_playback::{
    history::{self, Heartbeat, Progress},
    memory::Patch,
};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};

#[pyclass(frozen, module = "_peach_native")]
pub struct MemoryPatch(Patch);

#[pymethods]
impl MemoryPatch {
    #[new]
    fn new(py: Python<'_>, data: String, now: u64) -> PyResult<Self> {
        py.detach(move || Patch::parse(&data, now))
            .map(Self)
            .map_err(PyValueError::new_err)
    }

    #[getter]
    fn track(&self) -> Option<(&str, &str)> {
        self.0
            .track
            .as_ref()
            .map(|t| (t.key.as_str(), t.text.as_str()))
    }

    fn apply(
        &self,
        py: Python<'_>,
        current: String,
        filename: Option<String>,
    ) -> PyResult<Option<String>> {
        py.detach(move || self.0.apply(&current, filename.as_deref()))
            .map_err(PyValueError::new_err)
    }
}

#[pyfunction]
pub fn play_start(connection: &Bound<'_, PyAny>, id: i64, now: f64) -> PyResult<i64> {
    connection
        .call_method1("execute", (history::START, (now, id)))?
        .getattr("rowcount")?
        .extract()
}

#[pyfunction]
pub fn playback_event<'py>(
    connection: &Bound<'py, PyAny>,
    id: i64,
    now: f64,
    event: (f64, f64, f64, bool, i64),
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let row = connection
        .call_method1("execute", (history::PREVIOUS, (id,)))?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Ok(None);
    }
    let previous = Progress {
        seconds: row
            .get_item(0)?
            .extract::<Option<f64>>()?
            .unwrap_or_default(),
        maximum: row
            .get_item(1)?
            .extract::<Option<f64>>()?
            .unwrap_or_default(),
        seeks: row
            .get_item(2)?
            .extract::<Option<i64>>()?
            .unwrap_or_default(),
    };
    let (position, duration, delta, ended, seeks) = event;
    let next = previous
        .advance(Heartbeat {
            position,
            duration,
            delta,
            ended,
            seeks,
        })
        .ok_or_else(|| PyValueError::new_err("invalid playback progress"))?;
    let Progress {
        seconds,
        maximum,
        seeks,
    } = next.progress;
    connection.call_method1(
        "execute",
        (
            history::SAVE,
            (seconds, next.ratio, maximum, seeks, now, id),
        ),
    )?;
    let reply = PyDict::new(connection.py());
    reply.set_item("ok", true)?;
    reply.set_item("play_seconds", seconds)?;
    reply.set_item("leave_ratio", next.ratio)?;
    reply.set_item("max_reached", maximum)?;
    reply.set_item("seek_count", seeks)?;
    reply.set_item("real_ratio", next.real)?;
    Ok(Some(reply))
}

// The two projections belong to the existing catalog and follow store.
// Neither contains values supplied by the request.
#[pyfunction]
pub fn recent_playback<'py>(
    connection: &Bound<'py, PyAny>,
    region: &str,
    posts: &str,
) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyAny>)> {
    let (videos, online) = history::recent(region, posts);
    let rows = |sql| {
        connection
            .call_method1("execute", (sql,))?
            .call_method0("fetchall")
    };
    Ok((rows(videos)?, rows(online)?))
}
