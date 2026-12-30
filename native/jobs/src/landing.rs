//! Decide whether a completed local task can be associated with a particular video.
use std::cmp::Reverse;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Outcome {
    Running,
    Done,
    Error,
    Mismatch,
}

pub fn status(
    hash: &str,
    expected: &str,
    state: &str,
    progress: f64,
    left: Option<i64>,
    size: Option<i64>,
) -> Outcome {
    if hash.is_empty() || !hash.eq_ignore_ascii_case(expected) {
        return Outcome::Mismatch;
    }
    match state {
        "error" | "missingFiles" => Outcome::Error,
        "uploading" | "stalledUP" | "pausedUP" | "queuedUP" | "forcedUP" | "stoppedUP" => {
            if progress != 1.0 || left.is_some_and(|n| n != 0) {
                Outcome::Running
            } else if size.is_some_and(|n| n <= 0) {
                Outcome::Mismatch
            } else {
                Outcome::Done
            }
        }
        _ => Outcome::Running,
    }
}

/// An identity of Some(false) means the published work and the file disagree.
/// A folder-level match can cover an untitled part, never a conflicting title.
pub type Video = (i64, Option<bool>, bool, f64, u64, u64);

pub fn choose(rows: &[Video], allow_untitled: bool) -> Option<i64> {
    rows.iter()
        .filter(|&&(id, identity, promo, _, _, _)| {
            id > 0 && (identity == Some(true) || identity.is_none() && allow_untitled && !promo)
        })
        .max_by(|a, b| {
            let duration = |raw: f64| {
                if raw.is_finite() && raw > 0.0 {
                    raw
                } else {
                    0.0
                }
            };
            (a.1, !a.2)
                .cmp(&(b.1, !b.2))
                .then_with(|| duration(a.3).total_cmp(&duration(b.3)))
                .then_with(|| (a.4, a.5, Reverse(a.0)).cmp(&(b.4, b.5, Reverse(b.0))))
        })
        .map(|row| row.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn completion_needs_the_requested_job_and_consistent_progress() {
        for phase in [
            "uploading",
            "pausedUP",
            "stoppedUP",
            "forcedUP",
            "stalledUP",
            "queuedUP",
        ] {
            assert_eq!(
                status("AB", "ab", phase, 1.0, Some(0), Some(100)),
                Outcome::Done
            );
            assert_eq!(status("AB", "ab", phase, 1.0, None, None), Outcome::Done);
            assert_eq!(
                status("CD", "ab", phase, 1.0, None, None),
                Outcome::Mismatch
            );
            for progress in [f64::NAN, f64::INFINITY, 0.9, 0., 1.01] {
                assert_eq!(
                    status("AB", "ab", phase, progress, None, Some(10)),
                    Outcome::Running
                );
            }
            assert_eq!(
                status("AB", "ab", phase, 1.0, Some(3), Some(123)),
                Outcome::Running
            );
            assert_eq!(
                status("AB", "ab", phase, 1.0, Some(-1), Some(123)),
                Outcome::Running
            );
            assert_eq!(
                status("AB", "ab", phase, 1.0, Some(0), Some(0)),
                Outcome::Mismatch
            );
        }
        for phase in ["checkingUP", "checkingDL", "moving", "queuedDL", ""] {
            assert_eq!(status("AB", "ab", phase, 1.0, None, None), Outcome::Running);
        }
        assert_eq!(status("AB", "ab", "error", 1.0, None, None), Outcome::Error);
        assert_eq!(
            status("CD", "ab", "error", 1.0, None, None),
            Outcome::Mismatch
        );
    }

    #[test]
    fn exact_works_dominate_unlabelled_parts_and_conflicts_are_never_candidates() {
        let rows = [
            (1, Some(false), false, 600., 4096, 1000),
            (2, None, true, 400., 1024, 1000),
            (3, None, false, 200., 1024, 1000),
            (4, Some(true), false, 20., 4096, 1000),
            (5, Some(true), false, 20., 4096, 1000),
        ];
        assert_eq!(choose(&rows[..2], true), None);
        assert_eq!(choose(&rows[..3], false), None);
        assert_eq!(choose(&rows[..3], true), Some(3));
        assert_eq!(choose(&rows, true), Some(4));
        let mut reversed = rows;
        reversed.reverse();
        assert_eq!(choose(&reversed, true), Some(4));
    }
}
