use peach_jobs::{self as jobs, Command, Effect, Event, Intent, Phase, Recovery, Status, Update};
use pyo3::{exceptions::PyValueError, prelude::*};

fn invalid() -> PyErr {
    PyValueError::new_err("invalid task transition")
}

#[pyfunction]
pub fn task_transition(
    connection: &Bound<'_, PyAny>,
    action: &str,
    columns: Vec<String>,
    bindings: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let event = match action {
        "progress" => Event::Progress,
        "suspend" => Event::Suspend,
        "resume" => Event::Resume,
        other => Event::Finish(Status::parse(other).ok_or_else(invalid)?),
    };
    let sql = jobs::statement(event, &columns).ok_or_else(invalid)?;
    let cursor = connection.call_method1("execute", (sql, bindings))?;
    Ok(cursor.getattr("rowcount")?.extract::<usize>()? > 0)
}

#[pyfunction]
pub fn task_intent(receipts: Vec<(String, i128)>) -> Option<usize> {
    let events = receipts
        .into_iter()
        .map(|(name, t)| (Intent::parse(&name).unwrap_or(Intent::Resume), t))
        .collect::<Vec<_>>();
    jobs::winner(&events)
}

#[pyfunction]
pub fn task_command(current: &str, action: &str) -> PyResult<&'static str> {
    let event = match action {
        "pause" => Command::Pause,
        "resume" => Command::Resume,
        "cancel" => Command::Cancel,
        "set_speed" => Command::Speed,
        _ => return Err(invalid()),
    };
    Ok(
        match jobs::command(Intent::parse(current).ok_or_else(invalid)?, event) {
            Effect::Publish(_) => "publish",
            Effect::Speed => "speed",
            Effect::Unchanged => "unchanged",
            Effect::Reconcile => "reconcile",
            Effect::Reject => "reject",
        },
    )
}

#[pyfunction]
pub fn task_projection(action: &str, acknowledged: bool) -> (&'static str, Vec<&'static str>) {
    match jobs::phase(
        Intent::parse(action).unwrap_or(Intent::Resume),
        acknowledged,
    ) {
        Phase::Running => ("running", vec!["pause", "cancel", "set_speed"]),
        Phase::Pausing => ("pausing", vec!["resume", "cancel", "set_speed"]),
        Phase::Paused => ("paused", vec!["resume", "cancel", "set_speed"]),
        Phase::Cancelling => ("cancelling", vec![]),
    }
}

#[pyfunction]
pub fn task_queue(
    py: Python<'_>,
    keys: Vec<String>,
    depth: i64,
    max_depth: i64,
    limit: usize,
) -> (Vec<usize>, usize, usize, usize) {
    py.detach(move || jobs::queue(keys, depth, max_depth, limit))
}

#[pyfunction]
pub fn task_recovery(
    local: bool,
    alive: bool,
    expired: bool,
    waiting: bool,
    saved: bool,
) -> &'static str {
    match jobs::recover(local, alive, expired, waiting, saved) {
        Recovery::Keep => "keep",
        Recovery::Suspend => "suspend",
        Recovery::Interrupt => "interrupt",
    }
}

#[pyfunction]
pub fn task_updates(rows: Vec<Update>) -> Vec<Update> {
    jobs::updates(rows)
}

fn inserted(
    connection: &Bound<'_, PyAny>,
    sql: &str,
    values: &Bound<'_, PyAny>,
) -> PyResult<Option<i64>> {
    let row = connection
        .call_method1("execute", (sql, values))?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Ok(None);
    }
    row.get_item(0)?.extract().map(Some)
}

#[pyfunction]
pub fn task_insert(
    connection: &Bound<'_, PyAny>,
    values: &Bound<'_, PyAny>,
) -> PyResult<Option<i64>> {
    inserted(connection, jobs::OPEN, values)
}

#[pyfunction]
pub fn task_followup(
    connection: &Bound<'_, PyAny>,
    values: &Bound<'_, PyAny>,
) -> PyResult<Option<i64>> {
    inserted(connection, jobs::ENQUEUE, values)
}

#[pyfunction]
pub fn task_claim(connection: &Bound<'_, PyAny>, values: &Bound<'_, PyAny>) -> PyResult<bool> {
    let cursor = connection.call_method1("execute", (jobs::CLAIM, values))?;
    Ok(cursor.getattr("rowcount")?.extract::<usize>()? > 0)
}

#[pyfunction]
pub fn task_retry(attempt: usize, backoff: Vec<f64>, source: f64) -> Option<f64> {
    jobs::retry(attempt, &backoff, source)
}

#[pyfunction]
pub fn task_window(start: &str, end: &str, now: u16) -> Option<bool> {
    jobs::window(start, end, now)
}
