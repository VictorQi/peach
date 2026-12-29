use peach_scrape::{self as policy, Budget, Cover, Redirect};
use pyo3::{exceptions::PyValueError, prelude::*};
type Shape = (u32, u32, bool, bool, bool);
type Sample = (i64, String, String);

fn refs(values: &[String]) -> Vec<&str> {
    values.iter().map(String::as_str).collect()
}

#[pyfunction]
pub fn source_ranks(
    name: &str,
    tier: i32,
    order: Vec<String>,
    priority: Vec<String>,
    prefer: bool,
) -> (i32, usize, i32) {
    policy::ranks(name, tier, &refs(&order), &refs(&priority), prefer)
}

#[pyfunction]
pub fn source_order(py: Python<'_>, rows: Vec<(i32, f64, String)>) -> Vec<usize> {
    py.detach(|| policy::source_order(&rows))
}

#[pyfunction]
pub fn source_plan(
    chain: Vec<String>,
    makers: Vec<String>,
    claimed: Vec<String>,
    onepondo: bool,
    groups: Vec<(String, Vec<String>)>,
) -> (Vec<String>, Vec<String>) {
    let parts: Vec<_> = groups.iter().map(|(k, v)| (k.as_str(), refs(v))).collect();
    policy::plan(
        &refs(&chain),
        &refs(&makers),
        &refs(&claimed),
        onepondo,
        &parts,
    )
}

#[pyfunction]
pub fn source_budget(used: (u64, u64), limits: (u64, u64), left: Option<f64>) -> &'static str {
    match policy::budget(used.0, used.1, limits, left) {
        Budget::Ready => "",
        Budget::Requests => "requests",
        Budget::Seconds => "seconds",
        Budget::Bytes => "bytes",
    }
}

#[pyfunction]
pub fn source_cooldown(
    now: f64,
    blocks: u32,
    first: u64,
    cap: u64,
    retry: Option<f64>,
) -> (f64, u32) {
    policy::cooldown(now, blocks, first, cap, retry)
}

#[pyfunction]
pub fn source_redirect(
    https: bool,
    allowed: bool,
    cross: bool,
    status: u16,
    headers: Vec<String>,
) -> PyResult<(Vec<usize>, bool)> {
    match policy::redirect(https, allowed, cross, status, &refs(&headers)) {
        Redirect::Reject(key) => Err(PyValueError::new_err(key)),
        Redirect::Follow { strip, get } => Ok((strip, get)),
    }
}

#[pyfunction]
pub fn source_retries(rows: Vec<(String, String, String)>) -> Vec<String> {
    policy::retries(rows)
}

#[pyfunction]
pub fn cover_improves(quality: i32, pixels: i64, prior: i32, area: i64) -> bool {
    policy::improves(quality, pixels, prior, area)
}

#[pyfunction]
pub fn cover_order(values: Vec<(i32, bool, i64)>) -> Vec<usize> {
    policy::cover_order(&values)
}

fn shape((width, height, preview, dvd, legible): Shape) -> Cover {
    Cover {
        width,
        height,
        preview,
        dvd,
        legible,
    }
}

#[pyfunction]
pub fn cover_preferred(new: Shape, old: Option<Shape>, panels: Option<bool>) -> bool {
    policy::preferred(shape(new), old.map(shape), panels)
}

#[pyfunction]
pub fn sample_candidate(
    code: &str,
    site: &str,
    url: &str,
    expected: Option<&str>,
) -> Option<(String, Option<String>)> {
    policy::gallery::candidate(code, site, url, expected)
}

#[pyfunction]
pub fn sample_original(url: &str) -> Option<String> {
    policy::original(url)
}

#[pyfunction]
pub fn sample_land(
    db: &Bound<'_, PyAny>,
    key: &str,
    site: &str,
    source: &str,
    now: &str,
    urls: &str,
) -> PyResult<i64> {
    db.call_method1("execute", (policy::LAND, (key, site, source, now, urls)))?
        .getattr("rowcount")?
        .extract()
}

#[pyfunction]
pub fn sample_rows(db: &Bound<'_, PyAny>, key: &str, limit: i64) -> PyResult<Vec<Sample>> {
    let mut records = Vec::new();
    for item in db
        .call_method1("execute", (policy::SAMPLES, (key, limit)))?
        .try_iter()?
    {
        let row = item?;
        records.push((
            row.get_item(0)?.extract()?,
            row.get_item(1)?.extract()?,
            row.get_item(2)?.extract()?,
        ));
    }
    Ok(records)
}

#[pyfunction]
pub fn sample_preview(py: Python<'_>, data: &[u8]) -> PyResult<Option<(u32, u32)>> {
    if data.len() > 8 * 1024 * 1024 {
        return Err(PyValueError::new_err("sampleTooLarge"));
    }
    if !(data.starts_with(b"\xff\xd8") || data.starts_with(b"\x89PNG")) {
        return Ok(None);
    }
    py.detach(|| peach_picture::inspect_avatar(data))
        .map(|(w, h, _)| (w, h))
        .map(Some)
        .ok_or_else(|| PyValueError::new_err("sampleInvalid"))
}

#[pyfunction]
pub fn source_public<'py>(
    py: Python<'py>,
    source: &str,
    direct: bool,
    cookie: bool,
    until: f64,
    key: Option<bool>,
) -> PyResult<Bound<'py, pyo3::types::PyDict>> {
    let state = policy::public_source(source, direct, cookie, key, until);
    let row = pyo3::types::PyDict::new(py);
    row.set_item("network", state.network)?;
    row.set_item("cookie_saved", state.cookie_saved)?;
    row.set_item("browser_login", state.browser_login)?;
    row.set_item("cooldown_until", state.until)?;
    if let Some(saved) = state.key_saved {
        row.set_item("accepts_api_key", true)?;
        row.set_item("api_key_saved", saved)?;
    }
    Ok(row)
}

#[pyfunction]
pub fn cover_member(db: &Bound<'_, PyAny>, code: &str) -> PyResult<bool> {
    Ok(!db
        .call_method1("execute", (policy::MEMBER, (code,)))?
        .call_method0("fetchone")?
        .is_none())
}

#[pyfunction]
pub fn cover_refresh(complete: bool, latest: f64, now: f64) -> bool {
    policy::refresh(complete, latest, now)
}
