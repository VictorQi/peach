//! 一个数据库只开一个扫描执行器。队列、暂停和终态均在原 task_run 上提交。
use crate::{
    Result,
    catalog::rows,
    ledger,
    library::{self, Root},
    scanner,
    web::{App, Params},
};
use axum::{
    Json, Router,
    extract::{Path as Segment, Query, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post},
};
use peach_jobs::{Command, Effect, Intent};
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::Path,
    sync::{
        OnceLock,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};
use tokio::sync::Notify;

#[derive(Default)]
pub struct Queue {
    /// 批次和控制请求按到达顺序获取写入机会，避免扫描连续抢占 SQLite 写锁。
    pub writes: tokio::sync::Mutex<()>,
    lock: OnceLock<fs::File>,
    wake: Notify,
    stopping: AtomicBool,
}

impl Queue {
    pub fn acquire(&self, db: &Path) -> Result<()> {
        let file = fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(db.with_extension("local.lock"))?;
        file.try_lock()
            .map_err(|_| "the local service is already running")?;
        self.lock.set(file).map_err(|_| "duplicate service")?;
        Ok(())
    }
    pub fn stop(&self) {
        self.stopping.store(true, Ordering::Release);
        self.wake.notify_one();
    }
    pub fn stopping(&self) -> bool {
        self.stopping.load(Ordering::Acquire)
    }
}

pub fn writer(app: &App) -> Result<Connection> {
    app.settings.check_writer()?;
    if app.queue.lock.get().is_none() {
        return Err("database is not ready".into());
    }
    let db = Connection::open_with_flags(&app.db, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    db.busy_timeout(Duration::from_secs(5))?;
    db.pragma_update(None, "foreign_keys", true)?;
    Ok(db)
}

fn clock(db: &Connection) -> Result<String> {
    Ok(
        db.query_row("SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')", [], |r| {
            r.get(0)
        })?,
    )
}

fn scope(root: &Root) -> String {
    let values = [
        root.location.clone(),
        root.root.clone(),
        root.folder().to_string_lossy().into_owned(),
        root.library_id.clone(),
    ];
    Sha256::digest(values.join("\0").as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

pub(super) const HOST: &str = "peach-local";

pub fn enqueue(app: &App, root: &Root) -> Result<Connection> {
    let mut db = writer(app)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let key = format!("library-import:{}", root.id);
    let now = clock(&tx)?;
    let run: Option<i64> = tx
        .query_row(
            peach_jobs::ENQUEUE,
            params![
                "library-import",
                "manual",
                key,
                0,
                HOST,
                now,
                root.name,
                None::<String>,
                "{}",
                None::<i64>,
                None::<i64>,
                key,
                0
            ],
            |r| r.get(0),
        )
        .optional()?;
    if let Some(id) = run {
        let data = json!({"root_id":root.id,"library_id":root.library_id,"scope":scope(root),"paused":false,"speed_mode":"standard"});
        tx.execute(
            "UPDATE task_run SET result_summary=?,progress_current=0 WHERE id=?",
            params![data.to_string(), id],
        )?;
    }
    tx.commit()?;
    app.queue.wake.notify_one();
    Ok(db)
}

fn run_one(app: &App) -> Result<bool> {
    if !app.configured.load(Ordering::Acquire) || app.queue.stopping() {
        return Ok(false);
    }
    let claim = app.queue.writes.blocking_lock();
    let mut db = writer(app)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let next=tx.query_row("SELECT id,result_summary,started_at,status FROM task_run
        WHERE task_key='library-import' AND host=? AND status IN ('pending','running') AND json_extract(result_summary,'$.paused')=0
        ORDER BY id LIMIT 1",[HOST],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,Option<String>>(2)?,r.get::<_,String>(3)?))).optional()?;
    let Some((id, summary, started, state)) = next else {
        return Ok(false);
    };
    let data: Value = serde_json::from_str(&summary)?;
    let now = clock(&tx)?;
    if state == "running" {
        // 只有取得独占服务锁的进程才会进入此处。上次非正常退出的行保留原开始时间。
        tx.execute(
            "UPDATE task_run SET status='pending',pid=0 WHERE id=?",
            [id],
        )?;
    }
    tx.execute(
        peach_jobs::CLAIM,
        params![std::process::id(), HOST, now, now, id],
    )?;
    tx.commit()?;
    drop(claim);
    let work = || -> Result<Option<i64>> {
        let roots = library::roots(&app.settings)?;
        let root = roots
            .iter()
            .find(|r| data["root_id"] == r.id && r.location == "local" && data["scope"] == scope(r))
            .ok_or("directory scope changed")?;
        scanner::scan(app, &mut db, root, id, started.unwrap_or(now))
    };
    let outcome = work();
    let _finish = app.queue.writes.blocking_lock();
    if app.queue.stopping() {
        db.execute(
            "UPDATE task_run SET status='pending',pid=0 WHERE id=? AND status='running' AND pid=?",
            params![id, std::process::id()],
        )?;
        return Ok(false);
    }
    let (state, message) = match outcome {
        Ok(Some(_)) => ("succeeded", ""),
        Ok(None) => return Ok(true),
        Err(_) => ("failed", "无法读取媒体目录，请检查路径和访问权限。"),
    };
    db.execute(
        "UPDATE task_run SET status=?,error=?,finished_at=?,progress_total=progress_current,
        result_summary=json_set(result_summary,'$.processed',progress_current)
        WHERE id=? AND status='running' AND pid=?",
        params![state, message, clock(&db)?, id, std::process::id()],
    )?;
    Ok(true)
}

pub async fn worker(app: App) {
    while !app.queue.stopping() {
        let server = app.clone();
        match tokio::task::spawn_blocking(move || run_one(&server)).await {
            Ok(Ok(true)) => continue,
            Ok(Ok(false)) => app.queue.wake.notified().await,
            _ => {
                eprintln!("scan queue unavailable");
                tokio::select! {
                    _=app.queue.wake.notified()=>(),
                    _=tokio::time::sleep(Duration::from_secs(5))=>(),
                }
            }
        }
    }
}

fn control(app: &App, run: i64, body: &Value) -> Result<bool> {
    let _turn = app.queue.writes.blocking_lock();
    let mut db = writer(app)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let paused: Option<bool> = tx
        .query_row(
            "SELECT json_extract(result_summary,'$.paused') FROM task_run WHERE id=? AND host=?
        AND task_key='library-import' AND status IN ('pending','running')",
            params![run, HOST],
            |r| r.get(0),
        )
        .optional()?;
    let Some(paused) = paused else {
        return Ok(false);
    };
    let speed = body["speed_mode"].as_str().unwrap_or_default();
    let command = match body["action"].as_str().unwrap_or_default() {
        "set_speed" if matches!(speed, "low" | "standard" | "high") => Command::Speed,
        "pause" => Command::Pause,
        "resume" => Command::Resume,
        "cancel" => Command::Cancel,
        _ => return Ok(false),
    };
    let effect = peach_jobs::command(
        if paused {
            Intent::Pause
        } else {
            Intent::Resume
        },
        command,
    );
    match effect {
        Effect::Speed => {
            tx.execute("UPDATE task_run SET result_summary=json_set(result_summary,'$.speed_mode',?) WHERE id=?",params![speed,run])?;
        }
        Effect::Unchanged => return Ok(true),
        Effect::Publish(Intent::Cancel) => {
            tx.execute(
                "UPDATE task_run SET status='cancelled',finished_at=?,pid=0 WHERE id=?",
                params![clock(&tx)?, run],
            )?;
        }
        Effect::Publish(intent) => {
            tx.execute("UPDATE task_run SET status='pending',pid=0,result_summary=json_set(result_summary,'$.paused',?) WHERE id=?",params![intent==Intent::Pause,run])?;
        }
        _ => return Ok(false),
    }
    tx.commit()?;
    app.queue.wake.notify_one();
    Ok(true)
}

const PROJECTION:&str="SELECT id,task_key,trigger,status,host,started_at,finished_at,
    coalesce(progress_label,'') progress_label,progress_current,progress_total,progress_code,progress_params,
    result_summary,coalesce(error,'') error,error_code,error_params,parent_run_id,root_run_id,coalesce(followup_key,'') followup_key,followup_depth,
    max(0,unixepoch(coalesce(finished_at,'now'))-unixepoch(started_at)) elapsed_seconds FROM task_run";

fn decorate(mut row: Value) -> Value {
    for name in ["result_summary", "error_params", "progress_params"] {
        row[name] = row[name]
            .as_str()
            .and_then(|s| serde_json::from_str(s).ok())
            .unwrap_or_else(|| json!({}));
    }
    let ours = row["task_key"] == "library-import" && row["host"] == HOST;
    row["task_label"] = if ours {
        json!("读取媒体目录")
    } else {
        row["task_key"].clone()
    };
    if ours && row["finished_at"].is_null() {
        let paused = &row["result_summary"]["paused"];
        row["control"] = if paused == true || paused == 1 {
            json!({"state":"paused","actions":["resume","cancel"]})
        } else {
            json!({"state":"running","actions":["pause","cancel"]})
        };
    }
    row
}

fn detail(db: &Connection, id: i64) -> Result<Value> {
    let get = |key: i64| -> Result<Value> {
        Ok(
            rows(db, &format!("{PROJECTION} WHERE id=?"), &[key.into()])?
                .pop()
                .map(decorate)
                .unwrap_or_default(),
        )
    };
    let run = get(id)?;
    if run.is_null() {
        return Err("not found".into());
    }
    let parent = run["parent_run_id"].as_i64().map(get).transpose()?;
    let children = rows(
        db,
        &format!("{PROJECTION} WHERE parent_run_id=? ORDER BY id DESC LIMIT 50"),
        &[id.into()],
    )?
    .into_iter()
    .map(decorate)
    .collect::<Vec<_>>();
    let counts = rows(
        db,
        "SELECT status,count(*) n FROM task_run WHERE parent_run_id=? GROUP BY status",
        &[id.into()],
    )?;
    let mut total = 0;
    let mut by_status = json!({});
    for count in counts {
        total += count["n"].as_i64().unwrap_or(0);
        by_status[count["status"].as_str().unwrap_or_default()] = count["n"].clone();
    }
    Ok(
        json!({"ok":true,"run":run,"parent":parent,"followups":children,"followup_total":total,"followup_counts":by_status}),
    )
}

fn list(db: &Connection, q: Params) -> Result<Value> {
    let number = |key: &str, default: i64| {
        q.get(key)
            .and_then(|s| s.parse::<i64>().ok())
            .unwrap_or(default)
    };
    let page = number("page", 1).clamp(1, 1_000_000);
    let limit = number("limit", 20).clamp(1, 500);
    let status = q.get("status").cloned().unwrap_or_default();
    let key = q.get("task_key").cloned().unwrap_or_default();
    if !status.is_empty() || !key.is_empty() {
        let found=rows(db,&format!("{PROJECTION} WHERE (?1='' OR status=?1) AND (?2='' OR task_key=?2) ORDER BY id DESC LIMIT ?3"),
            &[status.into(),key.into(),limit.into()])?.into_iter().map(decorate).collect::<Vec<_>>();
        return Ok(json!({"ok":true,"available":true,"filtered":true,"runs":found}));
    }
    let active = rows(
        db,
        &format!("{PROJECTION} WHERE finished_at IS NULL AND host=? AND task_key='library-import' ORDER BY id LIMIT 500"),
        &[HOST.to_owned().into()],
    )?
    .into_iter()
    .map(decorate)
    .collect::<Vec<_>>();
    let search = q.get("q").map_or("", String::as_str).trim();
    let filter = "finished_at IS NOT NULL AND instr(lower(task_key||' '||coalesce(progress_label,'')||' '||coalesce(error,'')),lower(?))>0";
    let total = db.query_row(
        &format!("SELECT count(*) FROM task_run WHERE {filter}"),
        [search],
        |r| r.get::<_, i64>(0),
    )?;
    let finished = rows(
        db,
        &format!("{PROJECTION} WHERE {filter} ORDER BY finished_at DESC,id DESC LIMIT ? OFFSET ?"),
        &[
            search.to_owned().into(),
            limit.into(),
            ((page - 1) * limit).into(),
        ],
    )?
    .into_iter()
    .map(decorate)
    .collect::<Vec<_>>();
    let skipped = finished
        .iter()
        .filter(|row| {
            row["status"] == "cancelled" && !row["result_summary"]["blocked_by"].is_null()
        })
        .collect::<Vec<_>>();
    let mut value = library::progress(db, "/api/result-updates")?;
    let parents = rows(
        db,
        "SELECT parent_run_id id,status,count(*) n FROM task_run WHERE parent_run_id IS NOT NULL GROUP BY parent_run_id,status",
        &[],
    )?;
    let mut counts = json!({});
    for row in parents {
        counts[row["id"].to_string()][row["status"].as_str().unwrap_or("")] = row["n"].clone();
    }
    let fields = json!({"available":true,"filtered":false,"running":active,"finished":finished,"skipped":skipped,"finished_total":total,
        "finished_page":page,"finished_has_more":total>page*limit,"followup_counts":counts,
        "statuses":{"active":["pending","running"],"finished":["succeeded","failed","cancelled","interrupted"]}});
    value
        .as_object_mut()
        .ok_or("invalid progress")?
        .extend(fields.as_object().ok_or("invalid tasks")?.clone());
    Ok(value)
}

async fn request(app: App, id: Option<i64>, action: Option<Value>, q: Params) -> Response {
    let result = tokio::task::spawn_blocking(move || -> Result<Response> {
        if let (Some(run), Some(body)) = (id, action)
            && !control(&app, run, &body)?
        {
            return Ok(StatusCode::CONFLICT.into_response());
        }
        let db = ledger::reader(&app.db)?;
        db.execute_batch("BEGIN")?;
        if let Some(run) = id {
            match detail(&db, run) {
                Ok(data) => Ok(Json(data).into_response()),
                Err(_) => Ok(StatusCode::NOT_FOUND.into_response()),
            }
        } else {
            Ok(Json(list(&db, q)?).into_response())
        }
    })
    .await;
    result
        .ok()
        .and_then(|v| v.ok())
        .unwrap_or_else(|| StatusCode::INTERNAL_SERVER_ERROR.into_response())
}

pub fn processing(db: &Connection) -> Result<Value> {
    let active = rows(
        db,
        &format!(
            "{PROJECTION} WHERE host=? AND task_key='library-import' AND finished_at IS NULL ORDER BY status='running' DESC, id LIMIT 1"
        ),
        &[HOST.to_owned().into()],
    )?;
    let Some(row) = active.into_iter().next().map(decorate) else {
        return Ok(
            json!({"status":"idle","speed_mode":"standard","skip_requested":false,
            "metadata_only":false,"retryable_asset_ids":[],"new_asset_count":0}),
        );
    };
    let summary = &row["result_summary"];
    Ok(
        json!({"status":row["control"]["state"],"job_id":format!("library-import:{}",row["id"]),"run_id":row["id"],
        "trigger":row["trigger"],"stage":"扫描文件","requested_stage":"scan","current_action":"scanning_files",
        "speed_mode":summary["speed_mode"],"library_id":summary["library_id"],"library_name":row["progress_label"],
        "scanned":row["progress_current"],"checked":row["progress_current"],"total":row["progress_total"],
        "skip_requested":false,"metadata_only":false,"retryable_asset_ids":[]}),
    )
}

async fn process(State(app): State<App>, Json(body): Json<Value>) -> Response {
    let result = tokio::task::spawn_blocking(move || -> Result<Response> {
        if body.get("action").is_some() {
            let id = body["job_id"]
                .as_str()
                .and_then(|s| s.strip_prefix("library-import:"))
                .and_then(|s| s.parse::<i64>().ok());
            if let Some(run) = id
                && control(&app, run, &body)?
            {
                return Ok(Json(processing(&ledger::reader(&app.db)?)?).into_response());
            }
            return Ok(StatusCode::CONFLICT.into_response());
        }
        if body["stage"] != "scan"
            || !body["asset_ids"].is_null()
            || !body["retry"].is_null()
            || !cfg!(windows)
        {
            return Ok(StatusCode::UNPROCESSABLE_ENTITY.into_response());
        }
        let roots = library::roots(&app.settings)?;
        let matching = roots.iter().filter(|r| {
            r.location == "local"
                && (body["library_id"].is_null() || body["library_id"] == r.library_id)
                && (body["directory"].is_null() || body["directory"] == r.root)
        });
        let _turn = app.queue.writes.blocking_lock();
        let mut queued = false;
        for root in matching {
            enqueue(&app, root)?;
            queued = true;
        }
        if !queued {
            return Ok(StatusCode::BAD_REQUEST.into_response());
        }
        Ok(Json(processing(&ledger::reader(&app.db)?)?).into_response())
    })
    .await;
    result
        .ok()
        .and_then(|r| r.ok())
        .unwrap_or_else(|| StatusCode::SERVICE_UNAVAILABLE.into_response())
}

pub fn routes() -> Router<App> {
    Router::new()
        .route(
            "/api/library-processing",
            get(crate::catalog::api).post(process),
        )
        .route(
            "/api/tasks",
            get(|State(app), Query(q)| async move { request(app, None, None, q).await }),
        )
        .route(
            "/api/tasks/{id}",
            get(|State(app), Segment(id)| async move {
                request(app, Some(id), None, Params::new()).await
            }),
        )
        .route(
            "/api/tasks/{id}/control",
            post(|State(app), Segment(id), Json(body)| async move {
                request(app, Some(id), Some(body), Params::new()).await
            }),
        )
}
