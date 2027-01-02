//! 设置页用相同的目录身份添加文件夹。先核对整份表单，再发布新配置并仅扫描新增的根。
use super::{Root, Selection, append, configured, document, persist, table, text};
use crate::{Result, jobs, web::App};
use axum::{
    Json,
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use peach_catalog::roots::{Declarations, Fields, Library};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use toml::{Table, Value as T};

fn revision(doc: &Table) -> Result<String> {
    Ok(Sha256::digest(toml::to_string(doc)?.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect())
}

fn port(app: &App) -> Result<u16> {
    Ok(app.authority.parse::<std::net::SocketAddr>()?.port())
}

pub fn read(app: &App) -> Result<Value> {
    let doc = document(&app.settings)?;
    let roots = configured(&doc)?;
    let mut sources = vec![];
    for root in &roots {
        let media = &doc["media"];
        let library = &media["library_catalog"][&root.library_id];
        let entry = &media["storage_roots"][&root.id];
        let path = root.folder();
        let policy = text(library, "policy");
        sources.push(json!({
            "root_id":root.id, "root":root.root, "path":path, "location":root.location,
            "online":root.location=="local" && path.is_dir(), "transport":"filesystem",
            "cost":text(entry,"cost"), "library_id":root.library_id, "library":root.name,
            "library_color":text(library,"color"), "library_icon":text(library,"icon"),
            "library_stages":text(library,"stages"),
            "library_policy":if policy.is_empty() {"auto"} else {policy}
        }));
    }
    let directories: Vec<_> = sources.iter().map(|r| &r["path"]).collect();
    let count = roots
        .iter()
        .map(|r| &r.library_id)
        .collect::<std::collections::HashSet<_>>()
        .len();
    let editable = cfg!(windows)
        && roots
            .iter()
            .all(|r| r.location == "local" && r.mount.is_empty());
    Ok(json!({
       "revision":revision(&doc)?, "media_dirs":directories, "media_sources":sources,
       "editable":editable, "notice":if editable {""} else {"此处只能添加本机文件夹。"},
       "library_count":count, "port":port(app)?, "port_editable":false, "windows":cfg!(windows), "facts":[]
    }))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Form {
    revision: String,
    media_dirs: Vec<String>,
    media_sources: Vec<Row>,
    scan_now: bool,
    port: String,
}

#[derive(Deserialize)]
struct Row {
    #[serde(default)]
    root_id: String,
    root: String,
    path: String,
    transport: String,
    location: String,
    cost: String,
    library_id: String,
    library: String,
    library_color: String,
    library_icon: String,
    library_policy: String,
    library_stages: String,
}

fn identity(id: &str) -> bool {
    id.len() == 36
        && id.bytes().enumerate().all(|(i, ch)| {
            if matches!(i, 8 | 13 | 18 | 23) {
                ch == b'-'
            } else {
                ch.is_ascii_hexdigit()
            }
        })
}

fn definition(row: &Row, name: &str) -> Result<Library> {
    let fields = Fields::from([
        ("name".into(), row.library.clone()),
        ("icon".into(), row.library_icon.clone()),
        ("color".into(), row.library_color.clone()),
        ("policy".into(), row.library_policy.clone()),
        ("stages".into(), row.library_stages.clone()),
    ]);
    let value = Library::edit(&fields, &Fields::new(), name)?;
    let color = &value.color;
    if value.name.is_empty()
        || value.name.chars().count() > 80
        || value.name.chars().any(char::is_control)
        || !matches!(value.policy.as_str(), "" | "local" | "custom")
        || (!color.is_empty()
            && (!(2..=16).contains(&color.len()) || !color.bytes().all(|c| c.is_ascii_lowercase())))
        || !matches!(
            value.icon.as_str(),
            "" | "hard-drive"
                | "database"
                | "heart"
                | "star"
                | "tags"
                | "115"
                | "pikpak"
                | "heart-hand"
                | "flame"
                | "cherry"
                | "gem"
                | "crown"
                | "shirt"
                | "footprints"
                | "flower"
                | "venetian-mask"
                | "hand"
                | "bed-double"
                | "moon"
                | "sparkles"
                | "camera"
                | "video"
                | "lollipop"
                | "candy"
                | "banana"
                | "droplets"
                | "venus"
                | "mars"
                | "venus-and-mars"
                | "ribbon"
                | "graduation-cap"
                | "stethoscope"
                | "glasses"
                | "rabbit"
                | "paw-print"
                | "dumbbell"
                | "bath"
                | "key-round"
                | "wine"
                | "cigarette"
                | "film"
                | "image"
                | "gamepad-2"
        )
    {
        return Err("invalid library".into());
    }
    Ok(value)
}

fn apply(doc: &mut Table, form: &Form) -> Result<Vec<Root>> {
    let previous = configured(doc)?;
    let mut declared = Declarations::default();
    let mut added = vec![];
    let mut matched = 0;
    if !cfg!(windows)
        || form.media_sources.len() != form.media_dirs.len()
        || previous
            .iter()
            .any(|r| r.location != "local" || !r.mount.is_empty())
    {
        return Err("cannot update non-local roots".into());
    }
    for (path, row) in form.media_dirs.iter().zip(&form.media_sources) {
        if path != &row.path
            || row.location != "local"
            || row.transport != "filesystem"
            || !matches!(row.cost.as_str(), "free" | "metered")
            || !identity(&row.library_id)
        {
            return Err("invalid local directory".into());
        }
        let mut root = if row.root_id.is_empty() {
            let media = table(doc, "media")?;
            let groups = table(media, "library_catalog")?;
            table(groups, &row.library_id)?;
            let next = append(
                doc,
                Selection {
                    path: Some(path.clone()),
                    root_id: None,
                    library_id: Some(row.library_id.clone()),
                },
            )?;
            if previous.iter().any(|r| r.id == next.id) || next.library_id != row.library_id {
                return Err("duplicate root".into());
            }
            added.push(next.id.clone());
            next
        } else {
            let saved = previous
                .iter()
                .find(|r| r.id == row.root_id)
                .ok_or("unknown root")?;
            if saved.root != row.root || &saved.root != path || saved.library_id != row.library_id {
                return Err("directory identity changed".into());
            }
            matched += 1;
            saved.clone()
        };
        declared.claim(&root.id)?;
        let fallback = std::path::Path::new(&root.root)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("");
        let library = definition(
            row,
            if root.name.is_empty() {
                fallback
            } else {
                &root.name
            },
        )?;
        declared.assign(&row.library_id, library.clone())?;
        root.name.clone_from(&library.name);
        let media = table(doc, "media")?;
        let item = table(table(media, "library_catalog")?, &row.library_id)?;
        for (key, value) in [
            ("name", library.name),
            ("icon", library.icon.clone()),
            ("color", library.color),
            ("policy", library.policy),
            ("stages", library.stages.unwrap_or_default()),
        ] {
            if value.is_empty() {
                item.remove(key);
            } else {
                item.insert(key.into(), T::String(value));
            }
        }
        table(table(media, "storage_roots")?, &root.id)?
            .insert("cost".into(), row.cost.clone().into());
        table(media, "libraries")?.insert(root.root.clone(), root.name.into());
        table(media, "costs")?.insert(root.root.clone(), row.cost.clone().into());
        let icons = table(media, "library_icons")?;
        if library.icon.is_empty() {
            icons.remove(&root.root);
        } else {
            icons.insert(root.root, library.icon.into());
        }
    }
    if matched != previous.len() {
        return Err("existing directories must be preserved".into());
    }
    Ok(configured(doc)?
        .into_iter()
        .filter(|r| added.is_empty() || added.contains(&r.id))
        .collect())
}

fn update(app: &App, form: Form) -> Result<Response> {
    let _guard = app
        .imports
        .lock()
        .map_err(|_| "configuration unavailable")?;
    app.settings.check_writer()?;
    let mut doc = document(&app.settings)?;
    if revision(&doc)? != form.revision || port(app)?.to_string() != form.port {
        return Ok(StatusCode::CONFLICT.into_response());
    }
    let queue = apply(&mut doc, &form)?;
    let _turn = app.queue.writes.blocking_lock();
    if revision(&document(&app.settings)?)? != form.revision {
        return Ok(StatusCode::CONFLICT.into_response());
    }
    persist(&app.settings, &doc)?;
    if form.scan_now {
        for root in &queue {
            jobs::enqueue(app, root)?;
        }
    }
    Ok(
        Json(json!({"saved":true,"restart_required":false,"url":"/","revision":revision(&doc)?}))
            .into_response(),
    )
}

pub async fn save(State(app): State<App>, Json(form): Json<Form>) -> Response {
    match tokio::task::spawn_blocking(move || update(&app, form)).await {
        Ok(Ok(value)) => value,
        Ok(Err(_)) => (
            StatusCode::BAD_REQUEST,
            Json(json!({"error":"请保留原有目录，检查新增目录是否可用且没有重叠。"})),
        )
            .into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}
