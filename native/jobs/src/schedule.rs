//! Pure scheduling and source selection for the existing task runner.
use std::collections::HashSet;

const DAY: i64 = 86_400_000_000;
const LIMIT: u32 = 7 * 24 * 60;

pub fn interval(minutes: i64) -> Option<u32> {
    let value = u32::try_from(minutes).ok()?;
    (15..=LIMIT).contains(&value).then_some(value)
}

pub fn delay(tick: u32, failures: u32) -> u32 {
    let power = failures.saturating_sub(1).min(3);
    tick.saturating_mul(1 << power).min(LIMIT)
}

/// All times here are signed microsecond differences measured against one snapshot.
fn cadence(base: i64, latest: Option<i64>) -> i64 {
    let factor = match latest {
        Some(age) if age < 7 * DAY => 1,
        Some(age) if age < 30 * DAY => 3,
        Some(age) if age < 90 * DAY => 12,
        _ => return base.max(DAY),
    };
    base.max(base.saturating_mul(factor).min(DAY))
}

fn due(base: i64, checked: Option<i64>, latest: Option<i64>) -> bool {
    let half = base / 2 + i64::from(base % 4 == 3);
    checked.is_none_or(|age| age >= cadence(base, latest) - half)
}

pub type Source = (i64, bool, Option<i64>, Option<i64>);

pub fn selected(rows: &[Source], requested: Option<&[i64]>, base: Option<i64>) -> Vec<usize> {
    let filter = requested.map(|ids| ids.iter().copied().collect::<HashSet<_>>());
    rows.iter()
        .enumerate()
        .filter_map(|(position, &(id, eligible, checked, latest))| {
            (id > 0
                && eligible
                && filter.as_ref().is_none_or(|ids| ids.contains(&id))
                && base.is_none_or(|base| base > 0 && due(base, checked, latest)))
            .then_some(position)
        })
        .collect()
}

#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    Busy,
    Idle,
    Pending,
    Finished { failures: usize, added: u64 },
}

pub fn summarize(busy: bool, idle: bool, pending: bool, results: &[(bool, u64)]) -> Outcome {
    if busy {
        return Outcome::Busy;
    }
    if idle {
        return Outcome::Idle;
    }
    if pending {
        return Outcome::Pending;
    }
    let failures = results.iter().filter(|(ok, _)| !*ok).count();
    let added = results
        .iter()
        .fold(0u64, |total, (_, n)| total.saturating_add(*n));
    Outcome::Finished { failures, added }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn inactive_sources_slow_down_on_the_same_exact_boundaries() {
        let hour = DAY / 24;
        for (age, delay) in [
            (0, 1),
            (7 * DAY - 1, 1),
            (7 * DAY, 3),
            (30 * DAY, 12),
            (90 * DAY, 24),
        ] {
            let threshold = hour * delay - hour / 2;
            assert!(!due(hour, Some(threshold - 1), Some(age)));
            assert!(due(hour, Some(threshold), Some(age)));
        }
        assert!(due(hour, None, None));
        assert!(!due(hour, Some(-1), None));
        assert_eq!(cadence(3 * DAY, None), 3 * DAY);
        assert_eq!(cadence(4 * hour, Some(36 * DAY)), DAY);
    }
    #[test]
    fn narrowing_the_selection_never_contacts_another_source() {
        let rows: Vec<_> = (1..=600)
            .map(|n| (n, n % 7 != 0, Some(n), Some(0)))
            .collect();
        for n in 1..=600 {
            let ids = vec![n, n, 0, -1, 9999];
            let output = selected(&rows, Some(&ids), Some(600));
            if n % 7 == 0 || n < 300 {
                assert!(output.is_empty())
            } else {
                assert_eq!(output, [(n - 1) as usize]);
            }
        }
        assert!(selected(&rows, Some(&[]), None).is_empty());
    }
    #[test]
    fn bounded_backoff_and_short_circuits() {
        for n in [0, 1, 14, 10081, i64::MAX, -1] {
            assert!(interval(n).is_none());
        }
        assert_eq!(interval(15), Some(15));
        assert_eq!(interval(10080), Some(10080));
        assert_eq!(delay(30, 0), 30);
        assert_eq!(delay(30, 2), 60);
        assert_eq!(delay(30, u32::MAX), 240);
        assert_eq!(delay(6000, 4), 10080);
        let sample = [(true, 2), (false, 1)];
        assert_eq!(summarize(true, false, false, &sample), Outcome::Busy);
        assert_eq!(summarize(false, true, false, &sample), Outcome::Idle);
        assert_eq!(summarize(false, false, true, &sample), Outcome::Pending);
        assert_eq!(
            summarize(false, false, false, &sample),
            Outcome::Finished {
                failures: 1,
                added: 3
            }
        );
    }
}
