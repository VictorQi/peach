//! 首次设置和设备管理。宿主只传入来源判定和记录状态，签名、密码和设备标识留在原存储。
#![forbid(unsafe_code)]

use std::cmp::Reverse;

pub fn setup(configured: bool, docker: bool, local: bool, host_allowed: bool) -> &'static str {
    match (configured, docker, local, host_allowed) {
        (true, ..) => "configured",
        (_, true, false, _) => "private",
        (_, false, false, _) => "loopback",
        (_, false, _, false) => "host",
        _ => "allow",
    }
}

pub fn login(legacy: bool, docker: bool, local: bool) -> &'static str {
    match (legacy, docker, local) {
        (false, _, _) => "password",
        (_, false, _) => "legacy",
        (_, _, true) => "setup",
        _ => "denied",
    }
}

/// 旧格式只用于读取已保存的选择，首次设置必须明确给出同意范围版本。
pub fn consent(version: u32, legacy: bool, current: u32) -> bool {
    if legacy {
        current == 5 && matches!(version, 5 | 6)
    } else {
        version == current
    }
}

pub fn lifetime(days: u32) -> Option<u32> {
    match days {
        0 => Some(43_200),
        1..=365 => Some(days * 86_400),
        _ => None,
    }
}

/// 签名与策略代次已由宿主核实。仅旧版设备允许补登记。
pub fn session(legacy: bool, revoked: bool, record: Option<(bool, bool)>) -> &'static str {
    match (revoked, record) {
        (true, _) | (_, Some((false, _))) => "deny",
        (_, Some((true, true))) => "touch",
        (_, Some((true, false))) => "keep",
        (_, None) if legacy => "register",
        _ => "deny",
    }
}

/// 输入是是否有效、是否为当前设备和最近活动时间。时间相同的设备沿用登记次序。
pub fn sessions(rows: &[(bool, bool, i64)]) -> Vec<usize> {
    let mut visible: Vec<_> = (0..rows.len()).filter(|&i| rows[i].0).collect();
    visible.sort_by_key(|&i| (!rows[i].1, Reverse(rows[i].2)));
    visible
}

/// 只有明确选择全部其他设备时才批量撤销。单选只接受一条匹配记录。
pub fn revoke(others: bool, rows: &[(bool, bool)]) -> Vec<usize> {
    let selected: Vec<_> = rows
        .iter()
        .enumerate()
        .filter_map(|(index, &(current, matched))| {
            (!current && (others || matched)).then_some(index)
        })
        .collect();
    if !others && selected.len() != 1 {
        Vec::new()
    } else {
        selected
    }
}

pub fn tutorial(
    mut read: Vec<String>,
    mut skipped: Vec<String>,
    step: String,
    skip: bool,
) -> Option<(Vec<String>, Vec<String>)> {
    if read.len() + skipped.len() >= 200 && !read.contains(&step) && !skipped.contains(&step) {
        return None;
    }
    read.retain(|item| item != &step);
    skipped.retain(|item| item != &step);
    if skip {
        skipped.push(step);
    } else {
        read.push(step);
    }
    Some((read, skipped))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn configured_devices_never_enter_setup() {
        for docker in [true, false] {
            assert_eq!(setup(true, docker, true, true), "configured");
            assert_ne!(setup(false, docker, false, true), "allow");
        }
        assert_eq!(setup(false, false, true, false), "host");
        assert_eq!(login(true, true, false), "denied");
        assert_eq!(login(true, true, true), "setup");
        assert_eq!(login(false, true, true), "password");
    }

    #[test]
    fn legacy_sharing_cannot_authorize_a_new_scope() {
        assert!(consent(6, true, 5));
        assert!(!consent(6, false, 5));
        assert!(!consent(6, true, 6));
        assert!(consent(6, false, 6));
    }

    #[test]
    fn remembering_a_browser_keeps_the_original_time_limits() {
        assert_eq!(lifetime(0), Some(43200));
        assert_eq!(lifetime(365), Some(31536000));
        assert_eq!(lifetime(366), None);
    }

    #[test]
    fn only_active_devices_are_visible_and_current_device_stays_first() {
        let rows = [
            (true, false, 13),
            (false, false, 15),
            (true, true, 1),
            (true, false, 13),
        ];
        assert_eq!(sessions(&rows), [2, 0, 3]);
        assert_eq!(session(false, false, None), "deny");
        assert_eq!(session(true, false, None), "register");
        assert_eq!(session(true, true, None), "deny");
        assert_eq!(session(false, false, Some((false, true))), "deny");
    }

    #[test]
    fn selection_excludes_the_current_browser() {
        let rows = [(true, true), (false, true), (false, false)];
        assert_eq!(revoke(false, &rows), [1]);
        assert_eq!(revoke(true, &rows), [1, 2]);
        assert!(revoke(false, &[(false, true); 2]).is_empty());
    }

    #[test]
    fn changing_a_step_at_capacity_does_not_discard_progress() {
        let read: Vec<_> = (0..200).map(|n| n.to_string()).collect();
        assert!(tutorial(read.clone(), vec![], "extra".into(), true).is_none());
        let (read, skipped) = tutorial(read, vec![], "2".into(), true).unwrap();
        assert_eq!(read.len(), 199);
        assert_eq!(skipped, ["2"]);
    }
}
