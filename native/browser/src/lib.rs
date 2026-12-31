#![forbid(unsafe_code)]
//! 用户脚本的授权步骤、来源约束和持久搜索队列。

use std::collections::HashSet;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Pairing {
    Unknown,
    Pending,
    Offered,
    Active,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PairAction {
    Offer,
    Activate,
    Keep,
    Reject,
}

/// 宿主只传入本机校验结果，凭据和摘要不跨扩展边界。
pub fn pair(action: &str, phase: Pairing) -> PairAction {
    use PairAction::*;
    use Pairing::*;
    match phase {
        Pending if action == "confirm" => Offer,
        Offered if action == "activate" => Activate,
        Active if action == "activate" => Keep,
        Unknown | Pending | Offered | Active => Reject,
    }
}

/// 与 URL 解析器拆出的已登记主机严格核对，禁止保存用户信息或额外的查询字段。
pub fn source(
    scheme: &str,
    authority: &str,
    host: &str,
    keys: &[String],
    fields: &[(String, String)],
) -> bool {
    let name = authority.strip_suffix(":443").unwrap_or(authority);
    if scheme != "https" || host.is_empty() || !name.eq_ignore_ascii_case(host) || fields.len() > 16
    {
        return false;
    }
    let mut seen = HashSet::new();
    fields.iter().all(|(key, value)| {
        keys.contains(key)
            && seen.insert(key)
            && (1..=100).contains(&value.len())
            && value
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    })
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Command {
    Restore,
    Add,
    Replace,
    Prioritize(usize),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum QueueError {
    Full,
    NotQueued,
}

/// 返回原行下标。保留任务对象身份，让正在搜索的回执仍能找到原行。
pub fn queue(
    states: &[String],
    command: Command,
    active_limit: usize,
    row_limit: usize,
) -> Result<Vec<usize>, QueueError> {
    let active = |i: usize| matches!(states[i].as_str(), "queued" | "searching");
    let mut order: Vec<_> = (0..states.len()).collect();
    let limit = match command {
        Command::Prioritize(i) => {
            if states.get(i).map(String::as_str) != Some("queued") {
                return Err(QueueError::NotQueued);
            }
            order[..=i].rotate_right(1);
            return Ok(order);
        }
        Command::Restore => row_limit,
        Command::Add | Command::Replace => {
            if order.iter().filter(|&&i| active(i)).count() >= active_limit {
                return Err(QueueError::Full);
            }
            if command == Command::Replace {
                return Ok(order);
            }
            row_limit.checked_sub(1).ok_or(QueueError::Full)?
        }
    };
    // 优先舍弃有账本记录的结果，再舍弃其余已结束行。恢复过长旧队列时保留最早的待办。
    let mut excess = order.len().saturating_sub(limit);
    for durable in [true, false] {
        if excess == 0 {
            break;
        }
        order.retain(|&i| {
            let saved = matches!(states[i].as_str(), "owned" | "submitted" | "ingested");
            if excess > 0 && !active(i) && saved == durable {
                excess -= 1;
                false
            } else {
                true
            }
        });
    }
    if excess > 0 && command != Command::Restore {
        return Err(QueueError::Full);
    }
    order.truncate(limit);
    Ok(order)
}

pub fn dismiss(keys: &[String], since: &str, limit: usize) -> Vec<String> {
    let mut seen = HashSet::new();
    let mut kept: Vec<_> = keys
        .iter()
        .filter(|key| key.split_once('@').is_some_and(|(_, at)| at >= since) && seen.insert(*key))
        .cloned()
        .collect();
    kept.drain(..kept.len().saturating_sub(limit));
    kept
}

/// 先等本行重试和渠道冷却都结束。不得因其中一个截止时间已过而反复唤醒。
pub fn schedule(rows: &[(Option<f64>, Option<f64>)], now: f64) -> (Option<usize>, Option<f64>) {
    let mut next: Option<f64> = None;
    for (i, &(retry, probe)) in rows.iter().enumerate() {
        let due = retry.unwrap_or(now).max(probe.unwrap_or(now));
        if due <= now {
            return (Some(i), None);
        }
        next = Some(next.map_or(due, |other| other.min(due)));
    }
    (None, next)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Search {
    Pause,
    Retry,
    Recheck,
    Failed,
    Empty,
}

pub fn search(failed: bool, missing: bool, after: Option<f64>, long_pause: f64) -> Search {
    let delay = after.filter(|s| s.is_finite() && *s >= 0.);
    match (failed, missing, delay) {
        (true, _, Some(_)) => Search::Pause,
        (true, _, None) => Search::Failed,
        (false, true, Some(s)) if s > long_pause => Search::Recheck,
        (false, true, _) => Search::Retry,
        (false, false, _) => Search::Empty,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_pending_device_can_confirm_and_repeated_activation_is_safe() {
        use PairAction::*;
        use Pairing::*;
        assert_eq!(pair("confirm", Pending), Offer);
        assert_eq!(pair("activate", Offered), Activate);
        assert_eq!(pair("activate", Active), Keep);
        for phase in [Unknown, Active, Offered] {
            assert_eq!(pair("confirm", phase), Reject);
        }
        assert_eq!(pair("activate", Pending), Reject);
        assert_eq!(pair("unexpected", Offered), Reject);
    }

    #[test]
    fn page_parameters_are_unique_and_only_catalog_ids_survive() {
        let fields = vec![("id".into(), "work-23_A".into())];
        let keys = vec!["id".into()];
        assert!(source(
            "https",
            "Site.test:443",
            "site.test",
            &keys,
            &fields
        ));
        for authority in [
            "@site.test",
            "site.test:80",
            "site.test.other",
            "user@site.test",
        ] {
            assert!(!source("https", authority, "site.test", &keys, &fields));
        }
        assert!(!source(
            "https",
            "site.test",
            "site.test",
            &keys,
            &[fields[0].clone(), fields[0].clone()]
        ));
        for value in ["", "a/b", "ü", "1+2", &"a".repeat(101)] {
            assert!(!source(
                "https",
                "site.test",
                "site.test",
                &keys,
                &[("id".into(), value.into())]
            ));
        }
    }

    #[test]
    fn generated_queue_orders_preserve_active_jobs_and_durable_results_are_evicted_first() {
        let names = [
            "queued",
            "searching",
            "failed",
            "no_match",
            "submitted",
            "ingested",
            "owned",
        ];
        let mut seed = 0xb0_2026_u32;
        for n in 1..=96 {
            let states: Vec<_> = (0..n)
                .map(|_| {
                    seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                    names[(seed as usize) % names.len()].to_owned()
                })
                .collect();
            for limit in [0, 1, n / 2, n, n + 1] {
                let mut expected: Vec<_> = (0..n).collect();
                while expected.len() > limit {
                    let remove = expected
                        .iter()
                        .position(|&i| {
                            matches!(states[i].as_str(), "submitted" | "ingested" | "owned")
                        })
                        .or_else(|| {
                            expected
                                .iter()
                                .position(|&i| matches!(states[i].as_str(), "no_match" | "failed"))
                        })
                        .unwrap_or(expected.len() - 1);
                    expected.remove(remove);
                }
                assert_eq!(queue(&states, Command::Restore, 20, limit), Ok(expected));
            }
            for (i, value) in states.iter().enumerate() {
                let result = queue(&states, Command::Prioritize(i), 20, n);
                if value == "queued" {
                    let expected = std::iter::once(i)
                        .chain((0..n).filter(|&j| j != i))
                        .collect();
                    assert_eq!(result, Ok(expected));
                } else {
                    assert_eq!(result, Err(QueueError::NotQueued));
                }
            }
        }
    }

    #[test]
    fn completed_results_are_unique_bounded_and_not_reintroduced() {
        let keys = ["1@01", "2@02", "3@02", "2@02", "4@03"].map(String::from);
        assert_eq!(dismiss(&keys, "02", 2), ["3@02", "4@03"]);
        assert!(dismiss(&keys, "04", 2).is_empty());
    }

    #[test]
    fn waiting_for_a_channel_cannot_spin_on_an_already_due_retry() {
        assert_eq!(
            schedule(&[(Some(1.), Some(8.)), (None, Some(5.))], 2.),
            (None, Some(5.))
        );
        assert_eq!(
            schedule(&[(Some(3.), Some(1.)), (None, None)], 3.),
            (Some(0), None)
        );
        assert_eq!(schedule(&[], 1.), (None, None));
    }

    #[test]
    fn missing_sources_differ_from_empty_results_and_permanent_failures() {
        use Search::*;
        assert_eq!(search(true, false, None, 20.), Failed);
        assert_eq!(search(true, true, Some(30.), 20.), Pause);
        assert_eq!(search(false, true, Some(20.), 20.), Retry);
        assert_eq!(search(false, true, Some(21.), 20.), Recheck);
        assert_eq!(search(false, false, None, 20.), Empty);
    }
}
