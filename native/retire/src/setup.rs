//! 空目录首启。先在同卷临时目录准备可用的账本、设置与访问策略。
use crate::{
    Result, access, ledger,
    library::{self, Selection},
    settings::Settings,
    web::{App, header, random},
};
use axum::{
    Json, Router,
    extract::State,
    http::{HeaderMap, StatusCode},
    response::{Html, IntoResponse, Response},
    routing::{get, post},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    fs,
    io::{ErrorKind, Write},
    path::Path,
    sync::atomic::Ordering,
};

pub fn available(root: &Path) -> Result<bool> {
    if root.is_symlink() || root.file_name().is_none() {
        return Ok(false);
    }
    match fs::read_dir(root) {
        Ok(mut entries) => Ok(entries.next().is_none()),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(true),
        Err(e) => Err(e.into()),
    }
}

async fn setup() -> Html<&'static str> {
    Html(
        r#"<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Peach</title>
<link rel="stylesheet" href="/vendor/inter/5.3.0/index.css">
<link rel="stylesheet" href="/dist/peach-pages.css"><script type="module" src="/dist/peach-pages.js"></script>
</head><body class="peach-react"><div id="peach-page" data-page="setup"></div></body></html>"#,
    )
}

async fn questions(State(app): State<App>) -> Json<Value> {
    let port = app.authority.rsplit_once(':').map_or("8900", |(_, p)| p);
    let question = |key: &str, label: &str, kind: &str, default: String| {
        json!({
            "key":key,"label":label,"default":default,"help":[],"prefix":"","suffix":"","advanced":false,"required":true,"input":kind
        })
    };
    Json(
        json!({"docker":false,"windows":cfg!(windows),"standalone":true,"questions":[
        question("data_root","数据目录","folder",app.settings.root.to_string_lossy().into_owned()),
        question("media_dir","媒体目录","folders",String::new()),
        question("port","端口","number",port.into())
    ],"media_sources":[{"value":"local","label":"本机"}],"media_source_default":"local",
        "media_root":null,"cloud":{"help":"","link":{"url":"","label":""},"dependencies":[]},
        "access_enabled":false,"scan_now":true,"history_guide":false}),
    )
}

#[derive(Deserialize)]
struct Folder {
    path: String,
    location: String,
    #[serde(default)]
    cost: String,
    #[serde(default)]
    library_policy: String,
}

#[derive(Deserialize)]
struct Submission {
    data_root: String,
    media_dir: Vec<Folder>,
    skip_media: bool,
    access_enabled: bool,
    #[serde(default)]
    access_password: String,
    #[serde(default)]
    access_confirm: String,
    scan_now: bool,
    #[serde(default)]
    host: String,
    port: String,
}

fn publish(root: &Path, stage: &Settings) -> Result<()> {
    if !available(root)? {
        return Err("data directory changed".into());
    }
    if !root.try_exists()? {
        fs::rename(&stage.root, root)?;
    } else {
        // 保留用户预先建好的空目录与权限。每个文件以不覆盖方式发布。
        for name in [
            "database/ledger.db",
            "secrets/auth-token",
            "secrets/access.json",
            "config.toml",
        ] {
            let destination = root.join(name);
            let parent = destination.parent().ok_or("missing data directory")?;
            fs::create_dir_all(parent)?;
            let mut file = tempfile::NamedTempFile::new_in(parent)?;
            std::io::copy(&mut fs::File::open(stage.root.join(name))?, &mut file)?;
            file.as_file().sync_all()?;
            file.persist_noclobber(&destination)?;
        }
    }
    Ok(())
}

fn prepare(app: &App, input: Submission, agent: &str) -> Result<Response> {
    let _guard = app.credentials.lock().map_err(|_| "setup unavailable")?;
    if peach_auth::setup(app.configured.load(Ordering::Acquire), false, true, true) != "allow" {
        return Ok(StatusCode::CONFLICT.into_response());
    }
    let root = &app.settings.root;
    let port = app.authority.rsplit_once(':').ok_or("missing port")?.1;
    if !available(root)?
        || root != Path::new(&input.data_root)
        || !matches!(input.host.as_str(), "" | "1" | "127.0.0.1")
        || input.port != port
        || input.skip_media != input.media_dir.is_empty()
        || input.media_dir.len() > 32
        || input.access_enabled
            && (input.access_password != input.access_confirm || input.access_password.is_empty())
    {
        return Err("invalid local setup".into());
    }
    let parent = root.parent().ok_or("no data parent")?;
    fs::create_dir_all(parent)?;
    let temp = tempfile::Builder::new()
        .prefix(".peach-setup-")
        .tempdir_in(parent)?;
    let stage = Settings::empty(temp.path().to_path_buf());
    let mut file = fs::File::create_new(stage.root.join("config.toml"))?;
    writeln!(
        file,
        "[server]\nhost = \"127.0.0.1\"\nport = {port}\n\n[media.locations]"
    )?;
    file.sync_all()?;
    drop(file);
    let mut selected = vec![];
    for folder in input.media_dir {
        if folder.location != "local"
            || !matches!(folder.cost.as_str(), "" | "free")
            || !matches!(folder.library_policy.as_str(), "" | "local")
        {
            return Err("unsupported location".into());
        }
        let chosen = library::select(
            &stage,
            Selection {
                path: Some(folder.path),
                root_id: None,
                library_id: None,
            },
        )?;
        if !selected.contains(&chosen.id) {
            selected.push(chosen.id);
        }
    }
    let policy = access::Policy::new(if input.access_enabled {
        &input.access_password
    } else {
        ""
    })?;
    let secrets = stage.directory("secrets");
    fs::create_dir(&secrets)?;
    for (name, bytes) in [
        ("access.json", serde_json::to_vec(&policy)?),
        ("auth-token", random()?.into_bytes()),
    ] {
        let mut file = tempfile::NamedTempFile::new_in(&secrets)?;
        file.write_all(&bytes)?;
        file.as_file().sync_all()?;
        file.persist_noclobber(secrets.join(name))?;
    }
    ledger::initialize(&stage.database())?;
    publish(root, &stage)?;
    app.queue.acquire(&app.db)?;
    app.configured.store(true, Ordering::Release);
    let mut scan = false;
    if input.scan_now {
        for id in selected {
            scan |= library::start(
                app,
                Selection {
                    root_id: Some(id),
                    library_id: None,
                    path: None,
                },
            )
            .is_ok();
        }
    }
    let mut response = Json(
        json!({"skip_media":input.skip_media,"url":format!("http://{}/",app.authority),
        "scan_requested":scan,"history_guide":false,"standalone":true,"redirect":"/","facts":[]}),
    )
    .into_response();
    if policy.mode == "password" {
        access::issue(app, &policy, agent, 30, &mut response)?;
    }
    Ok(response)
}

async fn submit(
    State(app): State<App>,
    headers: HeaderMap,
    Json(input): Json<Submission>,
) -> Response {
    match tokio::task::spawn_blocking(move || prepare(&app, input, header(&headers, "user-agent")))
        .await
    {
        Ok(Ok(response)) => response,
        Ok(Err(_)) => (
            StatusCode::BAD_REQUEST,
            Json(json!({"error":"请检查本机目录、端口和访问设置。"})),
        )
            .into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

async fn pick(State(app): State<App>, Json(input): Json<Value>) -> Response {
    if !(matches!(input["purpose"].as_str(), Some("media" | "data")) && input["start"] == true
        || input["purpose"].is_null()
            && input["initial"].is_string()
            && app.configured.load(Ordering::Acquire))
    {
        return StatusCode::BAD_REQUEST.into_response();
    }
    if input["purpose"] == "data" {
        return Json(json!({"mode":"manual","path":app.settings.root,"editable":false}))
            .into_response();
    }
    #[cfg(windows)]
    {
        match tokio::task::spawn_blocking(move || {
            let _guard = app.picker.try_lock().ok()?;
            Some(rfd::FileDialog::new().pick_folder())
        })
        .await
        {
            Ok(Some(path)) => Json(json!({"path":path})).into_response(),
            _ => StatusCode::CONFLICT.into_response(),
        }
    }
    #[cfg(not(windows))]
    StatusCode::NOT_IMPLEMENTED.into_response()
}

pub fn routes() -> Router<App> {
    Router::new()
        .route("/setup", get(setup))
        .route("/api/setup/questions", get(questions))
        .route(
            "/api/setup/mount-dependencies",
            get(|| async { Json(json!({"dependencies":[]})) }),
        )
        .route("/api/setup", post(submit))
        .route("/api/pick-folder", post(pick))
}
