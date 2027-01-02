//! 托盘服务归属、重试、启动项与定时更新。系统句柄由宿主持有。
#![forbid(unsafe_code)]

#[derive(Debug, PartialEq)]
pub enum Service {
    Leave,
    Probe,
    Launch,
    Retry,
}

pub fn service(exiting: bool, alive: bool, healthy: Option<bool>, unready: bool) -> Service {
    if exiting || alive {
        return Service::Leave;
    }
    match healthy {
        None => Service::Probe,
        Some(true) => Service::Leave,
        Some(false) if unready => Service::Retry,
        Some(false) => Service::Launch,
    }
}

pub fn backoff(streak: u32, base: f64, limit: f64) -> f64 {
    if streak < 2 {
        return 0.0;
    }
    (base * 2.0_f64.powi((streak - 2).min(1023) as i32)).min(limit)
}

pub fn startup(
    enabled: bool,
    silent: bool,
    desktop: bool,
) -> (&'static str, &'static str, &'static str) {
    let action = |selected| if selected { "write" } else { "remove" };
    (
        action(enabled),
        if silent { "--silent" } else { "--show" },
        action(desktop),
    )
}

pub fn settings(mode: &str, hours: u16) -> Option<&'static str> {
    if !matches!(mode, "off" | "check" | "download") {
        return Some("errors.automaticUpdates.chooseMode");
    }
    if !matches!(hours, 6 | 24 | 168) {
        return Some("errors.automaticUpdates.chooseInterval");
    }
    None
}

pub fn remaining(hours: u16, last: f64, now: f64) -> f64 {
    let interval = f64::from(hours) * 3600.0;
    if (0.0..interval).contains(&(now - last)) {
        last + interval - now
    } else {
        0.0
    }
}

pub fn download(mode: &str, supported: bool, available: bool, stopped: bool) -> bool {
    !stopped && mode == "download" && supported && available
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exit_and_live_children_do_not_probe_or_launch() {
        assert_eq!(service(true, false, Some(false), true), Service::Leave);
        assert_eq!(service(false, true, None, false), Service::Leave);
        assert_eq!(service(false, false, None, false), Service::Probe);
        assert_eq!(service(false, false, Some(true), false), Service::Leave);
        assert_eq!(service(false, false, Some(false), true), Service::Retry);
        assert_eq!(service(false, false, Some(false), false), Service::Launch);
        for (streak, delay) in [(1, 0.0), (2, 5.0), (3, 10.0), (u32::MAX, 300.0)] {
            assert_eq!(backoff(streak, 5.0, 300.0), delay);
        }
    }

    #[test]
    fn launch_options_and_update_choices_are_independent() {
        assert_eq!(startup(true, true, false), ("write", "--silent", "remove"));
        assert_eq!(startup(false, false, true), ("remove", "--show", "write"));
        assert!(settings("download", 168).is_none());
        assert!(settings("download", 5).is_some());
        assert!(settings("invalid", 24).is_some());
        assert_eq!(remaining(6, 10.0, 11.0), 21599.0);
        assert_eq!(remaining(6, 10.0, 9.0), 0.0);
        assert_eq!(remaining(6, 10.0, 21610.0), 0.0);
        assert!(download("download", true, true, false));
        assert!(!download("download", true, true, true));
        assert!(!download("check", true, true, false));
        assert!(!download("download", false, true, false));
    }
}
