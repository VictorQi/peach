#![forbid(unsafe_code)]

//! Local diagnostic decisions. Paths, private addresses and transports stay with the host.
use std::collections::{BTreeSet, HashSet};

#[derive(Debug, PartialEq, Eq)]
pub enum ExportAction {
    Start,
    Cancel,
    Keep,
    Publish,
    Download,
    Reject,
}

/// The caller checks identity under the same lock that commits the action.
pub fn export(status: &str, event: &str, current: bool) -> ExportAction {
    use ExportAction::*;
    match (event, status) {
        ("start", "idle" | "complete" | "cancelled" | "failed") => Start,
        ("cancel", "running") if current => Cancel,
        ("cancel", "cancelling" | "cancelled" | "failed" | "complete") if current => Keep,
        ("publish", "running") if current => Publish,
        ("download", "complete") if current => Download,
        _ => Reject,
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Delivery {
    Backup,
    Private,
    Publish,
    Reject,
}

pub fn delivery(reply: &str, backup: bool, public: bool, unchanged: bool) -> Delivery {
    match reply {
        "failed" if backup && unchanged => Delivery::Backup,
        "accepted" if public && unchanged => Delivery::Publish,
        "accepted" => Delivery::Private,
        _ => Delivery::Reject,
    }
}

pub fn access(local: bool, loopback: bool, authenticated: bool) -> &'static str {
    if loopback || authenticated {
        "logs"
    } else if local {
        "health"
    } else {
        "deny"
    }
}

pub fn public_images(count: usize, selected: &[usize], publish: bool) -> bool {
    let mut seen = HashSet::new();
    selected.is_empty()
        || (publish
            && selected.len() <= count
            && selected.iter().all(|&i| i < count && seen.insert(i)))
}

pub fn codes(values: Vec<String>, limit: usize) -> Option<Vec<String>> {
    let mut codes = Vec::new();
    for code in values {
        if !(2..=64).contains(&code.len())
            || !code.as_bytes()[0].is_ascii_alphanumeric()
            || !code
                .bytes()
                .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || matches!(c, b'_' | b'-'))
        {
            return None;
        }
        if !codes.contains(&code) {
            if codes.len() == limit {
                return None;
            }
            codes.push(code);
        }
    }
    Some(codes)
}

pub fn edit_ignored(existing: Vec<i64>, selection: Vec<i64>, ignore: bool) -> Vec<i64> {
    let mut ids: BTreeSet<_> = existing.into_iter().collect();
    for id in selection {
        if ignore {
            ids.insert(id);
        } else {
            ids.remove(&id);
        }
    }
    ids.into_iter().collect()
}

pub fn group(items: Vec<i64>, ignored: Vec<i64>, show_ignored: bool) -> (Vec<i64>, usize) {
    let ids: HashSet<_> = ignored.into_iter().collect();
    let mut count = 0;
    let visible = items
        .into_iter()
        .filter(|id| {
            let hidden = ids.contains(id);
            count += usize::from(hidden);
            hidden == show_ignored
        })
        .collect();
    (visible, count)
}

pub fn severity(statuses: &[String]) -> &'static str {
    let mut result = "ok";
    for status in statuses {
        match status.as_str() {
            "failed" => return "failed",
            "warning" | "unknown" => result = "warning",
            _ => {}
        }
    }
    result
}

pub fn retain(
    status: &str,
    elapsed_ms: i64,
    threshold: i64,
    requested: bool,
    stages: &[String],
    mount_issue: bool,
) -> bool {
    requested
        || mount_issue
        || matches!(status, "failed" | "interrupted")
        || (matches!(status, "completed" | "capturing") && elapsed_ms >= threshold)
        || stages
            .iter()
            .any(|stage| matches!(stage.as_str(), "failed" | "unavailable"))
}

pub fn fits(offset: u64, size: u64, limit: u64) -> bool {
    offset.checked_add(size).is_some_and(|end| end <= limit)
}

#[derive(Debug, PartialEq, Eq)]
pub enum ClientRecord {
    Context,
    Timing,
    Playback,
    Fault,
}

pub fn client_record(kind: &str, playback: bool) -> ClientRecord {
    match kind {
        "performance" => ClientRecord::Timing,
        "context" => ClientRecord::Context,
        _ if playback => ClientRecord::Playback,
        _ => ClientRecord::Fault,
    }
}

pub fn valid_timing(phase: &str, elapsed_ms: f64) -> bool {
    matches!(
        phase,
        "page-load" | "page-data" | "playback-plan" | "playback-start" | "playback-buffer"
    ) && (1000.0..=600000.0).contains(&elapsed_ms)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn client_context_and_media_timing_are_never_general_error_reports() {
        for playback in [true, false] {
            assert_eq!(client_record("performance", playback), ClientRecord::Timing);
            assert_eq!(client_record("context", playback), ClientRecord::Context);
        }
        assert_eq!(client_record("error", true), ClientRecord::Playback);
        assert_eq!(client_record("error", false), ClientRecord::Fault);
        for phase in [
            "page-load",
            "page-data",
            "playback-plan",
            "playback-start",
            "playback-buffer",
        ] {
            for elapsed in [-1., 999.9, 1000., 600000., 600001., f64::NAN, f64::INFINITY] {
                assert_eq!(
                    valid_timing(phase, elapsed),
                    (1000.0..=600000.0).contains(&elapsed)
                );
            }
        }
        assert!(!valid_timing("private", 1234.));
    }

    #[test]
    fn late_events_cannot_republish_a_cancelled_or_superseded_export() {
        use ExportAction::*;
        for status in [
            "idle",
            "running",
            "cancelling",
            "cancelled",
            "failed",
            "complete",
            "unexpected",
        ] {
            assert_eq!(export(status, "cancel", false), Reject);
            assert_eq!(export(status, "download", false), Reject);
            assert_eq!(export(status, "publish", false), Reject);
            assert_eq!(
                export(status, "publish", true) == Publish,
                status == "running"
            );
            assert_eq!(
                export(status, "download", true) == Download,
                status == "complete"
            );
            assert_eq!(
                export(status, "start", true) == Start,
                matches!(status, "idle" | "complete" | "cancelled" | "failed")
            );
        }
        assert_eq!(export("running", "cancel", true), Cancel);
        for status in ["cancelling", "cancelled", "failed", "complete"] {
            assert_eq!(export(status, "cancel", true), Keep);
        }
    }

    #[test]
    fn no_second_delivery_when_the_first_is_uncertain_or_permission_was_revoked() {
        for reply in ["unknown", "timeout", ""] {
            assert_eq!(delivery(reply, true, true, true), Delivery::Reject);
        }
        assert_eq!(delivery("failed", true, false, true), Delivery::Backup);
        assert_eq!(delivery("failed", true, true, false), Delivery::Reject);
        assert_eq!(delivery("accepted", true, true, false), Delivery::Private);
        assert_eq!(delivery("accepted", true, true, true), Delivery::Publish);
        assert_eq!(delivery("accepted", true, false, true), Delivery::Private);
        assert_eq!(access(false, false, false), "deny");
        assert_eq!(access(true, false, false), "health");
        assert_eq!(access(true, true, false), "logs");
        assert_eq!(access(false, false, true), "logs");
        assert!(public_images(3, &[2, 0], true));
        assert!(!public_images(3, &[2, 2], true));
        assert!(!public_images(1, &[1], true));
        assert!(!public_images(1, &[0], false));
    }

    #[test]
    fn selections_are_ordered_deduplicated_bounded_and_never_paths() {
        assert_eq!(
            codes(vec!["AB".into(), "BB-2".into(), "AB".into()], 2).unwrap(),
            ["AB", "BB-2"]
        );
        assert_eq!(codes(vec!["AB".into(), "BC".into()], 1), None);
        for bad in ["./X", "X/Y", "_UNC", "A", "", "A\\B", "A:B", "A\0B"] {
            assert_eq!(codes(vec![bad.into()], 1), None);
        }
        for n in 0..128 {
            let code = "A".repeat(n);
            assert_eq!(codes(vec![code], 1).is_some(), (2..=64).contains(&n));
        }
    }

    #[test]
    fn ignored_rows_match_a_reference_set_after_repeated_edits() {
        let mut ignored = Vec::new();
        let mut reference = [false; 31];
        let mut seed = 98417_u32;
        for i in 0..600 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let index = seed as usize % reference.len();
            let id = index as i64 + 1;
            let ignore = i % 3 != 0;
            reference[index] = ignore;
            ignored = edit_ignored(ignored, vec![id, id], ignore);
            for show in [true, false] {
                let (visible, count) = group((1..=31).collect(), ignored.clone(), show);
                assert_eq!(count, reference.iter().filter(|&&b| b).count());
                let expected: Vec<i64> = (1..=31)
                    .filter(|&n| reference[n as usize - 1] == show)
                    .collect();
                assert_eq!(visible, expected);
            }
        }
    }

    #[test]
    fn startup_retention_and_status_follow_the_strongest_evidence() {
        assert!(!retain("completed", 29999, 30000, false, &[], false));
        assert!(retain("completed", 30000, 30000, false, &[], false));
        assert!(retain(
            "completed",
            10,
            30000,
            false,
            &["unavailable".into()],
            false
        ));
        assert!(retain("interrupted", 0, 30000, false, &[], false));
        assert!(retain("capturing", 5, 30000, false, &[], true));
        assert_eq!(severity(&["ok".into(), "unknown".into()]), "warning");
        assert_eq!(severity(&["warning".into(), "failed".into()]), "failed");
        assert_eq!(severity(&[]), "ok");
        assert!(fits(999, 1, 1000));
        assert!(!fits(u64::MAX, 1, u64::MAX));
    }
}
