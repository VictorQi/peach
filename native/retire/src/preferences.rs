//! 媒体读取策略与本机能力。坏配置不得自行开启媒体读取。
use crate::{Result, playback::write_file, web::App};
use axum::{
    Json,
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde_json::{Value, json};
use std::{fs, io::ErrorKind};

const MEDIA: &str = "media-processing.json";
const TIMELINE: &str = "timeline-thumbnails.json";

fn read(app: &App, name: &str) -> Value {
    match fs::read(app.settings.directory("state").join(name)) {
        Ok(data) => serde_json::from_slice(&data).unwrap_or_default(),
        Err(err) if err.kind() == ErrorKind::NotFound => json!({"metadata_only":false}),
        Err(_) => Value::Null,
    }
}

pub fn media(app: &App) -> Value {
    let data = read(app, MEDIA);
    let acceleration = |key: &str| {
        if data[key] == "software" {
            "software"
        } else {
            "auto"
        }
    };
    let height = data["playback_max_height"]
        .as_i64()
        .filter(|v| matches!(v, 1080 | 720 | 480))
        .unwrap_or(0);
    json!({"metadata_only":data["metadata_only"]!=false,"playback_max_height":height,
        "preview_acceleration":acceleration("preview_acceleration"),"playback_acceleration":acceleration("playback_acceleration")})
}

pub fn thumbnails(app: &App) -> Value {
    let data = read(app, TIMELINE);
    let mode = data["mode"]
        .as_str()
        .filter(|s| matches!(*s, "precise" | "coarse") && media(app)["metadata_only"] == false)
        .unwrap_or("off");
    json!({"mode":mode,"modes":["off","precise","coarse"],"intervals":{"precise":10,"coarse":30},"status":"idle","available":false})
}

fn update(app: &App, patch: Value) -> Result<Value> {
    let _guard = app.memory.lock().map_err(|_| "preferences unavailable")?;
    app.settings.check_writer()?;
    let mut input = read(app, MEDIA);
    if !input.is_object() {
        input = json!({"metadata_only":true});
    }
    let changes = patch
        .as_object()
        .filter(|v| !v.is_empty())
        .ok_or("missing preferences")?;
    for (key, value) in changes {
        let valid = match key.as_str() {
            "metadata_only" => value.is_boolean(),
            "preview_acceleration" | "playback_acceleration" => {
                matches!(value.as_str(), Some("auto" | "software"))
            }
            "playback_max_height" => matches!(value.as_i64(), Some(0 | 1080 | 720 | 480)),
            _ => false,
        };
        if !valid {
            return Err("invalid media preferences".into());
        }
        input[key] = value.clone();
    }
    let dir = app.settings.directory("state");
    write_file(&dir.join(MEDIA), &serde_json::to_vec(&input)?)?;
    if input["metadata_only"] == true {
        write_file(&dir.join(TIMELINE), br#"{"mode":"off"}"#)?;
    }
    Ok(media(app))
}

pub async fn save(State(app): State<App>, Json(body): Json<Value>) -> Response {
    match tokio::task::spawn_blocking(move || update(&app, body)).await {
        Ok(Ok(value)) => Json(value).into_response(),
        Ok(Err(_)) => StatusCode::BAD_REQUEST.into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

pub fn updates() -> Value {
    let version = env!("CARGO_PKG_VERSION");
    json!({"runtime":{"version":version,"build_id":concat!("peach-retire-",env!("CARGO_PKG_VERSION"))},
        "release":{"current_version":version,"latest_version":null,"channel":"本地试用","installation":"便携包",
          "installation_code":"standalone","state":"unavailable","message":"此包不支持自动更新。","release_url":"","in_app_update":false},
        "update_job":{"state":"idle","progress":0},"userscript":{"version":"","minimum_version":"","install_url":""},
        "repairs":{"state":"idle","available":false,"enabled":false,"items":[]},"ledger_migration":{"state":"idle"}})
}
