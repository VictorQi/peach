use super::*;

fn ids(input: &[(&str, &[i64])]) -> Vec<(String, Vec<i64>)> {
    input
        .iter()
        .map(|(s, v)| ((*s).into(), v.to_vec()))
        .collect()
}

#[test]
fn directory_state_distinguishes_errors_from_absence_and_preserves_duplicate_rows() {
    let expected = ids(&[("a", &[1, 2]), ("b", &[3]), ("c", &[4, 5])]);
    let files = Directory::Entries(vec![
        ("a".into(), Entry::Unreadable),
        ("c".into(), Entry::Directory),
    ]);
    assert_eq!(compare(expected.clone(), files), (vec![3, 4, 5], 2));
    assert_eq!(
        compare(expected.clone(), Directory::Missing),
        (vec![1, 2, 3, 4, 5], 0)
    );
    assert_eq!(compare(expected, Directory::Unavailable), (vec![], 5));
}

#[test]
fn decisions_require_the_current_unapplied_scan_and_never_export_storage_checkpoints() {
    assert!(valid("one", "one", "complete", false));
    assert!(!valid("", "", "complete", false));
    assert!(!valid("one", "two", "complete", false));
    assert!(!valid("one", "one", "complete", true));
    for state in ["waiting", "running", "failed", "cancelled", "unknown"] {
        assert!(!valid("one", "one", state, false));
    }
    for name in [
        "apply_checkpoint",
        "cache_checkpoint",
        "scan_checkpoint",
        "apply_receipt",
        "apply_scan_id",
    ] {
        assert!(!public_field(name));
    }
    assert!(public_field("blocked_count"));
}

#[test]
fn resuming_batches_never_replays_a_confirmed_id() {
    let mut seed = 0x10ca1_u32;
    for _ in 0..2048 {
        let mut next = || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            i64::from(seed >> 26)
        };
        let items: Vec<i64> = (0..75).map(|_| next()).collect();
        let processed: Vec<_> = (0..next()).map(|_| next()).collect();
        let mut expected = vec![];
        for &id in &items {
            if !processed.contains(&id) && !expected.contains(&id) {
                expected.push(id);
            }
        }
        assert_eq!(pending(items.clone(), processed), expected);
        let (purge, kept, empty, unreadable) =
            summary(items.clone(), expected.clone(), vec![(2, 5), (7, 6)]);
        assert_eq!((empty, unreadable), (9, 11));
        assert_eq!(kept, expected.len());
        assert_eq!(
            purge.len() + kept,
            items.iter().collect::<std::collections::HashSet<_>>().len()
        );
        assert!(purge.iter().all(|n| !expected.contains(n)));
    }
}
