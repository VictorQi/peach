//! 只扫描当前用户选择的本机目录，沿用原配置身份、登记 SQL 和任务表。
pub mod configuration;

use crate::{
    Result,
    catalog::rows,
    settings::Settings,
    web::{App, random},
};
use axum::{
    Json,
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
};
use toml::{Table, Value as T};

#[derive(Clone)]
pub struct Root {
    pub id: String,
    pub library_id: String,
    pub name: String,
    pub root: String,
    pub location: String,
    mount: String,
}
impl Root {
    pub fn folder(&self) -> PathBuf {
        PathBuf::from(if self.mount.is_empty() {
            &self.root
        } else {
            &self.mount
        })
    }
}

fn document(settings: &Settings) -> Result<Table> {
    match fs::read_to_string(settings.root.join("config.toml")) {
        Ok(s) => Ok(toml::from_str(&s).map_err(|_| "invalid configuration")?),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Table::new()),
        Err(e) => Err(e.into()),
    }
}

fn text<'a>(item: &'a T, key: &str) -> &'a str {
    item.get(key).and_then(T::as_str).unwrap_or_default()
}

fn configured(doc: &Table) -> Result<Vec<Root>> {
    let Some(media) = doc.get("media") else {
        return Ok(vec![]);
    };
    let Some(roots) = media.get("storage_roots").and_then(T::as_table) else {
        if media
            .get("locations")
            .and_then(T::as_table)
            .is_some_and(|loc| !loc.is_empty())
        {
            return Err("missing storage root identities".into());
        }
        return Ok(vec![]);
    };
    let mut result = vec![];
    for (id, entry) in roots {
        let library_id = text(entry, "library_id");
        let library = media
            .get("library_catalog")
            .and_then(|m| m.get(library_id))
            .ok_or("unknown library")?;
        let root = text(entry, "root");
        let location = text(entry, "location");
        if root.is_empty() || location.is_empty() {
            return Err("invalid storage root".into());
        }
        result.push(Root {
            id: id.clone(),
            library_id: library_id.into(),
            name: text(library, "name").into(),
            root: root.into(),
            location: location.into(),
            mount: text(entry, "mount").into(),
        });
    }
    Ok(result)
}

pub fn roots(settings: &Settings) -> Result<Vec<Root>> {
    configured(&document(settings)?)
}

pub fn source(db: &Connection, id: i64) -> Result<Value> {
    rows(
        db,
        "SELECT name,path,location FROM asset WHERE medium='video' AND disposal IS NULL AND id=?",
        &[id.into()],
    )?
    .pop()
    .ok_or_else(|| "video not found".into())
}

pub fn locate(roots: &[Root], row: &Value) -> Option<(PathBuf, PathBuf)> {
    let path = Path::new(row["path"].as_str()?);
    roots
        .iter()
        .filter(|r| r.location == "local" && row["location"] == r.location)
        .find_map(|root| {
            let relative = path.strip_prefix(&root.root).ok()?;
            if !root.folder().is_absolute()
                || !relative
                    .components()
                    .all(|c| matches!(c, std::path::Component::Normal(_)))
            {
                return None;
            }
            Some((root.folder(), relative.to_owned()))
        })
}

pub fn libraries(roots: &[Root]) -> Value {
    let mut groups = std::collections::BTreeMap::new();
    for root in roots {
        let group = groups.entry(&root.library_id).or_insert_with(|| {
            json!({
            "id":root.library_id,"name":root.name,"icon":root.location,"roots":[]})
        });
        if let Some(list) = group["roots"].as_array_mut() {
            list.push(json!({"root_id":root.id,"library_id":root.library_id,"root":root.root,"location":root.location,"mount":root.mount}));
        }
    }
    json!({"libraries":groups.into_values().collect::<Vec<_>>()})
}

pub fn sources(roots: &[Root]) -> Value {
    let mut records = vec![];
    let mut offline = vec![];
    for root in roots.iter().filter(|r| r.location == "local") {
        let available = root.folder().is_dir();
        if !available {
            offline.push(&root.id);
        }
        records.push(json!({"location":root.location,"declared":root.root,"resolved":root.folder(),
            "mapped":true,"online":available,"state":if available{"ok"}else{"offline"},"message":""}));
    }
    json!({"ok":true,"sources":records,"offline_roots":offline,"offline":[]})
}

pub fn imports(db: &Connection, roots: &[Root]) -> Result<Value> {
    let entries:Vec<_>=roots.iter().filter(|r|r.location=="local").map(|r|json!({
        "id":r.id,"library_id":r.library_id,"path":r.folder(),"name":r.name,"online":r.folder().is_dir()
    })).collect();
    let jobs = rows(
        db,
        "SELECT id,coalesce(json_extract(result_summary,'$.root_id'),substr(followup_key,16)) root_id,
        CASE WHEN status='pending' AND json_extract(result_summary,'$.paused')=1 THEN 'paused' ELSE status END state,
        coalesce(progress_label,'') label,coalesce(error,'') error,
        progress_current current,progress_total total FROM task_run WHERE task_key='library-import' AND host=?1
        AND (finished_at IS NULL OR (id=(SELECT max(id) FROM task_run WHERE task_key='library-import' AND host=?1)
            AND NOT EXISTS(SELECT 1 FROM task_run WHERE task_key='library-import' AND host=?1 AND finished_at IS NULL)))
        ORDER BY id DESC LIMIT 64",
        &[crate::jobs::HOST.to_owned().into()],
    )?;
    Ok(json!({"editable":cfg!(windows),"native_picker":cfg!(windows),"roots":entries,"jobs":jobs}))
}

pub fn progress(db: &Connection, path: &str) -> Result<Value> {
    let running = rows(
        db,
        "SELECT task_key,status,max(id) run_id FROM task_run
        WHERE host=? AND task_key='library-import' AND status IN ('pending','running') GROUP BY task_key,status",
        &[crate::jobs::HOST.to_owned().into()],
    )?;
    let revision:i64=db.query_row("SELECT coalesce(sum(n),0) FROM ledger_revision WHERE tbl IN ('asset','asset_entity','asset_tag','profile','watch_queue')",[],|r|r.get(0))?;
    let finished:i64=db.query_row("SELECT coalesce(max(id),0) FROM task_run WHERE task_key='library-import' AND finished_at IS NOT NULL",[],|r|r.get(0))?;
    let mut value = json!({"ok":true,"running_tasks":running,"busy":!running.is_empty(),
        "result_versions":{"catalog":revision.to_string(),"library_processing":finished.to_string()}});
    if path == "/api/background-issues" {
        let issues = rows(db, "SELECT task_key AS key,error AS title,finished_at AS since,finished_at AS noticed_at,
            '/tasks' AS href,'任务中心' AS link_label,'error' AS severity
            FROM task_run WHERE status='failed' AND id IN (SELECT max(id) FROM task_run GROUP BY task_key,mutex_key)", &[])?;
        value = json!({"issues":issues});
    }
    Ok(value)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Selection {
    pub path: Option<String>,
    pub library_id: Option<String>,
    pub root_id: Option<String>,
}

fn table<'a>(doc: &'a mut Table, key: &str) -> Result<&'a mut Table> {
    doc.entry(key)
        .or_insert_with(|| T::Table(Table::new()))
        .as_table_mut()
        .ok_or_else(|| "invalid table".into())
}

fn uuid() -> Result<String> {
    let s = random()?;
    Ok(format!(
        "{}-{}-4{}-8{}-{}",
        &s[..8],
        &s[8..12],
        &s[13..16],
        &s[17..20],
        &s[20..32]
    ))
}

pub fn select(settings: &Settings, selection: Selection) -> Result<Root> {
    if !cfg!(windows) {
        return Err("windows ledger writer required".into());
    }
    let mut doc = document(settings)?;
    let root = append(&mut doc, selection)?;
    persist(settings, &doc)?;
    Ok(root)
}

fn append(doc: &mut Table, selection: Selection) -> Result<Root> {
    let existing = configured(doc)?;
    if let Some(id) = selection.root_id {
        return existing
            .into_iter()
            .find(|r| r.location == "local" && r.id == id)
            .ok_or_else(|| "unknown folder".into());
    }
    let raw = selection.path.ok_or("missing folder")?;
    let path = Path::new(raw.trim());
    if !path.is_absolute()
        || !matches!(path.components().next(),Some(std::path::Component::Prefix(p)) if matches!(p.kind(),std::path::Prefix::Disk(_)))
        || !path.is_dir()
    {
        return Err("invalid folder".into());
    }
    let path = path.canonicalize()?;
    let name = path
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or("invalid folder")?;
    let absolute = path
        .to_str()
        .ok_or("invalid path")?
        .trim_start_matches(r"\\?\");
    if absolute.starts_with("UNC\\") || name.chars().count() > 80 {
        return Err("invalid folder".into());
    }
    let key = absolute.to_lowercase();
    for root in &existing {
        let other = root.folder().to_string_lossy().to_lowercase();
        if other == key && root.location == "local" {
            return Ok(root.clone());
        }
        if Path::new(&key).starts_with(&other) || Path::new(&other).starts_with(&key) {
            return Err("overlapping folder".into());
        }
    }
    let media = table(doc, "media")?;
    let libraries = table(media, "library_catalog")?;
    let library_id = match selection.library_id {
        Some(id) if libraries.contains_key(&id) => id,
        Some(_) => return Err("unknown library".into()),
        None => {
            let id = uuid()?;
            let library = table(libraries, &id)?;
            library.insert("name".into(), name.into());
            library.insert("policy".into(), "local".into());
            id
        }
    };
    let label = text(&libraries[&library_id], "name").to_owned();
    let id = uuid()?;
    let entry = table(table(media, "storage_roots")?, &id)?;
    for (key, value) in [
        ("location", "local"),
        ("root", absolute),
        ("mount", ""),
        ("cost", "free"),
        ("library_id", &library_id),
    ] {
        entry.insert(key.into(), value.into());
    }
    let locations = table(media, "locations")?;
    let mut paths = match locations.remove("local") {
        Some(T::String(s)) => vec![T::String(s)],
        Some(T::Array(a)) => a,
        None => vec![],
        _ => return Err("invalid media locations".into()),
    };
    paths.push(absolute.into());
    locations.insert("local".into(), T::Array(paths));
    table(media, "libraries")?.insert(absolute.into(), label.into());
    table(media, "costs")?.insert(absolute.into(), "free".into());
    configured(doc)?
        .into_iter()
        .find(|r| r.id == id)
        .ok_or_else(|| "missing root".into())
}

fn persist(settings: &Settings, doc: &Table) -> Result<()> {
    let mut temp = tempfile::NamedTempFile::new_in(&settings.root)?;
    temp.write_all(toml::to_string(doc)?.as_bytes())?;
    temp.as_file().sync_all()?;
    let path = settings.root.join("config.toml");
    if path.is_file() {
        let mut previous = tempfile::NamedTempFile::new_in(&settings.root)?;
        previous.write_all(&fs::read(&path)?)?;
        previous.as_file().sync_all()?;
        previous.persist(settings.root.join("config.previous.toml"))?;
    }
    temp.persist(path)?;
    Ok(())
}

pub fn start(app: &App, input: Selection) -> Result<Value> {
    let _exclusive = app.imports.lock().map_err(|_| "import unavailable")?;
    app.settings.check_writer()?;
    let root = select(&app.settings, input)?;
    let _turn = app.queue.writes.blocking_lock();
    let db = crate::jobs::enqueue(app, &root)?;
    imports(&db, &roots(&app.settings)?)
}

pub async fn import(State(app): State<App>, Json(input): Json<Selection>) -> Response {
    match tokio::task::spawn_blocking(move || start(&app, input)).await {
        Ok(Ok(value)) => Json(value).into_response(),
        Ok(Err(_)) => StatusCode::BAD_REQUEST.into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}
