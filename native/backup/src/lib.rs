//! 以原账本的迁移清单、文件观测与同一份 SQLite 快照决定恢复步骤。
#![forbid(unsafe_code)]

use std::collections::HashMap;

#[derive(Debug, PartialEq)]
pub enum InvalidPlan {
    Unknown,
    Changed(String),
}

/// 先拒绝应用无法识别的版本，再按随包清单的顺序核对和补齐。
pub fn pending(
    available: &[(String, String)],
    mut applied: HashMap<String, String>,
) -> Result<Vec<usize>, InvalidPlan> {
    let mut pending = Vec::new();
    let mut changed = None;
    for (index, (version, checksum)) in available.iter().enumerate() {
        match applied.remove(version) {
            None => pending.push(index),
            Some(old) if old != *checksum && changed.is_none() => changed = Some(version),
            _ => {}
        }
    }
    if !applied.is_empty() {
        Err(InvalidPlan::Unknown)
    } else if let Some(version) = changed {
        Err(InvalidPlan::Changed(version.clone()))
    } else {
        Ok(pending)
    }
}

pub fn valid_name(location: &str, name: &str) -> bool {
    if name.contains(['/', '\\', ':']) || name.chars().any(char::is_control) {
        return false;
    }
    let Some(value) = name
        .strip_prefix("ledger.pre-")
        .and_then(|s| s.strip_suffix(".db"))
    else {
        return false;
    };
    match location {
        "database" => !value.is_empty(),
        "organize" => ["organize-", "download-"]
            .iter()
            .any(|prefix| value.strip_prefix(prefix).is_some_and(|s| !s.is_empty())),
        _ => false,
    }
}

/// 输入已按修改时间从旧到新排列，年龄由主机按本地时间计算。
pub fn retention(files: &[(f64, f64, bool)], recent: usize, min_age: f64, live: f64) -> Vec<bool> {
    let cutoff = files.len().saturating_sub(recent);
    files
        .iter()
        .enumerate()
        .map(|(index, &(mtime, age, held))| {
            index >= cutoff || held || age < min_age || mtime > live
        })
        .collect()
}

pub fn recovery(live: bool, staged: bool, saved: bool) -> &'static str {
    match (live, staged, saved) {
        (true, _, _) => "kept",
        (_, true, _) => "completed",
        (_, _, true) => "rolled-back",
        _ => "unresolved",
    }
}

/// 在暂存库的写事务内保留当前任务。恢复的旧下载只认原任务类型和互斥键。
pub fn history(target: &[String], saved: &[String], revisions: bool) -> Vec<String> {
    let names = target
        .iter()
        .filter(|name| saved.contains(name))
        .map(|name| format!("\"{}\"", name.replace('"', "\"\"")))
        .collect::<Vec<_>>()
        .join(", ");
    let mut sql = Vec::new();
    if !names.is_empty() {
        sql.push("DELETE FROM main.task_run".into());
        sql.push(format!(
            "INSERT INTO main.task_run ({names}) SELECT {names} FROM saved.task_run"
        ));
        sql.push("UPDATE main.download_task SET postprocess_run_id=NULL WHERE postprocess_run_id IS NOT NULL \
            AND NOT EXISTS(SELECT 1 FROM main.task_run t WHERE t.id=postprocess_run_id \
            AND t.task_key='download-postprocess' AND (\
            t.mutex_key='download-ingest:'||main.download_task.id OR \
            t.followup_key='download-postprocess:'||main.download_task.id))".into());
    }
    if revisions {
        sql.push("UPDATE main.ledger_revision SET n = max(n, coalesce((SELECT s.n FROM saved.ledger_revision s \
            WHERE s.tbl = main.ledger_revision.tbl), 0)) + 1".into());
    }
    sql
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unsupported_versions_take_priority_over_checksum_drift() {
        let scripts = [("0001".into(), "a".into()), ("0002".into(), "b".into())];
        let mut done = HashMap::from([("0002".into(), "b".into())]);
        assert_eq!(pending(&scripts, done.clone()), Ok(vec![0]));
        done.insert("0002".into(), "old".into());
        assert_eq!(
            pending(&scripts, done.clone()),
            Err(InvalidPlan::Changed("0002".into()))
        );
        done.insert("9999".into(), "future".into());
        assert_eq!(pending(&scripts, done), Err(InvalidPlan::Unknown));
    }

    #[test]
    fn names_belong_to_their_own_directory() {
        assert!(valid_name("organize", "ledger.pre-download-1.db"));
        assert!(!valid_name("organize", "ledger.pre-manual-1.db"));
        for name in [
            "ledger.pre-../x.db",
            "ledger.pre-x\\y.db",
            "ledger.pre-x:y.db",
            "ledger.pre-.db",
        ] {
            assert!(!valid_name("database", name));
        }
    }

    #[test]
    fn retention_preserves_held_and_newer_files_even_without_a_quota() {
        let files = [
            (1., 11., true),
            (2., 10., false),
            (3., 9., false),
            (4., 8., false),
        ];
        assert_eq!(retention(&files, 0, 0., 3.), [true, false, false, true]);
        assert_eq!(retention(&files, 1, 10., 5.), [true, false, true, true]);
        assert_eq!(retention(&files, 5, 0., 5.), [true; 4]);
    }

    #[test]
    fn recovery_prefers_an_intact_ledger_to_staging_then_the_previous_copy() {
        assert_eq!(recovery(true, true, true), "kept");
        assert_eq!(recovery(false, true, true), "completed");
        assert_eq!(recovery(false, false, true), "rolled-back");
        assert_eq!(recovery(false, false, false), "unresolved");
    }
}
