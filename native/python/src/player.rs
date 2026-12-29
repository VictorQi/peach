use peach_playback::{
    grant,
    player::{self, Endpoint, Launch, Progress},
};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};
use std::path::PathBuf;

#[pyfunction]
pub fn external_issue(key: &[u8], id: i64, origin: &str, now: u64) -> PyResult<String> {
    grant::issue(key, id, origin, now).ok_or_else(|| PyValueError::new_err("invalid clock"))
}

#[pyfunction]
pub fn external_valid(key: &[u8], id: i64, origin: &str, ticket: &str, now: f64) -> bool {
    grant::valid(key, id, origin, ticket, now)
}

#[pyfunction]
pub fn player_file(path: PathBuf) -> bool {
    player::supported(&path)
}

#[pyfunction]
pub fn player_command(
    key: &str,
    mac: bool,
    program: Option<&str>,
    pipe: Option<&str>,
    vlc: Option<(u16, &str)>,
) -> PyResult<(&'static str, Vec<String>)> {
    let endpoint = match (pipe, vlc) {
        (None, None) => Endpoint::None,
        (Some(address), None) => Endpoint::Pipe(address),
        (None, Some((port, password))) => Endpoint::Loopback(port, password),
        _ => return Err(PyValueError::new_err("conflicting player endpoints")),
    };
    match player::command(key, program, mac, endpoint) {
        Some(Launch::Association) => Ok(("association", vec![])),
        Some(Launch::Open(command)) => Ok(("open", command)),
        Some(Launch::Process(command)) => Ok(("process", command)),
        Some(Launch::Track(command)) => Ok(("track", command)),
        None => Err(PyValueError::new_err("invalid player")),
    }
}

#[pyfunction]
pub fn reveal_target(py: Python<'_>, target: PathBuf, roots: Vec<PathBuf>) -> Option<PathBuf> {
    py.detach(move || peach_read::reader::reveal_target(&target, &roots))
}

type VlcSnapshot = (Option<f64>, Option<f64>, bool, bool);

#[pyfunction]
pub fn vlc_snapshot(data: &[u8], filename: &str) -> PyResult<VlcSnapshot> {
    let snapshot = peach_playback::ipc::vlc(data, filename)
        .ok_or_else(|| PyValueError::new_err("invalid player status"))?;
    Ok((
        snapshot.position,
        snapshot.duration,
        snapshot.paused,
        snapshot.finished,
    ))
}

#[pyfunction]
pub fn mpv_reply(py: Python<'_>, line: &[u8], request: u64) -> PyResult<(bool, bool, Py<PyAny>)> {
    use peach_playback::ipc::Property;
    use pyo3::IntoPyObjectExt;
    let reply = peach_playback::ipc::mpv(line, request)
        .ok_or_else(|| PyValueError::new_err("invalid player reply"))?;
    let value = match reply.data {
        Some(Property::Flag(flag)) => flag.into_py_any(py)?,
        Some(Property::Number(number)) => number.into_py_any(py)?,
        None => py.None(),
    };
    Ok((reply.eof, reply.matched, value))
}

#[pyclass(module = "_peach_native")]
pub struct PlayerProgress(Progress);

#[pymethods]
impl PlayerProgress {
    #[new]
    fn new(id: i64) -> Self {
        Self(Progress::new(id))
    }

    #[getter]
    fn first(&self) -> bool {
        self.0.first()
    }

    fn observe(
        &mut self,
        position: Option<f64>,
        duration: Option<f64>,
        paused: bool,
        eof: bool,
        finished: bool,
    ) -> bool {
        self.0.observe(position, duration, paused, eof, finished)
    }

    fn finish(&mut self, eof: bool) {
        self.0.finish(eof)
    }

    fn acknowledge(&mut self) {
        self.0.acknowledge()
    }

    fn body<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyDict>>> {
        let Some(report) = self.0.report() else {
            return Ok(None);
        };
        let body = PyDict::new(py);
        body.set_item("id", report.asset)?;
        body.set_item("duration", report.duration)?;
        body.set_item("position", report.position)?;
        body.set_item("delta", report.seconds)?;
        body.set_item("seeks", report.seeks)?;
        body.set_item("ended", report.ended)?;
        Ok(Some(body))
    }
}
