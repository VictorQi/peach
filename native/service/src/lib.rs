//! 监听、就绪与请求分派。网络选项只接收模式，代理地址和凭据留在本机配置层。
#![forbid(unsafe_code)]

use std::collections::{HashMap, HashSet};
use std::io;
use std::net::{Ipv4Addr, TcpListener};

/// 使用调用方给出的地址和端口。绑定失败时不改用其他端口或网卡。
pub fn bind(host: &str, port: u16) -> io::Result<TcpListener> {
    let address = host
        .parse::<Ipv4Addr>()
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, e))?;
    TcpListener::bind((address, port))
}

pub fn ready(
    configured: bool,
    docker: bool,
    web: bool,
    database: bool,
    current: bool,
    background: Option<bool>,
) -> (bool, bool) {
    let setup = docker && !configured;
    let ready = setup || (configured && web && database && current && background.unwrap_or(true));
    (ready, setup)
}

pub fn gated(path: &str, open: bool, media: bool) -> bool {
    !open && (media || path.starts_with("/api/"))
}

#[derive(Debug, PartialEq)]
pub struct Dispatch {
    pub require_local: bool,
    pub blocked: bool,
    pub mirror: bool,
}

/// 本机限制先于只读判断，允许采用 POST 的只读查询，复核页从写入端镜像读取。
pub fn route(
    path: &str,
    write: bool,
    require_local: bool,
    read_only: bool,
    query: bool,
) -> Dispatch {
    Dispatch {
        require_local,
        blocked: write && read_only && !query,
        mirror: !write && read_only && path == "/api/review",
    }
}

/// 顺序同时表达显隐。只有没有一项可用时才恢复默认项。
pub fn order(
    raw: Vec<String>,
    aliases: &HashMap<String, String>,
    allowed: &HashSet<String>,
    defaults: Vec<String>,
) -> Vec<String> {
    let mut seen = HashSet::new();
    let mut visible = Vec::new();
    for original in raw {
        let name = aliases.get(&original).cloned().unwrap_or(original);
        if allowed.contains(&name) && seen.insert(name.clone()) {
            visible.push(name);
        }
    }
    if visible.is_empty() {
        defaults
    } else {
        visible
    }
}

pub fn proxy(mode: &str, website: Option<&str>) -> Option<&'static str> {
    if !matches!(mode, "environment" | "direct" | "proxy") {
        return Some("errors.peachProxy.modeRequired");
    }
    if !matches!(website, None | Some("environment" | "direct" | "peach")) {
        return Some("errors.peachProxy.websiteModeRequired");
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn startup_needs_a_current_database_unless_waiting_for_container_setup() {
        assert_eq!(ready(false, true, true, false, false, None), (true, true));
        assert_eq!(ready(false, false, true, true, true, None), (false, false));
        assert_eq!(ready(true, false, true, true, true, None), (true, false));
        assert!(!ready(true, false, true, true, false, Some(true)).0);
        assert!(!ready(true, false, true, true, true, Some(false)).0);
        assert!(gated("/api/settings", false, false));
        assert!(!gated("/healthz", true, false));
        assert!(gated("/stream", false, true));
    }

    #[test]
    fn read_only_queries_do_not_open_the_writer() {
        assert!(route("/api/settings", true, false, true, false).blocked);
        assert!(route("/api/review", false, false, true, false).mirror);
        assert!(!route("/api/query", true, false, true, true).blocked);
        assert!(route("/api/media-processing", false, true, true, false).require_local);
    }

    #[test]
    fn website_mode_is_independent_from_the_main_connection() {
        assert_eq!(proxy("environment", Some("peach")), None);
        assert!(proxy("peach", None).is_some());
        assert!(proxy("environment", Some("proxy")).is_some());
    }

    #[test]
    fn aliases_collapse_before_deduplication() {
        let aliases = HashMap::from([("old".into(), "new".into())]);
        let allowed = HashSet::from(["new".into(), "other".into()]);
        let raw = ["old", "other", "new", "unknown"]
            .map(String::from)
            .to_vec();
        assert_eq!(order(raw, &aliases, &allowed, vec![]), ["new", "other"]);
    }
}
