use super::*;

#[test]
fn a_decision_only_routes_known_actions_and_restores_human_deferrals() {
    for (category, effect) in [
        ("creator_tags", Action::Creator),
        ("metadata_fields", Action::Metadata),
        ("performer_avatars", Action::Portrait),
        ("studio_logos", Action::Logo),
        ("fc2_markings", Action::Record),
    ] {
        assert_eq!(action(category, "first", "approved"), Ok(effect));
        for state in ["skipped", "rejected"] {
            assert_eq!(action(category, "first", state), Ok(Action::Record));
            assert!(restorable(state, "manual"));
            assert!(!restorable(state, r#"{"auto_applied":true}"#));
        }
        assert_eq!(action(category, "first", "restore"), Ok(Action::Restore));
        assert!(action(category, "", "approved").is_err());
        assert!(action(category, "first", "pending").is_err());
    }
    assert!(action("unknown", "first", "approved").is_err());
    assert!(!restorable("approved", "human"));
    assert_eq!(
        queue("rejected", r#"{"auto_rejected":1}"#),
        Some(Queue::Ignored)
    );
    assert_eq!(queue("rejected", r#"{"auto_rejected":true}"#), None);
    assert_eq!(queue("skipped", "later"), Some(Queue::Later));
    assert_eq!(queue("pending", ""), Some(Queue::Pending));
    assert_eq!(queue("approved", ""), None);
}

#[test]
fn creator_scope_rejects_an_empty_library_and_never_widens_an_explicit_selection() {
    assert_eq!(creator_scope(vec![], vec![], 500), Err(ScopeError::Empty));
    assert_eq!(
        creator_scope(vec![2, 1], vec![], 1),
        Err(ScopeError::TooMany(2))
    );
    assert_eq!(creator_scope(vec![2, 1], vec![1, 2, 1], 1), Ok(vec![1, 2]));
    assert_eq!(
        creator_scope(vec![2, 1], vec![1, 99], 500),
        Err(ScopeError::Outside)
    );
    let mut seed = 0x50524348_u32;
    for _ in 0..2048 {
        let mut draw = || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            i64::from(seed >> 27)
        };
        let available: Vec<_> = (0..24).map(|_| draw()).collect();
        let selected: Vec<_> = (0..draw() % 7).map(|_| draw()).collect();
        let mut expected = if selected.is_empty() {
            available.clone()
        } else {
            selected.clone()
        };
        expected.sort_unstable();
        expected.dedup();
        let result = creator_scope(available.clone(), selected, 500);
        if expected.iter().all(|id| available.contains(id)) {
            assert_eq!(result, Ok(expected));
        } else {
            assert_eq!(result, Err(ScopeError::Outside));
        }
    }
}

#[test]
fn only_new_evidence_reopens_an_automatic_rejection() {
    let rejected = r#"{"candidate_keys":["a","b"],"auto_rejected":true}"#;
    let mut entries = vec![("b".to_owned(), false)];
    assert_eq!(evidence("rejected", rejected, &entries), Evidence::Current);
    entries.push(("c".into(), true));
    assert_eq!(evidence("rejected", rejected, &entries), Evidence::Reopen);
    for state in ["skipped", "rejected"] {
        assert_eq!(evidence(state, "manual", &entries), Evidence::Current);
    }
    assert_eq!(
        evidence("approved", r#"{"candidate_key":"b"}"#, &entries),
        Evidence::Reopen
    );
    let receipt = r#"{"candidate_key":"a","reviewed_candidate_keys":["a","b","c"]}"#;
    assert_eq!(evidence("approved", receipt, &entries), Evidence::Current);
    let old = r#"{"candidate_key":"old","refreshed_candidate_key":"b"}"#;
    assert_eq!(
        evidence("approved", old, &entries[..1]),
        Evidence::CheckPriority
    );
    assert_eq!(
        evidence("approved", r#"{"candidate_key":"a"}"#, &entries[..1]),
        Evidence::Reopen
    );
}

#[test]
fn first_evidence_in_a_batch_wins_even_with_repeated_keys_and_missing_columns() {
    let (kept, dropped) = candidates(vec![
        "x".into(),
        "".into(),
        "y".into(),
        "x".into(),
        "".into(),
    ]);
    assert_eq!(kept, [0, 2]);
    assert_eq!(dropped, 2);
    let mut seed = 0xbacc_2026_u32;
    for _ in 0..512 {
        let mut keys = Vec::new();
        for _ in 0..120 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            keys.push(if seed.is_multiple_of(11) {
                String::new()
            } else {
                (seed % 31).to_string()
            });
        }
        let expected: Vec<_> = keys
            .iter()
            .enumerate()
            .filter(|(i, key)| !key.is_empty() && !keys[..*i].contains(key))
            .map(|(i, _)| i)
            .collect();
        let dropped = keys.iter().filter(|s| s.is_empty()).count();
        assert_eq!(candidates(keys), (expected, dropped));
    }
}
