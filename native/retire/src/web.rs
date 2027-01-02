//! 原前端与本机 API 共用一个监听。未接管的请求只返回错误，不转给其他进程。
use crate::{Result, access, catalog, ledger, settings::Settings, setup};
use axum::{
    Json, Router,
    body::Body,
    extract::{DefaultBodyLimit, Query, Request, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, Uri, header::*},
    middleware::{self, Next},
    response::{Html, IntoResponse, Redirect, Response},
    routing::{get, post},
};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    io::{self, Write},
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
};
use subtle::ConstantTimeEq;

pub type App = Arc<Server>;
pub type Params = HashMap<String, String>;
pub struct Server {
    pub db: PathBuf,
    pub settings: Settings,
    pub authority: String,
    pub configured: AtomicBool,
    pub credentials: Mutex<()>,
    pub queue: crate::jobs::Queue,
    #[cfg(windows)]
    pub picker: Mutex<()>,
    pub imports: Mutex<()>,
    pub streams: crate::playback::Streams,
    pub memory: Mutex<()>,
    diagnostics: Mutex<std::collections::VecDeque<serde_json::Value>>,
}

pub fn random() -> Result<String> {
    let mut bytes = [0; 32];
    getrandom::fill(&mut bytes).map_err(|_| "random source unavailable")?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect::<String>())
}

pub fn header<'a>(headers: &'a HeaderMap, name: &str) -> &'a str {
    headers
        .get(name)
        .and_then(|h| h.to_str().ok())
        .unwrap_or("")
}

pub fn cookie(headers: &HeaderMap) -> Option<&str> {
    header(headers, "cookie")
        .split(';')
        .find_map(|v| v.trim().strip_prefix("peach_session="))
}

fn public(path: &str) -> bool {
    matches!(
        path,
        "/healthz"
            | "/api/diagnostics/client-error"
            | "/favicon.ico"
            | "/peach-logo-64.png"
            | "/peach-logo-128.png"
            | "/peach-logo.png"
            | "/robots.txt"
            | "/dist/peach-pages.css"
            | "/dist/peach-pages.js"
    ) || path.starts_with("/vendor/inter/")
}

fn page(path: &str) -> bool {
    matches!(
        path,
        "/" | "/tasks"
            | "/settings"
            | "/configuration"
            | "/activity"
            | "/search"
            | "/playlists"
            | "/data-cleanup"
    ) || path.starts_with("/settings/")
        || path
            .strip_prefix("/assets/")
            .is_some_and(|n| n.parse::<u64>().is_ok())
}

async fn guard(State(app): State<App>, req: Request, next: Next) -> Response {
    let path = req.uri().path();
    let host = header(req.headers(), "host");
    let origin = header(req.headers(), "origin");
    let read = matches!(*req.method(), Method::GET | Method::HEAD);
    let same = origin == format!("http://{}", app.authority);
    let configured = app.configured.load(Ordering::Acquire);
    let onboard = matches!(
        path,
        "/setup" | "/api/setup" | "/api/setup/questions" | "/api/setup/mount-dependencies"
    );
    let open = public(path)
        || if configured {
            path == "/login"
        } else {
            onboard || path == "/api/pick-folder"
        };
    let authorized = if host != app.authority
        || (!origin.is_empty() && !same)
        || (!read && !same && (open || !req.headers().contains_key("x-token")))
    {
        return StatusCode::FORBIDDEN.into_response();
    } else if open {
        true
    } else if !configured {
        false
    } else {
        let server = app.clone();
        let headers = req.headers().clone();
        let query = url::form_urlencoded::parse(req.uri().query().unwrap_or_default().as_bytes())
            .find(|(k, v)| k == "t" && !v.is_empty())
            .map(|(_, v)| v.into_owned());
        tokio::task::spawn_blocking(move || {
            if !read && !same {
                let token = access::token(&server.settings)?;
                return Ok(bool::from(
                    token
                        .as_bytes()
                        .ct_eq(header(&headers, "x-token").as_bytes()),
                ));
            }
            access::authorized(&server, &headers, query.as_deref())
        })
        .await
        .is_ok_and(|result| result.unwrap_or(false))
    };
    let mut response = if configured && onboard {
        if path == "/setup" {
            Redirect::to("/").into_response()
        } else {
            StatusCode::CONFLICT.into_response()
        }
    } else if !configured && read && (page(path) || path == "/login") {
        Redirect::to("/setup").into_response()
    } else if !authorized {
        if read && page(path) {
            let mut url = url::form_urlencoded::Serializer::new(String::from("/login?"));
            url.append_pair(
                "next",
                req.uri().path_and_query().map_or("/", |p| p.as_str()),
            );
            Redirect::to(&url.finish()).into_response()
        } else {
            (
                StatusCode::UNAUTHORIZED,
                Json(json!({"detail":"Unauthorized"})),
            )
                .into_response()
        }
    } else {
        next.run(req).await
    };
    let h = response.headers_mut();
    h.entry(CACHE_CONTROL)
        .or_insert(HeaderValue::from_static("no-store"));
    h.insert(
        "x-content-type-options",
        HeaderValue::from_static("nosniff"),
    );
    h.insert("x-frame-options", HeaderValue::from_static("SAMEORIGIN"));
    h.insert(
        "x-robots-tag",
        HeaderValue::from_static("noindex, nofollow, noarchive"),
    );
    h.insert("referrer-policy", HeaderValue::from_static("same-origin"));
    response
}

pub fn safe_next(value: &str) -> &str {
    if value.starts_with('/')
        && !value.starts_with("//")
        && !value.contains('\\')
        && value.bytes().all(|b| b.is_ascii_graphic())
    {
        value
    } else {
        "/"
    }
}

pub fn login_html(target: &str, invalid: bool, mode: &str) -> Html<String> {
    let next = safe_next(target)
        .replace('&', "&amp;")
        .replace('"', "&quot;")
        .replace('<', "&lt;")
        .replace('>', "&gt;");
    Html(format!(
        r#"<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Peach</title>
<link rel="stylesheet" href="/vendor/inter/5.3.0/index.css">
<link rel="stylesheet" href="/dist/peach-pages.css">
<script type="module" src="/dist/peach-pages.js"></script></head><body class="peach-react">
<div id="peach-page" data-page="login" data-mode="{mode}" data-next="{next}" data-invalid="{invalid}"></div></body></html>"#
    ))
}

async fn health(State(app): State<App>, Query(args): Query<Params>) -> Response {
    let configured = app.configured.load(Ordering::Acquire);
    let ok = configured
        && tokio::task::spawn_blocking(move || {
            ledger::reader(&app.db).and_then(|db| ledger::current(&db))
        })
        .await
        .is_ok_and(|r| r.unwrap_or(false));
    if args
        .get("ready")
        .is_some_and(|v| matches!(v.as_str(), "1" | "true"))
    {
        let (ready, _) = peach_service::ready(configured, false, true, ok, ok, None);
        return (
            if ready {
                StatusCode::OK
            } else {
                StatusCode::SERVICE_UNAVAILABLE
            },
            Json(json!({
                "ready":ready,"checks":{"configured":configured,"web":true,"database":ok,"schema":ok},
                "background_deferred":false
            })),
        )
            .into_response();
    }
    Json(json!({"ok":true,"service":"peach-api","configured":configured,"configurable":true,
        "db":if ok {"available"} else {"unavailable"},"ledger_migration":{"state":"idle"},
        "ledger_sync":"disabled","scheme":"http","mdns":"disabled","tunnel":{"enabled":false,"state":"disabled"}})).into_response()
}

static ASSETS: &[(&str, &[u8])] = include!(concat!(env!("OUT_DIR"), "/assets.rs"));

async fn pages(uri: Uri, headers: HeaderMap) -> Response {
    let path = uri.path();
    if let Some(to) = peach_pages::redirect(path, None, uri.query().unwrap_or("")) {
        return Redirect::temporary(&to).into_response();
    }
    if page(path) {
        return Html(peach_pages::shell(
            include_str!("../../../web/index.html"),
            "{}",
            None,
            false,
        ))
        .into_response();
    }
    if path == "/robots.txt" {
        return "User-agent: *\nDisallow: /\n".into_response();
    }
    let brand: &[(&str, &[u8])] = &[
        (
            "/peach-logo-64.png",
            include_bytes!("../../../resources/peach-logo-64.png"),
        ),
        (
            "/peach-logo-128.png",
            include_bytes!("../../../resources/peach-logo-128.png"),
        ),
        (
            "/peach-logo.png",
            include_bytes!("../../../resources/peach-logo.png"),
        ),
        (
            "/favicon.ico",
            include_bytes!("../../../resources/peach.ico"),
        ),
    ];
    let Some((_, bytes)) = ASSETS.iter().chain(brand).find(|(name, _)| *name == path) else {
        return StatusCode::NOT_FOUND.into_response();
    };
    let media = match path.rsplit('.').next().unwrap_or("") {
        "js" => "text/javascript; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "woff2" => "font/woff2",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "ico" => "image/x-icon",
        _ => return StatusCode::NOT_FOUND.into_response(),
    };
    let immutable = path
        .strip_prefix("/dist/")
        .and_then(peach_pages::bundle)
        .is_some_and(|(_, hash)| hash);
    let (gzip, etag, cache) = peach_pages::asset(
        i128::from_be_bytes(Sha256::digest(bytes)[..16].try_into().unwrap_or_default()),
        bytes.len() as u64,
        media.starts_with("text/"),
        header(&headers, "accept-encoding"),
        immutable,
    );
    let mut response = if header(&headers, "if-none-match") == etag {
        StatusCode::NOT_MODIFIED.into_response()
    } else if gzip {
        let mut compressed = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
        match compressed
            .write_all(bytes)
            .and_then(|()| compressed.finish())
        {
            Ok(body) => ([(CONTENT_ENCODING, "gzip")], body).into_response(),
            Err(_) => return StatusCode::INTERNAL_SERVER_ERROR.into_response(),
        }
    } else {
        Body::from(*bytes).into_response()
    };
    let h = response.headers_mut();
    h.insert(CONTENT_TYPE, HeaderValue::from_static(media));
    h.insert(CACHE_CONTROL, HeaderValue::from_static(cache));
    h.insert(VARY, HeaderValue::from_static("Accept-Encoding"));
    if let Ok(value) = etag.parse() {
        h.insert(ETAG, value);
    }
    response
}

/// 只在当前进程保留最近的分类、行号和耗时，浏览器原始消息、堆栈与地址不落盘。
async fn diagnostic(State(app): State<App>, Json(event): Json<serde_json::Value>) -> Response {
    use peach_diag::{ClientRecord, client_record, valid_timing};
    let Some(message) = event["message"].as_str() else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    let kind = event["kind"].as_str().unwrap_or_default();
    let record = match client_record(kind, event["playback"].is_object()) {
        ClientRecord::Context => json!({"kind":"context"}),
        ClientRecord::Timing => {
            let elapsed = event["timing"]["elapsed_ms"].as_f64().unwrap_or_default();
            if !valid_timing(message, elapsed) {
                return StatusCode::BAD_REQUEST.into_response();
            }
            json!({"kind":"performance","phase":message,"elapsed_ms":elapsed})
        }
        ClientRecord::Playback => json!({"kind":"media","code":event["playback"]["code"].as_u64()}),
        ClientRecord::Fault => {
            json!({"kind":"error","line":event["line"].as_u64(),"column":event["column"].as_u64()})
        }
    };
    let Ok(mut records) = app.diagnostics.lock() else {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    if records.len() == 128 {
        records.pop_front();
    }
    records.push_back(record);
    Json(json!({"recorded":true})).into_response()
}

fn routes(app: App) -> Router {
    Router::new()
        .route("/healthz", get(health))
        .route(
            "/api/diagnostics/client-error",
            post(diagnostic).layer(DefaultBodyLimit::max(16 * 1024)),
        )
        .merge(access::routes())
        .merge(crate::jobs::routes())
        .merge(setup::routes())
        .merge(catalog::routes())
        .fallback(get(pages))
        .layer(DefaultBodyLimit::max(64 * 1024))
        .layer(middleware::from_fn_with_state(app.clone(), guard))
        .with_state(app)
}

pub fn serve(
    settings: Settings,
    db: PathBuf,
    host: &str,
    port: u16,
    stop_on_eof: bool,
) -> Result<()> {
    if host != "127.0.0.1" {
        return Err("local service requires 127.0.0.1".into());
    }
    settings.check_writer()?;
    let configured = db.try_exists()?;
    if configured {
        if db.with_file_name("ledger.restore.json").try_exists()?
            || !ledger::current(&ledger::reader(&db)?)?
        {
            return Err("ledger is not ready".into());
        }
        access::Policy::load(&settings, &access::token(&settings)?)?;
    } else if db != settings.database() || !setup::available(&settings.root)? {
        return Err("no ledger in existing data directory".into());
    }
    let listener = peach_service::bind(host, port)?;
    let authority = listener.local_addr()?.to_string();
    listener.set_nonblocking(true)?;
    let app = Arc::new(Server {
        db,
        settings,
        authority,
        configured: AtomicBool::new(configured),
        credentials: Mutex::new(()),
        queue: Default::default(),
        #[cfg(windows)]
        picker: Mutex::new(()),
        imports: Mutex::new(()),
        streams: Default::default(),
        memory: Mutex::new(()),
        diagnostics: Default::default(),
    });
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?
        .block_on(async move {
            let socket = tokio::net::TcpListener::from_std(listener)?;
            let (stop, closed) = tokio::sync::oneshot::channel();
            if stop_on_eof {
                std::thread::spawn(move || {
                    let _ = io::copy(&mut io::stdin().lock(), &mut io::sink());
                    let _ = stop.send(());
                });
            }
            if configured {
                app.queue.acquire(&app.db)?;
            }
            let worker = tokio::spawn(crate::jobs::worker(app.clone()));
            println!("http://{}", app.authority);
            io::stdout().flush()?;
            let result = axum::serve(socket, routes(app.clone()))
                .with_graceful_shutdown(async move {
                    tokio::select! {
                        _ = tokio::signal::ctrl_c() => (),
                        _ = closed, if stop_on_eof => (),
                    }
                })
                .await;
            app.queue.stop();
            worker.await?;
            result?;
            Ok(())
        })
}
