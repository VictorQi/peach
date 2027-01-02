//! 命令行入口、扫描范围、处理回执。命令名来自现有解析器，命令参数留在宿主。
#![forbid(unsafe_code)]

use std::collections::HashSet;

pub fn entry(first: &str, commands: &HashSet<String>) -> bool {
    matches!(first, "-h" | "--help") || commands.contains(first)
}

pub fn scan(configured: bool, explicit: bool, known: bool) -> &'static str {
    match (configured, explicit, known) {
        (_, true, _) => "root",
        (true, _, _) => "configured",
        (_, _, true) => "source",
        _ => "unknown",
    }
}

pub fn process(initialized: bool, configured: bool) -> &'static str {
    match (initialized, configured) {
        (false, _) => "missing",
        (true, true) => "exclusive",
        _ => "run",
    }
}

pub fn progress(total: bool, scanning: bool, status: &str) -> (&'static str, bool) {
    let display = match (total, scanning) {
        (true, _) => "progress",
        (false, true) => "discovered",
        _ => "stage",
    };
    (
        display,
        matches!(status, "complete" | "failed" | "cancelled"),
    )
}

/// 未跑完的任务仍可声明已完成部分的后继，用户取消时则一并停止。
pub fn outcome(status: &str) -> (&'static str, u8) {
    match status {
        "complete" => ("succeeded", 0),
        "cancelled" => ("cancelled", 130),
        _ => ("failed", 1),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_parser_is_the_command_registry() {
        let names = HashSet::from(["new-command".to_string()]);
        assert!(entry("new-command", &names));
        assert!(entry("--help", &names));
        assert!(!entry("--tray", &names));
    }

    #[test]
    fn explicit_roots_take_precedence_and_configured_processing_is_exclusive() {
        assert_eq!(scan(true, true, false), "root");
        assert_eq!(scan(true, false, false), "configured");
        assert_eq!(scan(false, false, false), "unknown");
        assert_eq!(process(true, true), "exclusive");
        assert_eq!(process(false, true), "missing");
    }

    #[test]
    fn cancellation_has_a_distinct_exit_status_and_final_progress() {
        assert_eq!(outcome("cancelled"), ("cancelled", 130));
        assert_eq!(outcome("complete"), ("succeeded", 0));
        assert_eq!(outcome("partial"), ("failed", 1));
        assert_eq!(progress(false, true, "running"), ("discovered", false));
        assert_eq!(progress(true, true, "cancelled"), ("progress", true));
    }
}
