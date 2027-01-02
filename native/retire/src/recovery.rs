//! 只有已核实的同目录账本才能接替中断的恢复。
use crate::{Result, ledger};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::time::SystemTime;

fn verified(path: &Path) -> Result<Option<Connection>> {
    match path.symlink_metadata() {
        Ok(meta) if !meta.is_file() => return Err("invalid recovery file".into()),
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e.into()),
        _ => {}
    }
    let db = ledger::reader(path)?;
    db.execute_batch("BEGIN")?;
    let check = db.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0));
    match check {
        Ok(value) if value == "ok" => {}
        Ok(_) => return Ok(None),
        Err(e)
            if matches!(
                e.sqlite_error_code(),
                Some(rusqlite::ErrorCode::DatabaseCorrupt | rusqlite::ErrorCode::NotADatabase)
            ) =>
        {
            return Ok(None);
        }
        Err(e) => return Err(e.into()),
    }
    if db.prepare("PRAGMA foreign_key_check")?.exists([])? {
        return Ok(None);
    }
    let count: i64 = db.query_row(
        "SELECT count(*) FROM pragma_table_info('asset')
        WHERE name IN ('id','path','medium')",
        [],
        |r| r.get(0),
    )?;
    Ok((count == 3).then_some(db))
}

fn replace(source: &Connection, live: &Path) -> Result<()> {
    // 不把残存的 WAL 接到另一份主文件上。能打开的库用 SQLite 自己的写事务恢复。
    if live.try_exists()? {
        let mut target =
            Connection::open_with_flags(live, rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE)?;
        let copy = rusqlite::backup::Backup::new(source, &mut target)?;
        if !matches!(copy.step(-1)?, rusqlite::backup::StepResult::Done) {
            return Err("ledger is busy".into());
        }
    } else {
        for suffix in ["-wal", "-shm", "-journal"] {
            let mut path = live.as_os_str().to_owned();
            path.push(suffix);
            if Path::new(&path).try_exists()? {
                return Err("journal without a ledger".into());
            }
        }
        ledger::snapshot(source, live)?;
    }
    Ok(())
}

pub fn settle(live: &Path) -> Result<()> {
    let dir = live.parent().ok_or("missing directory")?;
    let marker = dir.join("ledger.restore.json");
    let staging = dir.join("ledger.restore-staging.db");
    if !marker.symlink_metadata()?.is_file() {
        return Err("invalid restore marker".into());
    }
    let mut file = fs::File::open(&marker)?;
    file.try_lock()?;
    let data: Value = serde_json::from_reader(&mut file).unwrap_or(Value::Null);
    let saved = data["saved"].as_str().map(Path::new).filter(|p| {
        p.parent() == Some(dir)
            && p.file_name().and_then(|s| s.to_str()).is_some_and(|s| {
                s.starts_with("ledger.pre-restore-") && peach_backup::valid_name("database", s)
            })
    });
    let current = verified(live)?.is_some();
    let staged = if current { None } else { verified(&staging)? };
    let previous = if !current && staged.is_none() {
        saved.map(verified).transpose()?.flatten()
    } else {
        None
    };
    let outcome = peach_backup::recovery(current, staged.is_some(), previous.is_some());
    if let Some(source) = staged.or(previous) {
        replace(&source, live)?;
        if verified(live)?.is_none() {
            return Err("restored ledger failed validation".into());
        }
    }
    let key = if outcome == "rolled-back" {
        "rolledBack"
    } else {
        outcome
    };
    let code = format!("labels.ledgerBackups.settle.{key}");
    let strings: Value =
        serde_json::from_str(include_str!("../../../resources/locales/zh-CN/server.json"))?;
    let labels = &strings["labels"]["ledgerBackups"]["settle"];
    let message = labels[key]
        .as_str()
        .ok_or("missing recovery message")?
        .replace(
            "{{reason}}",
            labels["interrupted"].as_str().ok_or("missing reason")?,
        );
    let backup = data["backup"]
        .as_str()
        .and_then(|s| Path::new(s).file_name())
        .unwrap_or_default();
    let result = json!({"state":"interrupted", "outcome":outcome, "message":message,
        "message_code":code, "message_params":{"reason":{"code":"labels.ledgerBackups.settle.interrupted"}},
        "backup":backup.to_string_lossy(), "finished_at":SystemTime::now().duration_since(SystemTime::UNIX_EPOCH)?.as_secs_f64()});
    let mut draft = tempfile::NamedTempFile::new_in(dir)?;
    serde_json::to_writer(&mut draft, &result)?;
    draft.as_file().sync_all()?;
    draft.persist(dir.join("ledger.restore-result.json"))?;
    if outcome == "unresolved" {
        return Err(message.into());
    }
    for suffix in ["", "-wal", "-shm"] {
        let path = dir.join(format!("ledger.restore-staging.db{suffix}"));
        if path.try_exists()? && path.symlink_metadata()?.is_file() {
            fs::remove_file(path)?;
        }
    }
    fs::remove_file(marker)?;
    println!("restore marker: {message}");
    Ok(())
}
