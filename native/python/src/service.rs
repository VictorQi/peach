use std::collections::{HashMap, HashSet};

use peach_service as service;
use pyo3::prelude::*;

/// Python 构造套接字成功后才移交句柄。装配失败时 Rust 仍负责关闭监听。
#[pyfunction]
pub fn service_bind(py: Python<'_>, host: &str, port: u16) -> PyResult<Py<PyAny>> {
    #[cfg(unix)]
    use std::os::fd::{AsRawFd, IntoRawFd};
    #[cfg(windows)]
    use std::os::windows::io::{AsRawSocket, IntoRawSocket};

    let socket = py.import("socket")?;
    let listener = service::bind(host, port)?;
    #[cfg(unix)]
    let handle = listener.as_raw_fd();
    #[cfg(windows)]
    let handle = listener.as_raw_socket();
    let wrapped = socket.getattr("socket")?.call1((
        socket.getattr("AF_INET")?,
        socket.getattr("SOCK_STREAM")?,
        0,
        handle,
    ))?;
    #[cfg(unix)]
    let _ = listener.into_raw_fd();
    #[cfg(windows)]
    let _ = listener.into_raw_socket();
    Ok(wrapped.unbind())
}

#[pyfunction]
pub fn service_ready(
    configured: bool,
    docker: bool,
    web: bool,
    database: bool,
    current: bool,
    background: Option<bool>,
) -> (bool, bool) {
    service::ready(configured, docker, web, database, current, background)
}

#[pyfunction]
pub fn service_gated(path: &str, open: bool, media: bool) -> bool {
    service::gated(path, open, media)
}

#[pyfunction]
pub fn service_route(
    path: &str,
    write: bool,
    local: bool,
    read_only: bool,
    query: bool,
) -> (bool, bool, bool) {
    let command = service::route(path, write, local, read_only, query);
    (command.require_local, command.blocked, command.mirror)
}

#[pyfunction]
pub fn service_order(
    raw: Vec<String>,
    aliases: HashMap<String, String>,
    allowed: HashSet<String>,
    defaults: Vec<String>,
) -> Vec<String> {
    service::order(raw, &aliases, &allowed, defaults)
}

#[pyfunction]
pub fn service_proxy(mode: &str, website: Option<&str>) -> Option<&'static str> {
    service::proxy(mode, website)
}
