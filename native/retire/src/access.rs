//! 读取原机访问策略。设备记录只存随机会话的带密钥摘要，改密码或撤销后立即失效。
use crate::{
    Result,
    settings::Settings,
    web::{App, cookie, header, login_html, random, safe_next},
};
use axum::{
    Form, Json, Router,
    extract::{Query, State},
    http::{HeaderMap, HeaderValue, StatusCode, header::SET_COOKIE},
    response::{IntoResponse, Redirect, Response},
    routing::{get, post},
};
use hmac::{Hmac, KeyInit, Mac};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::Sha256;
use std::{
    collections::BTreeMap,
    fs,
    io::Write,
    path::{Path, PathBuf},
    time::SystemTime,
};
use subtle::ConstantTimeEq;

#[derive(Serialize, Deserialize)]
pub struct Policy {
    pub mode: String,
    pub revision: String,
    key: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    salt: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    hash: String,
}

pub fn token(settings: &Settings) -> Result<String> {
    let raw = match std::env::var("PEACH_TOKEN") {
        Ok(value) => value,
        Err(_) => fs::read_to_string(settings.directory("secrets").join("auth-token"))?,
    };
    let value = raw.trim();
    if value.is_empty() {
        return Err("missing local access token".into());
    }
    Ok(value.into())
}

fn now() -> Result<u64> {
    Ok(SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)?
        .as_secs())
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn digest(input: &str, salt: &str) -> Result<String> {
    if salt.len() != 32 || !salt.is_ascii() {
        return Err("invalid access policy".into());
    }
    let salt = (0..32)
        .step_by(2)
        .map(|i| u8::from_str_radix(&salt[i..i + 2], 16))
        .collect::<std::result::Result<Vec<_>, _>>()?;
    let mut bytes = [0; 32];
    let params = scrypt::Params::new(15, 8, 1).map_err(|_| "invalid password parameters")?;
    scrypt::scrypt(input.as_bytes(), &salt, &params, &mut bytes)
        .map_err(|_| "password verification failed")?;
    Ok(hex(&bytes))
}

impl Policy {
    pub fn new(password: &str) -> Result<Self> {
        let mut policy = Self {
            mode: "open".into(),
            revision: random()?[..32].into(),
            key: random()?,
            salt: String::new(),
            hash: String::new(),
        };
        if !password.is_empty() {
            if !(8..=256).contains(&password.chars().count()) {
                return Err("invalid password length".into());
            }
            policy.mode = "password".into();
            policy.salt = random()?[..32].into();
            policy.hash = digest(password, &policy.salt)?;
        }
        Ok(policy)
    }

    pub fn load(settings: &Settings, token: &str) -> Result<Self> {
        let path = settings.directory("secrets").join("access.json");
        let policy: Self = match fs::read(&path) {
            Ok(bytes) => serde_json::from_slice(&bytes)?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound && !path.is_symlink() => {
                return Ok(Self {
                    mode: "legacy".into(),
                    revision: "legacy".into(),
                    key: token.into(),
                    salt: String::new(),
                    hash: String::new(),
                });
            }
            Err(e) => return Err(e.into()),
        };
        if policy.key.is_empty()
            || policy.revision.is_empty()
            || !matches!(policy.mode.as_str(), "open" | "password")
            || policy.mode == "password"
                && (policy.salt.len() != 32
                    || policy.hash.len() != 64
                    || !policy
                        .salt
                        .bytes()
                        .chain(policy.hash.bytes())
                        .all(|b| b.is_ascii_hexdigit()))
        {
            return Err("invalid access policy".into());
        }
        Ok(policy)
    }

    fn session_key(&self, value: &str) -> Result<String> {
        let mut mac = Hmac::<Sha256>::new_from_slice(self.key.as_bytes())
            .map_err(|_| "invalid session key")?;
        mac.update(b"peach-local-session\0");
        mac.update(self.revision.as_bytes());
        mac.update(value.as_bytes());
        Ok(hex(&mac.finalize().into_bytes()))
    }

    fn verify(&self, supplied: &str, api: &str) -> Result<bool> {
        if supplied.chars().count() > 256 {
            return Ok(false);
        }
        if !api.is_empty() && bool::from(supplied.as_bytes().ct_eq(api.as_bytes())) {
            return Ok(true);
        }
        Ok(self.mode == "password"
            && bool::from(
                self.hash
                    .as_bytes()
                    .ct_eq(digest(supplied, &self.salt)?.as_bytes()),
            ))
    }
}

#[derive(Serialize, Deserialize)]
struct Record {
    id: String,
    device: String,
    network: String,
    remote: bool,
    created_at: u64,
    last_seen: u64,
    expires: u64,
    legacy: bool,
}

#[derive(Serialize, Deserialize)]
struct Sessions {
    revision: String,
    sessions: BTreeMap<String, Record>,
    revoked: BTreeMap<String, u64>,
}

fn path(app: &App) -> PathBuf {
    app.settings
        .directory("secrets")
        .join("browser-sessions.json")
}

impl Sessions {
    fn load(path: &Path, revision: &str) -> Result<Self> {
        let empty = || Self {
            revision: revision.into(),
            sessions: BTreeMap::new(),
            revoked: BTreeMap::new(),
        };
        match fs::read(path) {
            Ok(raw) => {
                let mut all: Self = serde_json::from_slice(&raw)?;
                if all.revision != revision {
                    return Ok(empty());
                }
                let time = now()?;
                all.revoked.retain(|_, expiry| *expiry > time);
                all.sessions
                    .retain(|key, r| r.expires > time && !all.revoked.contains_key(key));
                Ok(all)
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(empty()),
            Err(e) => Err(e.into()),
        }
    }
    fn save(&self, path: &Path) -> Result<()> {
        let mut file =
            tempfile::NamedTempFile::new_in(path.parent().ok_or("missing secrets directory")?)?;
        file.write_all(&serde_json::to_vec(self)?)?;
        file.as_file().sync_all()?;
        file.persist(path)?;
        Ok(())
    }
}

fn locked(app: &App) -> Result<fs::File> {
    let path = path(app).with_extension("lock");
    fs::create_dir_all(path.parent().ok_or("invalid session path")?)?;
    let file = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(path)?;
    file.try_lock()?;
    Ok(file)
}

pub fn authorized(app: &App, headers: &HeaderMap, query: Option<&str>) -> Result<bool> {
    let api = token(&app.settings)?;
    let policy = Policy::load(&app.settings, &api)?;
    if policy.mode == "open" {
        return Ok(true);
    }
    let value = query.unwrap_or_else(|| header(headers, "x-token"));
    if bool::from(api.as_bytes().ct_eq(value.as_bytes())) {
        return Ok(true);
    }
    if policy.mode == "legacy"
        && header(headers, "cookie").split(';').any(|s| {
            s.trim()
                .strip_prefix("tok=")
                .is_some_and(|v| bool::from(api.as_bytes().ct_eq(v.as_bytes())))
        })
    {
        return Ok(true);
    }
    let Some(value) = cookie(headers).filter(|s| s.len() == 64) else {
        return Ok(false);
    };
    let key = policy.session_key(value)?;
    let time = now()?;
    let sessions = Sessions::load(&path(app), &policy.revision)?;
    let action = peach_auth::session(
        false,
        sessions.revoked.contains_key(&key),
        sessions
            .sessions
            .get(&key)
            .map(|r| (r.expires > time, time.saturating_sub(r.last_seen) >= 60)),
    );
    if action == "touch"
        && let Ok(_lock) = locked(app)
    {
        let mut store = Sessions::load(&path(app), &policy.revision)?;
        let Some(row) = store.sessions.get_mut(&key) else {
            return Ok(false);
        };
        row.last_seen = time;
        store.save(&path(app))?;
    }
    Ok(matches!(action, "keep" | "touch"))
}

fn device(agent: &str) -> String {
    let browser = [
        ("Edg/", "Edge"),
        ("OPR/", "Opera"),
        ("Firefox/", "Firefox"),
        ("Chrome/", "Chrome"),
        ("Safari/", "Safari"),
    ];
    let system = [
        ("Windows", "Windows"),
        ("Android", "Android"),
        ("iPhone", "iPhone"),
        ("Macintosh", "macOS"),
        ("Linux", "Linux"),
    ];
    [browser, system]
        .iter()
        .filter_map(|marks| {
            marks
                .iter()
                .find(|(mark, _)| agent.contains(mark))
                .map(|(_, name)| *name)
        })
        .collect::<Vec<_>>()
        .join(" · ")
}

pub fn issue(
    app: &App,
    policy: &Policy,
    agent: &str,
    days: u32,
    response: &mut Response,
) -> Result<()> {
    let seconds = peach_auth::lifetime(days).ok_or("invalid expiry")?;
    let value = random()?;
    let time = now()?;
    let _lock = locked(app)?;
    let mut store = Sessions::load(&path(app), &policy.revision)?;
    if store.sessions.len() >= 200 {
        return Err("session limit reached".into());
    }
    store.sessions.insert(
        policy.session_key(&value)?,
        Record {
            id: random()?[..16].into(),
            device: device(agent),
            network: "loopback".into(),
            remote: false,
            created_at: time,
            last_seen: time,
            expires: time + u64::from(seconds),
            legacy: false,
        },
    );
    store.save(&path(app))?;
    let age = if days > 0 {
        format!("; Max-Age={seconds}")
    } else {
        String::new()
    };
    response.headers_mut().insert(
        SET_COOKIE,
        HeaderValue::from_str(&format!(
            "peach_session={value}; Path=/; HttpOnly; SameSite=Strict{age}"
        ))?,
    );
    Ok(())
}

#[derive(Deserialize)]
struct Login {
    token: String,
    #[serde(default)]
    days: u32,
    #[serde(default)]
    next: String,
}

async fn work(f: impl FnOnce() -> Result<Response> + Send + 'static) -> Response {
    match tokio::task::spawn_blocking(f).await {
        Ok(Ok(response)) => response,
        _ => StatusCode::SERVICE_UNAVAILABLE.into_response(),
    }
}

async fn login(State(app): State<App>, headers: HeaderMap, Form(input): Form<Login>) -> Response {
    if input.days > 365 {
        return StatusCode::BAD_REQUEST.into_response();
    }
    work(move || {
        let Ok(_guard) = app.credentials.try_lock() else {
            return Ok(StatusCode::TOO_MANY_REQUESTS.into_response());
        };
        let api = token(&app.settings)?;
        let policy = Policy::load(&app.settings, &api)?;
        let mut response = Redirect::to(safe_next(&input.next)).into_response();
        if policy.mode != "open" {
            if !policy.verify(&input.token, &api)? {
                return Ok((
                    StatusCode::UNAUTHORIZED,
                    login_html(&input.next, true, &policy.mode),
                )
                    .into_response());
            }
            issue(
                &app,
                &policy,
                header(&headers, "user-agent"),
                input.days,
                &mut response,
            )?;
        }
        Ok(response)
    })
    .await
}

async fn form(State(app): State<App>, Query(q): Query<crate::web::Params>) -> Response {
    work(move || {
        let policy = Policy::load(&app.settings, &token(&app.settings)?)?;
        let target = q.get("next").map_or("/", String::as_str);
        if policy.mode == "open" {
            return Ok(Redirect::to(safe_next(target)).into_response());
        }
        Ok(login_html(target, false, &policy.mode).into_response())
    })
    .await
}

fn devices(app: App, headers: HeaderMap, revoke: Option<Value>) -> Result<Response> {
    let _lock = locked(&app)?;
    let policy = Policy::load(&app.settings, &token(&app.settings)?)?;
    let mut store = Sessions::load(&path(&app), &policy.revision)?;
    let current = policy.session_key(cookie(&headers).unwrap_or(""))?;
    let mut removed = 0;
    if let Some(request) = revoke {
        if request["revision"] != policy.revision {
            return Ok(StatusCode::CONFLICT.into_response());
        }
        let id = request["id"].as_str();
        let others = request["scope"] == "others";
        if others == id.is_some() || !others && id.is_none_or(|s| s.len() != 16) {
            return Ok(StatusCode::BAD_REQUEST.into_response());
        }
        if store
            .sessions
            .get(&current)
            .is_some_and(|row| Some(row.id.as_str()) == id)
        {
            return Ok(StatusCode::BAD_REQUEST.into_response());
        }
        let records: Vec<_> = store
            .sessions
            .iter()
            .map(|(k, r)| (k == &current, Some(r.id.as_str()) == id))
            .collect();
        let mut remove = vec![];
        for index in peach_auth::revoke(others, &records) {
            if let Some(key) = store.sessions.keys().nth(index) {
                remove.push(key.clone());
            }
        }
        removed = remove.len();
        if removed == 0 && !others {
            return Ok(StatusCode::NOT_FOUND.into_response());
        }
        for key in remove {
            if let Some(row) = store.sessions.remove(&key)
                && row.legacy
            {
                store.revoked.insert(key, row.expires);
            }
        }
        store.save(&path(&app))?;
    }
    let mut rows = vec![];
    for (key, row) in store.sessions {
        let mut value = serde_json::to_value(row)?;
        value["current"] = json!(key == current);
        rows.push(value);
    }
    rows.sort_by_key(|r| std::cmp::Reverse((r["current"] == true, r["last_seen"].as_u64())));
    Ok(Json(
        json!({"manageable":true,"revision":policy.revision,"sessions":rows,"removed":removed}),
    )
    .into_response())
}

pub fn routes() -> Router<App> {
    Router::new().route("/login",get(form).post(login))
        .route("/api/configuration/access/sessions",get(|State(app),headers|async move{work(move||devices(app,headers,None)).await}))
        .route("/api/configuration/access/sessions/revoke",post(|State(app),headers,Json(body)|async move{work(move||devices(app,headers,Some(body))).await}))
}
