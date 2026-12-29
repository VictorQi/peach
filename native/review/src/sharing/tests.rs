use super::*;

#[test]
fn previews_check_schema_and_expiry_and_opt_out_ignores_availability() {
    let preview = Preview {
        schema: 6,
        issued: Some((true, 610.0)),
    };
    assert!(preview.accepts(true, Some(6), 610.0));
    assert!(!preview.accepts(false, Some(6), 609.0));
    assert!(!preview.accepts(true, None, 609.0));
    assert!(!preview.accepts(true, Some(5), 609.0));
    assert!(!preview.accepts(true, Some(6), 610.0001));
    assert!(!preview.accepts(true, Some(6), f64::NAN));
    assert!(
        !Preview {
            schema: 6,
            issued: None
        }
        .accepts(true, Some(6), 0.0)
    );
    assert!(
        !Preview {
            schema: 6,
            issued: Some((false, 610.0))
        }
        .accepts(true, Some(6), 1.0)
    );
    for flags in 0..64u32 {
        let enabled = flags & 1 != 0;
        let usage = flags & 2 != 0;
        let available = flags & 4 != 0;
        let library = flags & 8 != 0;
        let stale = flags & 16 != 0;
        let metadata = flags & 32 != 0;
        let plan = changes(enabled, (usage, available), (library, stale), metadata);
        if enabled && !available {
            assert!(plan.is_none());
            continue;
        }
        let plan = plan.unwrap();
        assert_eq!(plan.contains(&Scope::Usage), enabled != usage);
        assert_eq!(
            plan.contains(&Scope::Library),
            enabled != library || !enabled && stale
        );
        assert_eq!(plan.contains(&Scope::Metadata), enabled != metadata);
    }
}

#[test]
fn reservations_do_not_reopen_a_spent_week_or_replace_a_newer_choice() {
    for status in [
        "",
        "queued",
        "accepted",
        "unknown",
        "failed",
        "blocked",
        "waiting-data",
    ] {
        for flags in 0..32u32 {
            let week = flags & 1 != 0;
            let attempted = flags & 2 != 0;
            let revision = flags & 4 != 0;
            let snapshot = flags & 8 != 0;
            let stopped = flags & 16 != 0;
            let attempt = Attempt {
                status,
                attempted,
                same_week: week,
            };
            assert_eq!(
                attempt.reserve(revision, stopped),
                revision && !stopped && !(week && (attempted || status == "queued"))
            );
            assert_eq!(
                attempt.send(revision, snapshot, stopped),
                revision && snapshot && !stopped && week && !attempted && status == "queued"
            );
            assert_eq!(
                delivery((revision, snapshot), status, "accepted", "network").is_some(),
                revision && snapshot && matches!(status, "queued" | "unknown")
            );
        }
    }
    assert_eq!(
        delivery((true, true), "queued", "failed", "raw error"),
        Some(("failed", "unknown"))
    );
    assert_eq!(
        delivery((true, true), "queued", "arbitrary", "network"),
        None
    );
    assert!(budget((5, 10), (5, 10)));
    assert!(!budget((6, 1), (5, 10)));
    assert!(!budget((4, 11), (5, 10)));
}

#[test]
fn a_private_alias_suppresses_the_whole_cast_even_across_editions() {
    let mut cast = Cast::default();
    for (code, person) in [
        ("b", Some("Z")),
        ("a", Some("Y")),
        ("c", None),
        ("b", Some("A")),
        ("a", None),
        ("a", Some("X")),
        ("c", Some("A")),
        ("b", Some("Z")),
    ] {
        cast.add(code, person.map(str::to_string));
    }
    assert_eq!(
        cast.finish(),
        vec![
            ("b".into(), Some(vec!["A".into(), "Z".into()])),
            ("a".into(), None),
            ("c".into(), None)
        ]
    );
    assert_eq!(
        totals([(true, true), (true, false), (false, false), (false, true)]),
        (1, 2, 1)
    );
}
