use super::*;

#[test]
fn bounded_retry_times_do_not_expire_a_manual_pause_or_cancellation() {
    assert_eq!(retry_at(1, 100.0, 600, 86400, 5), Some(700.0));
    assert_eq!(retry_at(5, 100.0, 600, 86400, 5), Some(9700.0));
    assert_eq!(retry_at(5, 100.0, 600, 1000, 5), Some(1100.0));
    assert_eq!(retry_at(u32::MAX, 100.0, 600, 86400, 5), None);
    for status in [
        "queued",
        "done",
        "cancelled",
        "failed",
        "deferred",
        "pending",
    ] {
        assert!(!settled(status, false, None, 60.0));
        for at in [None, Some(58.), Some(60.), Some(61.)] {
            let expected = match status {
                "done" | "cancelled" | "queued" => true,
                "failed" | "deferred" => at.is_none_or(|v| v > 60.),
                _ => false,
            };
            assert_eq!(settled(status, true, at, 60.0), expected);
        }
    }
}

#[test]
fn review_and_deferred_counts_do_not_replace_a_running_family_or_a_stopped_dispatcher() {
    for flags in 0..512u32 {
        let progress = Work {
            active: flags & 1 != 0,
            failed: flags & 2 != 0,
            waiting: flags & 4 != 0,
            review: flags & 8 != 0,
        };
        let scope = Scope {
            enabled: flags & 16 != 0,
            started: flags & 32 != 0,
            complete: flags & 64 != 0,
            local: flags & 128 != 0,
            blocked: flags & 256 != 0,
        };
        let (visible, background) = scope.summary(progress);
        if scope.blocked {
            assert_eq!((visible, background), (Status::Failed, Status::Failed));
        } else if !scope.enabled && !scope.complete && !progress.failed {
            assert_eq!(
                visible,
                if scope.started || progress.active {
                    Status::Paused
                } else {
                    Status::Idle
                }
            );
        } else {
            assert_eq!(visible, background);
        }
        if progress.active && !scope.blocked {
            assert_eq!(background, Status::Running);
        }
        assert_eq!(
            needs_scope(scope.started, scope.complete, progress.active),
            !scope.started || scope.complete && !progress.active
        );
    }
}

#[test]
fn only_current_filename_owned_fields_can_be_written_once() {
    let requests = vec![
        (1, "old".into(), "new".into()),
        (2, "before".into(), "after".into()),
        (3, "stale".into(), "late".into()),
        (4, "gone".into(), "new".into()),
        (1, "old".into(), "new".into()),
    ];
    let current = [
        (1, ("old".into(), true, "new.mp4".into())),
        (2, ("before".into(), false, "after.mp4".into())),
        (3, ("manual".into(), true, "late.mp4".into())),
    ]
    .into();
    assert_eq!(
        approved_codes(requests, &current),
        vec![(1, "new".into(), "new.mp4".into())]
    );
}
