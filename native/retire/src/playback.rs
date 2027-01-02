//! 播放器的进度、个人记录、同目录字幕和按会话取消。
use crate::{
    Result, ledger, library,
    web::{App, Params},
};
use axum::{
    Json, Router,
    extract::{Path as Segment, Query, State},
    http::{StatusCode, Uri, header::CONTENT_TYPE},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use peach_playback::{captions, history, memory, tracks};
use rusqlite::{Connection, OpenFlags, TransactionBehavior, params};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    fs,
    io::Write,
    path::{Path, PathBuf},
    sync::Mutex,
    time::SystemTime,
};
use tokio::sync::oneshot;

pub type Streams = Mutex<HashMap<String, Vec<oneshot::Sender<()>>>>;
pub fn watch(app: &App, session: &str) -> Result<impl Future<Output = ()> + Send + use<>> {
    if session.len() > 128 {
        return Err("invalid session".into());
    }
    let (tx, rx) = oneshot::channel();
    let mut streams = app.streams.lock().map_err(|_| "streams unavailable")?;
    streams.retain(|_, v| {
        v.retain(|s| !s.is_closed());
        !v.is_empty()
    });
    streams.entry(session.into()).or_default().push(tx);
    Ok(async move {
        let _ = rx.await;
    })
}

async fn cancel(State(app): State<App>, Query(q): Query<Params>) -> Response {
    let Some(key) = q.get("session").filter(|s| !s.is_empty() && s.len() <= 128) else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    let Ok(mut guard) = app.streams.lock() else {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    let count = guard
        .remove(key)
        .unwrap_or_default()
        .into_iter()
        .filter_map(|s| s.send(()).ok())
        .count();
    Json(json!({"ok":true,"cancelled":count})).into_response()
}

pub fn routes() -> Router<App> {
    Router::new()
        .route("/api/search-history", get(searches).post(save))
        .route("/api/play", post(save))
        .route("/api/activity", post(save))
        .route("/api/stream-cancel", post(cancel))
        .route("/api/player/memory", get(read_memory).put(write_memory))
        .route("/api/subtitles/memory", get(read_memory).put(write_memory))
        .route("/api/assets/{id}/subtitles", get(subtitles))
        .route("/api/assets/{id}/subtitles/{index}", get(subtitle))
}

async fn operation(f: impl FnOnce() -> Result<Value> + Send + 'static) -> Response {
    match tokio::task::spawn_blocking(f).await {
        Ok(Ok(v)) => Json(v).into_response(),
        Ok(Err(_)) => StatusCode::BAD_REQUEST.into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

async fn searches(State(app): State<App>, Query(q): Query<Params>) -> Response {
    operation(move || {
        let limit = q
            .get("limit")
            .and_then(|s| s.parse::<i64>().ok())
            .unwrap_or(10)
            .clamp(1, 50);
        let db = ledger::reader(&app.db)?;
        let mut stmt = db.prepare(
            "SELECT query FROM search_history ORDER BY last_used_at DESC, query LIMIT ?",
        )?;
        let items = stmt
            .query_map([limit], |r| r.get::<_, String>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        Ok(json!({"items":items}))
    })
    .await
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct Event {
    position: f64,
    duration: f64,
    delta: f64,
    ended: bool,
    seeks: i64,
}

fn activity(tx: &Connection, id: i64, body: Value, now: f64) -> Result<Value> {
    let e: Event = serde_json::from_value(body)?;
    let previous = tx.query_row(history::PREVIOUS, [id], |row| {
        Ok(history::Progress {
            seconds: row.get::<_, Option<f64>>(0)?.unwrap_or_default(),
            maximum: row.get::<_, Option<f64>>(1)?.unwrap_or_default(),
            seeks: row.get::<_, Option<i64>>(2)?.unwrap_or_default(),
        })
    })?;
    let next = previous
        .advance(history::Heartbeat {
            position: e.position,
            duration: e.duration,
            delta: e.delta,
            ended: e.ended,
            seeks: e.seeks,
        })
        .ok_or("invalid activity")?;
    let progress = next.progress;
    tx.execute(
        history::SAVE,
        params![
            progress.seconds,
            next.ratio,
            progress.maximum,
            progress.seeks,
            now,
            id
        ],
    )?;
    Ok(
        json!({"ok":true,"play_seconds":progress.seconds,"leave_ratio":next.ratio,
        "max_reached":progress.maximum,"seek_count":progress.seeks,"real_ratio":next.real}),
    )
}

async fn save(State(app): State<App>, uri: Uri, Json(body): Json<Value>) -> Response {
    operation(move || {
        app.settings.check_writer()?;
        let mut db = Connection::open_with_flags(&app.db, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
        db.pragma_update(None, "foreign_keys", true)?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let reply = if uri.path() == "/api/search-history" {
            let query = body["query"].as_str().ok_or("missing query")?.trim();
            let op = body["operation"].as_str().unwrap_or("remember");
            let sql = match op {
                "remove" if !query.is_empty() => peach_personal::FORGET,
                "remember" if (1..=200).contains(&query.chars().count()) => {
                    peach_personal::REMEMBER
                }
                _ => return Err("invalid query".into()),
            };
            tx.execute(sql, [query])?;
            json!({"ok":true,"operation":op})
        } else {
            let id = body["id"].as_i64().ok_or("missing asset")?;
            let row = library::source(&tx, id)?;
            library::locate(&library::roots(&app.settings)?, &row).ok_or("unknown asset")?;
            let now = SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)?
                .as_secs_f64();
            if uri.path() == "/api/play" {
                tx.execute(history::START, params![now, id])?;
                json!({"ok":true})
            } else {
                activity(&tx, id, body, now)?
            }
        };
        tx.commit()?;
        Ok(reply)
    })
    .await
}

pub(super) fn write_file(path: &Path, bytes: &[u8]) -> Result<()> {
    let parent = path.parent().ok_or("invalid directory")?;
    fs::create_dir_all(parent)?;
    let mut draft = tempfile::NamedTempFile::new_in(parent)?;
    draft.write_all(bytes)?;
    draft.as_file().sync_all()?;
    draft.persist(path)?;
    Ok(())
}

fn memory(app: &App, q: &Params, patch: Option<String>) -> Result<Value> {
    let video = q.get("video").ok_or("missing video")?;
    let id: i64 = video
        .strip_prefix("item:")
        .ok_or("invalid video")?
        .parse()?;
    if id <= 0 || format!("item:{id}") != *video {
        return Err("invalid video".into());
    }
    let row = library::source(&ledger::reader(&app.db)?, id)?;
    library::locate(&library::roots(&app.settings)?, &row).ok_or("unknown video")?;
    let _guard = app.memory.lock().map_err(|_| "memory unavailable")?;
    let root = app.settings.directory("state").join("player-subtitles");
    let folder = root.join(format!("item-{id}"));
    let manifest = folder.join("subtitles.json");
    if [&root, &folder, &manifest].iter().any(|p| p.is_symlink()) {
        return Err("invalid memory path".into());
    }
    let mut raw = match fs::read_to_string(&manifest) {
        Ok(data) => data,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            json!({"selected":null,"tracks":[],"selection_explicit":false}).to_string()
        }
        Err(e) => return Err(e.into()),
    };
    if let Some(input) = patch {
        let now = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)?
            .as_millis() as u64;
        let update = memory::Patch::parse(&input, now)?;
        if update.track.is_some() {
            return Err("track upload unavailable".into());
        }
        if let Some(data) = update.apply(&raw, None)? {
            write_file(&manifest, data.as_bytes())?;
            raw = data;
        }
    }
    let mut data: Value = serde_json::from_str(&raw)?;
    data.as_object_mut()
        .ok_or("invalid memory")?
        .remove("selection_explicit");
    if let Some(tracks) = data["tracks"].as_array_mut() {
        for row in tracks {
            let name = row["file"].as_str().ok_or("invalid track")?;
            *row = json!({"key":row["key"],"name":row["name"],"src":format!("/api/subtitles/memory/track/{name}?video={video}")});
        }
    }
    Ok(data)
}

async fn read_memory(State(app): State<App>, Query(q): Query<Params>) -> Response {
    operation(move || memory(&app, &q, None)).await
}

async fn write_memory(State(app): State<App>, Query(q): Query<Params>, raw: String) -> Response {
    operation(move || memory(&app, &q, Some(raw))).await
}

struct Subtitle {
    root: PathBuf,
    relative: PathBuf,
    name: String,
    key: String,
    format: String,
}

fn sidecars(app: &App, id: i64) -> Result<Vec<Subtitle>> {
    let row = library::source(&ledger::reader(&app.db)?, id)?;
    let (root, relative) =
        library::locate(&library::roots(&app.settings)?, &row).ok_or("unknown asset")?;
    let extensions: HashSet<_> = [".srt", ".vtt", ".ass", ".ssa"]
        .into_iter()
        .map(str::to_string)
        .collect();
    let mut names = tracks::list(&root, &relative, &extensions)?;
    names.sort_by_key(|s| s.to_lowercase());
    let stem = relative
        .file_stem()
        .and_then(|s| s.to_str())
        .ok_or("invalid name")?
        .to_lowercase();
    let mut list = vec![];
    for name in names {
        let lower = name.to_lowercase();
        let Some((base, format)) = lower.rsplit_once('.') else {
            continue;
        };
        if base != stem && !base.starts_with(&format!("{stem}.")) {
            continue;
        }
        let hash = Sha256::digest(lower.as_bytes());
        let key = format!(
            "local:{}",
            hash.iter().map(|b| format!("{b:02x}")).collect::<String>()
        );
        list.push(Subtitle {
            root: root.clone(),
            relative: relative.with_file_name(&name),
            name,
            key,
            format: format.to_string(),
        });
    }
    Ok(list)
}

async fn subtitles(State(app): State<App>, Segment(id): Segment<i64>) -> Response {
    operation(move||{
        let mut list=vec![];
        for (index,t) in sidecars(&app,id)?.into_iter().enumerate(){
            list.push(json!({"id":format!("sidecar:{}",t.key),"index":index,"name":t.name,"label":t.name,
                "format":t.format,"pairing":"stem","playable":true,"src":format!("/api/assets/{id}/subtitles/{index}?track={}",t.key)}));
        }
        Ok(json!({"id":id,"subtitles":list}))
    }).await
}

async fn subtitle(
    State(app): State<App>,
    Segment((id, index)): Segment<(i64, usize)>,
    Query(q): Query<Params>,
) -> Response {
    let result = tokio::task::spawn_blocking(move || -> Result<_> {
        let list = sidecars(&app, id)?;
        let t = if let Some(key) = q.get("track") {
            list.iter().find(|t| &t.key == key)
        } else {
            list.get(index)
        }
        .ok_or("invalid track")?;
        let bytes = tracks::read(&t.root, &t.relative)?.ok_or("too large")?;
        captions::convert(&bytes, &t.format).ok_or_else(|| "invalid subtitle".into())
    })
    .await;
    match result {
        Ok(Ok(text)) => ([(CONTENT_TYPE, "text/vtt; charset=utf-8")], text).into_response(),
        _ => StatusCode::NOT_FOUND.into_response(),
    }
}
