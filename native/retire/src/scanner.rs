//! 文件系统访问放在写事务外。每批登记前在同一个写事务里确认任务仍由当前进程运行。
use crate::{Result, library::Root, web::App};
use rusqlite::{Connection, TransactionBehavior, params};
use std::{
    fs,
    path::{Path, PathBuf},
    time::SystemTime,
};

fn link(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return true;
        }
    }
    meta.is_symlink()
}

fn video(path: &Path) -> bool {
    let Some(ext) = path.extension().and_then(|s| s.to_str()) else {
        return false;
    };
    matches!(
        ext.to_ascii_lowercase().as_str(),
        "mp4"
            | "mkv"
            | "mov"
            | "m4v"
            | "webm"
            | "avi"
            | "ts"
            | "wmv"
            | "flv"
            | "mpg"
            | "mpeg"
            | "m2ts"
            | "mts"
            | "3gp"
            | "vob"
            | "asf"
    )
}

struct Entry {
    path: PathBuf,
    size: i64,
    mtime: i64,
}

struct Scan<'a> {
    app: &'a App,
    root: &'a Root,
    run: i64,
    count: i64,
    seen: String,
    entries: Vec<Entry>,
    batch: usize,
}

impl Scan<'_> {
    fn commit(&mut self, db: &mut Connection) -> Result<bool> {
        let _turn = self.app.queue.writes.blocking_lock();
        if self.app.queue.stopping() {
            return Ok(false);
        }
        self.app.settings.check_writer()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        use rusqlite::OptionalExtension;
        let speed=tx.query_row("SELECT coalesce(json_extract(result_summary,'$.speed_mode'),'standard') FROM task_run WHERE id=? AND status='running' AND pid=?",
            params![self.run,std::process::id()],|r|r.get::<_,String>(0)).optional()?;
        let Some(speed) = speed else {
            return Ok(false);
        };
        self.batch = match speed.as_str() {
            "low" => 16,
            "high" => 256,
            _ => 64,
        };
        {
            let mut put = tx.prepare_cached(peach_scan::UPSERT)?;
            let mut date = tx.prepare_cached("SELECT date(?, 'unixepoch', 'localtime')")?;
            let mut done=tx.prepare_cached("SELECT 1 FROM asset WHERE location=? AND path=? AND last_seen=? AND size=? AND mtime=?")?;
            for entry in self.entries.drain(..) {
                let path = entry.path.to_str().ok_or("invalid path")?;
                let mtime: String = date.query_row([entry.mtime], |r| r.get(0))?;
                if !done.exists(params![
                    self.root.location,
                    path,
                    self.seen,
                    entry.size,
                    mtime
                ])? {
                    put.execute(params![
                        self.root.location,
                        path,
                        entry
                            .path
                            .file_name()
                            .and_then(|s| s.to_str())
                            .ok_or("invalid name")?,
                        "video",
                        entry.size,
                        mtime,
                        self.seen,
                        self.seen
                    ])?;
                }
                self.count += 1;
            }
        }
        tx.execute("UPDATE task_run SET progress_current=?,heartbeat_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?",params![self.count,self.run])?;
        tx.commit()?;
        Ok(true)
    }

    fn walk(mut self, db: &mut Connection) -> Result<Option<i64>> {
        let folder = self.root.folder();
        if !cfg!(windows)
            || !folder.is_absolute()
            || !Path::new(&self.root.root).is_absolute()
            || link(&fs::symlink_metadata(&folder)?)
        {
            return Err("invalid media root".into());
        }
        let mut stack = vec![folder.clone()];
        let mut checked = 0;
        while let Some(dir) = stack.pop() {
            if self.app.queue.stopping() {
                return Ok(None);
            }
            if link(&fs::symlink_metadata(&dir)?) {
                continue;
            }
            for file in fs::read_dir(&dir)? {
                if checked >= self.batch {
                    if !self.commit(db)? {
                        return Ok(None);
                    }
                    checked = 0;
                }
                checked += 1;
                let file = file?;
                let path = file.path();
                let meta = file.metadata()?;
                if link(&meta) {
                    continue;
                }
                if meta.is_dir() {
                    stack.push(path);
                } else if meta.is_file() && video(&path) {
                    self.entries.push(Entry {
                        path: Path::new(&self.root.root).join(path.strip_prefix(&folder)?),
                        size: i64::try_from(meta.len())?,
                        mtime: match meta.modified()?.duration_since(SystemTime::UNIX_EPOCH) {
                            Ok(elapsed) => elapsed.as_secs() as i64,
                            Err(e) => {
                                -(e.duration().as_secs() as i64)
                                    - i64::from(e.duration().subsec_nanos() > 0)
                            }
                        },
                    });
                }
            }
        }
        Ok(self.commit(db)?.then_some(self.count))
    }
}

pub fn scan(
    app: &App,
    db: &mut Connection,
    root: &Root,
    run: i64,
    seen: String,
) -> Result<Option<i64>> {
    Scan {
        app,
        root,
        run,
        seen,
        count: 0,
        entries: Vec::with_capacity(64),
        batch: 64,
    }
    .walk(db)
}
