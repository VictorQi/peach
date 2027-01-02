//! 任务恢复与定时器。文件通知只提交时刻和探测结果，路径及持久化由原队列管理。
#![forbid(unsafe_code)]

/// 账本已结束时只收齐恢复标记。普通任务由原控制器在暂停状态下接回，馆藏任务等待主动继续。
pub fn recovery(status: Option<&str>, command: &str, library: bool) -> &'static str {
    match status {
        Some("succeeded") => "complete",
        Some("failed") => "failed",
        Some("cancelled") => "cancelled",
        _ if command == "cancel" => "cancel",
        _ if library && command == "pause" => "pause",
        _ => "resume",
    }
}

pub fn next(saved_seconds: Option<f64>, interval_seconds: f64) -> f64 {
    saved_seconds.unwrap_or(interval_seconds).max(0.0)
}

pub fn fire(current: bool, started: bool, enabled: bool, running: bool) -> bool {
    current && started && enabled && !running
}

/// 保持入队顺序，到期但已超时的文件无需再访问。
pub fn due(items: &[(f64, f64)], now: f64, timeout: f64) -> Vec<(usize, bool)> {
    items
        .iter()
        .enumerate()
        .filter_map(|(index, &(due, first))| (due <= now).then_some((index, now - first > timeout)))
        .collect()
}

pub fn probe(previous: Option<u64>, current: Option<u64>, unavailable: bool) -> &'static str {
    match current {
        _ if unavailable => "retry",
        None => "missing",
        Some(_) if previous == current => "ingest",
        _ => "settle",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn terminal_jobs_never_start_again() {
        for state in ["cancelled", "succeeded", "failed"] {
            assert_ne!(recovery(Some(state), "resume", false), "resume");
        }
        assert_eq!(recovery(Some("pending"), "cancel", false), "cancel");
        assert_eq!(recovery(None, "pause", true), "pause");
        assert_eq!(recovery(None, "pause", false), "resume");
    }

    #[test]
    fn missed_ticks_coalesce_and_a_stale_callback_cannot_start() {
        assert_eq!(next(Some(-3600.0), 120.0), 0.0);
        assert_eq!(next(None, 120.0), 120.0);
        assert_eq!(next(Some(30.0), 120.0), 30.0);
        assert!(!fire(false, true, true, false));
        assert!(!fire(true, true, true, true));
        assert!(fire(true, true, true, false));
    }

    #[test]
    fn a_probe_failure_is_distinct_from_an_absent_file() {
        assert_eq!(
            due(&[(3.0, 1.0), (4.0, 1.0), (2.0, 0.0)], 3.0, 2.0),
            [(0, false), (2, true)]
        );
        assert_eq!(probe(Some(10), None, true), "retry");
        assert_eq!(probe(Some(10), None, false), "missing");
        assert_eq!(probe(None, Some(10), false), "settle");
        assert_eq!(probe(Some(10), Some(10), false), "ingest");
    }
}
