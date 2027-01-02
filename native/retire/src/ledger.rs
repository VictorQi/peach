use crate::{Action, Result, settings::Settings};
use peach_backup::InvalidPlan;
use rusqlite::{
    Connection, OpenFlags, TransactionBehavior,
    backup::{Backup, StepResult},
};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;
use std::time::Duration;

struct Migration {
    version: &'static str,
    name: &'static str,
    sql: &'static str,
    checksum: &'static str,
}

static MIGRATIONS: &[Migration] = include!(concat!(env!("OUT_DIR"), "/migrations.rs"));
static MANIFEST: LazyLock<Vec<(String, String)>> = LazyLock::new(|| {
    MIGRATIONS
        .iter()
        .map(|m| (m.version.to_owned(), m.checksum.to_owned()))
        .collect()
});

pub fn reader(path: &Path) -> Result<Connection> {
    let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    db.busy_timeout(Duration::from_secs(1))?;
    db.pragma_update(None, "query_only", true)?;
    Ok(db)
}

fn installed(db: &Connection) -> Result<HashMap<String, String>> {
    if !db.table_exists(None, "schema_migration")? {
        return Ok(HashMap::new());
    }
    let mut query = db.prepare("SELECT version,checksum FROM schema_migration")?;
    let rows = query.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

fn pending(applied: HashMap<String, String>) -> Result<Vec<usize>> {
    match peach_backup::pending(&MANIFEST, applied) {
        Ok(indices) => Ok(indices),
        Err(InvalidPlan::Unknown) => Err("errors.migrations.unsupportedMigrations".into()),
        Err(InvalidPlan::Changed(v)) => {
            Err(format!("errors.migrations.checksumChanged {v}").into())
        }
    }
}

pub fn current(db: &Connection) -> Result<bool> {
    db.prepare("SELECT id FROM asset LIMIT 1")?.exists([])?;
    Ok(pending(installed(db)?)?.is_empty())
}

fn needs_keys_off(sql: &str) -> bool {
    sql.lines()
        .map(str::trim)
        .take_while(|s| s.is_empty() || s.starts_with("--"))
        .any(|s| s == "-- peach:foreign_keys=off")
}

fn reconcile(db: &Connection) -> Result<()> {
    for (name, kind) in [
        ("studio", "TEXT"),
        ("feedback", "TEXT"),
        ("disposal", "TEXT"),
        ("leave_ratio", "REAL"),
        ("play_seconds", "REAL"),
        ("feedback_at", "REAL"),
        ("seek_count", "INTEGER"),
        ("max_reached", "REAL"),
    ] {
        let present: bool = db.query_row(
            "SELECT EXISTS(SELECT 1 FROM pragma_table_info('asset') WHERE name=?1)",
            [name],
            |row| row.get(0),
        )?;
        if !present {
            db.execute_batch(&format!("ALTER TABLE asset ADD COLUMN {name} {kind}"))?;
        }
    }
    Ok(())
}

fn apply(db: &Connection, migration: &Migration, keys_off: bool) -> Result<()> {
    let legacy = migration.version == "0000" && db.table_exists(None, "asset")?;
    db.execute_batch("CREATE TABLE IF NOT EXISTS schema_migration(
        version TEXT PRIMARY KEY, name TEXT NOT NULL, checksum TEXT NOT NULL, applied_at TEXT NOT NULL
    )")?;
    db.execute_batch(migration.sql)?;
    if legacy {
        reconcile(db)?;
    }
    db.execute(
        "INSERT INTO schema_migration(version,name,checksum,applied_at)
         VALUES(?1,?2,?3,strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))",
        [migration.version, migration.name, migration.checksum],
    )?;
    if keys_off && db.prepare("PRAGMA foreign_key_check")?.exists([])? {
        return Err(format!(
            "migration {} left foreign key violations",
            migration.version
        )
        .into());
    }
    Ok(())
}

pub fn snapshot(source: &Connection, destination: &Path) -> Result<()> {
    let file = tempfile::NamedTempFile::new_in(destination.parent().ok_or("missing directory")?)?;
    {
        let mut target =
            Connection::open_with_flags(file.path(), OpenFlags::SQLITE_OPEN_READ_WRITE)?;
        let copy = Backup::new(source, &mut target)?;
        if !matches!(copy.step(-1)?, StepResult::Done) {
            return Err("database busy during backup".into());
        }
    }
    file.as_file().sync_all()?;
    file.persist_noclobber(destination)?;
    Ok(())
}

fn backup_name(path: &Path, db: &Connection) -> Result<PathBuf> {
    let stamp: String = db.query_row(
        "SELECT strftime('%Y%m%d-%H%M%S','now','localtime')",
        [],
        |r| r.get(0),
    )?;
    let mut name = path.file_stem().ok_or("missing database name")?.to_owned();
    name.push(format!(".pre-migrate-{stamp}"));
    if let Some(ext) = path.extension() {
        name.push(".");
        name.push(ext);
    }
    Ok(path.with_file_name(name))
}

pub fn initialize(path: &Path) -> Result<()> {
    upgrade(path, &pending(HashMap::new())?, false)
}

fn upgrade(path: &Path, plan: &[usize], existing: bool) -> Result<()> {
    if !existing {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::File::create_new(path)?;
    }
    let mut db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    let mut done = Vec::new();
    for (index, &id) in plan.iter().enumerate() {
        let m = &MIGRATIONS[id];
        let keys_off = needs_keys_off(m.sql);
        db.pragma_update(None, "foreign_keys", !keys_off)?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        // 取得写锁后重验，防止把别的进程已经提交的迁移再执行一遍。
        if pending(installed(&tx)?)? != plan[index..] {
            return Err("migration plan changed".into());
        }
        if existing && index == 0 {
            let backup = backup_name(path, &tx)?;
            snapshot(&reader(path)?, &backup)?;
            println!("backup: {}", backup.display());
        }
        apply(&tx, m, keys_off)?;
        tx.commit()?;
        done.push(m.version);
    }
    db.pragma_update(None, "foreign_keys", true)?;
    db.execute_batch("PRAGMA optimize")?;
    if existing {
        println!("applied: {}", done.join(", "));
    }
    Ok(())
}

pub fn migrate(settings: &Settings, path: &Path, action: Action, yes: bool) -> Result<()> {
    if action == Action::Upgrade && path.with_file_name("ledger.restore.json").try_exists()? {
        if !yes {
            return Err("refusing to recover the ledger without --yes".into());
        }
        settings.check_writer()?;
        crate::recovery::settle(path)?;
    }
    let existing = path.try_exists()?;
    let plan = pending(if existing {
        installed(&reader(path)?)?
    } else {
        HashMap::new()
    })?;
    println!("database: {}", path.display());
    println!("migrations: {}, pending: {}", MIGRATIONS.len(), plan.len());
    for &id in &plan {
        let m = &MIGRATIONS[id];
        println!("PENDING {} {}", m.version, m.name);
    }
    if action == Action::Status {
        return Ok(());
    }
    if plan.is_empty() {
        return Ok(());
    }
    settings.check_writer()?;
    if !yes {
        return Err("refusing to modify the ledger without --yes".into());
    }
    upgrade(path, &plan, existing)?;
    if !existing {
        println!(
            "applied: {}",
            plan.iter()
                .map(|i| MIGRATIONS[*i].version)
                .collect::<Vec<_>>()
                .join(", ")
        );
    }
    Ok(())
}
