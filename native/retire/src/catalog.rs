//! 使用原账本的只读事务生成首页、筛选、详情和播放响应。
use crate::{
    Result, ledger, library, playback,
    web::{App, Params},
};
use axum::{
    Json, Router,
    body::Body,
    extract::{Query, State},
    http::{HeaderMap, StatusCode, Uri, header::*},
    response::{IntoResponse, Response},
    routing::get,
};
use rusqlite::{
    Connection, params_from_iter,
    types::{Value as Sql, ValueRef},
};
use serde_json::{Value, json};
use tokio::io::{AsyncReadExt, AsyncSeekExt};
use tokio_util::io::ReaderStream;

pub fn routes() -> Router<App> {
    Router::new()
        .merge(playback::routes())
        .route("/api/{*path}", get(api))
        .route("/api/library-imports", get(api).post(library::import))
        .route("/stream", get(stream))
}

pub fn rows(db: &Connection, sql: &str, args: &[Sql]) -> Result<Vec<Value>> {
    let mut statement = db.prepare(sql)?;
    let mut cursor = statement.query(params_from_iter(args))?;
    let mut output = vec![];
    while let Some(row) = cursor.next()? {
        let mut item = json!({});
        for (i, key) in row.as_ref().column_names().enumerate() {
            item[key] = match row.get_ref(i)? {
                ValueRef::Integer(n) => json!(n),
                ValueRef::Real(n) => json!(n),
                ValueRef::Text(s) => json!(std::str::from_utf8(s)?),
                ValueRef::Null => Value::Null,
                ValueRef::Blob(_) => return Err("binary column in public projection".into()),
            }
        }
        output.push(item);
    }
    Ok(output)
}

fn field<'a>(q: &'a Params, name: &str) -> &'a str {
    q.get(name).map(String::as_str).unwrap_or_default()
}

fn predicates(roots: &[library::Root], q: &Params) -> (Vec<String>, Vec<Sql>) {
    let mut terms = vec!["a.medium='video'".to_string()];
    let mut args = vec![];
    let scope = field(q, "library");
    let mut locations = vec![];
    for root in roots {
        if !scope.is_empty() && scope != root.library_id {
            continue;
        }
        if !field(q, "loc").is_empty() && !field(q, "loc").split(',').any(|l| l == root.location) {
            continue;
        }
        locations.push("(a.location=? AND instr(lower(a.path),lower(?))=1)");
        args.push(root.location.clone().into());
        args.push(format!("{}\\", root.root.trim_end_matches('\\')).into());
    }
    terms.push(if locations.is_empty() {
        "0".into()
    } else {
        format!("({})", locations.join(" OR "))
    });
    terms.push(
        if field(q, "trash") == "1" {
            "a.disposal IS NOT NULL"
        } else {
            "a.disposal IS NULL"
        }
        .into(),
    );
    if let Some(state) = peach_catalog::filters::state(field(q, "state")) {
        terms.push(state.into());
    }
    if field(q, "exclude_vertical") == "1" {
        terms.push("coalesce(a.ctx_orient,'')<>'vertical'".into());
    }
    for word in field(q, "q").split_whitespace().take(32) {
        terms.push("(instr(lower(a.name||' '||coalesce(a.catalog_title,'')||' '||coalesce(a.code,'')||' '||coalesce(a.creator,'')||' '||coalesce(a.studio,'')),lower(?))>0 OR EXISTS(SELECT 1 FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id LEFT JOIN entity_alias ea ON ea.entity_id=e.id WHERE ae.asset_id=a.id AND (instr(lower(e.canonical_name),lower(?))>0 OR instr(lower(ea.alias),lower(?))>0)))".into());
        args.extend([
            word.to_owned().into(),
            word.to_owned().into(),
            word.to_owned().into(),
        ]);
    }
    (terms, args)
}

fn decorate(db: &Connection, item: &mut Value, detail: bool) -> Result<()> {
    let id = item["id"].as_i64().ok_or("missing id")?;
    let object = item.as_object_mut().ok_or("missing item")?;
    object.remove("path");
    object.remove("snapshot_path");
    item["has_thumb"] = json!(false);
    item["has_local_poster"] = json!(false);
    item["cost"] = json!("free");
    item["watch_later"] = json!(item["watch_later"] == 1);
    let entities = rows(
        db,
        "SELECT DISTINCT e.id,e.kind,e.canonical_name AS name FROM asset_entity ae
        JOIN entity e ON e.id=ae.entity_id WHERE ae.asset_id=? ORDER BY e.kind,e.canonical_name",
        &[id.into()],
    )?;
    let mut identity = json!({});
    let mut refs = json!({});
    for kind in ["performer", "studio", "creator", "series", "tag"] {
        let selected: Vec<_> = entities.iter().filter(|e| e["kind"] == kind).collect();
        identity[kind] = json!(selected.iter().map(|e| &e["name"]).collect::<Vec<_>>());
        refs[kind] = json!(selected);
    }
    item["performers"] = identity["performer"].clone();
    item["tags"] = identity["tag"].clone();
    if detail {
        item["tags"] = json!(
            identity["tag"]
                .as_array()
                .into_iter()
                .flatten()
                .map(|t| json!({"k":t,"cat":"other","official":false}))
                .collect::<Vec<_>>()
        );
        item["field_owners"] = serde_json::from_str(item["field_owners"].as_str().unwrap_or("{}"))
            .unwrap_or(json!({}));
    }
    item["entities"] = identity;
    item["entity_refs"] = refs;
    Ok(())
}

fn items(db: &Connection, roots: &[library::Root], q: &Params) -> Result<Value> {
    let (terms, mut params) = predicates(roots, q);
    let day: i64 = db.query_row(
        "SELECT CAST(strftime('%Y%m%d','now','localtime') AS INTEGER)",
        [],
        |r| r.get(0),
    )?;
    let order = peach_catalog::order(field(q, "sort"), field(q, "dir"), field(q, "seed"), day)?;
    let page = peach_catalog::Page::new(
        order,
        field(q, "limit").parse().unwrap_or(60),
        field(q, "offset").parse().unwrap_or(0),
        field(q, "count") != "0",
    );
    let mut result = json!({"total":null,"work_total":null,"bytes":null,"has_more":null});
    if page.count || field(q, "summary_only") == "1" {
        let sql = peach_catalog::totals("coalesce(nullif(a.code,''),a.id)", &terms);
        result=db.query_row(&sql,params_from_iter(&params),|r|Ok(json!({"total":r.get::<_,i64>(0)?,"bytes":r.get::<_,i64>(1)?,"work_total":r.get::<_,i64>(2)?})))?;
        if field(q, "summary_only") == "1" {
            return Ok(result);
        }
        result["has_more"] = Value::Null;
    }
    params.extend([Sql::Integer(page.fetch()), page.offset.into()]);
    let mut list = rows(db, &page.select("a.region", &terms), &params)?;
    if !page.count {
        result["has_more"] = json!(list.len() > page.limit as usize);
    }
    list.truncate(page.limit as usize);
    for item in &mut list {
        decorate(db, item, false)?;
    }
    result["items"] = Value::Array(list);
    Ok(result)
}

fn groups(db: &Connection, roots: &[library::Root], q: &Params, tops: bool) -> Result<Value> {
    let (terms, args) = predicates(roots, q);
    let scope = format!(" AND {}", terms.join(" AND "));
    let mut result = json!({});
    if tops {
        for kind in ["performer", "studio"] {
            let sql = peach_catalog::facets::tops(&scope, "1");
            let mut params = vec![Sql::Text(kind.into())];
            params.extend_from_slice(&args);
            params.extend([
                Sql::Integer(field(q, "n").parse::<i64>().unwrap_or(28).clamp(1, 100)),
                0.into(),
            ]);
            let mut group = rows(db, &sql, &params)?;
            for row in &mut group {
                row["k"] = row["canonical_name"].clone();
            }
            result[format!("{kind}s")] = Value::Array(group);
        }
        return Ok(result);
    }
    for (key, kind, expr) in [
        ("locations", "locations", ""),
        ("years", "years", "substr(a.release_date,1,4)"),
        ("orientations", "orientations", ""),
        ("regions", "regions", "a.region"),
        ("creators", "creator", ""),
        ("tagperformers", "performer", ""),
        ("tags", "tag", ""),
        ("stats", "stats", ""),
    ] {
        let sql = peach_catalog::facets::group(kind, &scope, expr).ok_or("invalid group")?;
        let mut values = rows(db, &sql, &args)?;
        result[key] = if key == "stats" {
            values.pop().ok_or("missing stats")?
        } else {
            Value::Array(values)
        };
    }
    Ok(result)
}

fn suggest(db: &Connection, roots: &[library::Root], q: &Params) -> Result<Value> {
    let word = field(q, "q").trim();
    let mut groups = vec![];
    if !word.is_empty() {
        let result = items(db, roots, q)?;
        let mut matches = vec![];
        for item in result["items"].as_array().into_iter().flatten() {
            let name = ["code", "catalog_title", "name"]
                .into_iter()
                .find_map(|key| item[key].as_str().filter(|s| !s.is_empty()))
                .unwrap_or("");
            matches.push(json!({"id":item["id"],"value":name,"title":item["catalog_title"],"code":item["code"],
                "n":0,"matched":"","who":item["creator"],"card":item,"identity":{"performers":item["performers"],
                "creator":item["creator"],"is_jav":item["code"].is_string()}}));
        }
        if !matches.is_empty() {
            groups.push(json!({"kind":"asset","label":"作品","label_code":"labels.webEntity.suggestGroup.asset",
                "total":result["total"],"items":matches}));
        }
    }
    Ok(json!({"q":word,"groups":groups}))
}

fn features(db: &Connection, item: &Value) -> Result<peach_catalog::related::Features> {
    let id = item["id"].as_i64().ok_or("unknown id")?;
    let mut entities: [peach_catalog::related::Set; 5] = Default::default();
    let mut statement=db.prepare("SELECT e.id,e.kind FROM entity e JOIN asset_entity ae ON e.id=ae.entity_id WHERE ae.asset_id=?")?;
    let mut rows = statement.query([id])?;
    while let Some(row) = rows.next()? {
        let kind: String = row.get(1)?;
        if let Some(index) = ["performer", "series", "studio", "creator", "tag"]
            .iter()
            .position(|k| *k == kind)
        {
            entities[index].insert(row.get(0)?);
        }
    }
    Ok(peach_catalog::related::Features {
        id,
        entities,
        year: item["release_date"]
            .as_str()
            .and_then(|d| d.get(..4)?.parse().ok()),
        duration: item["duration"].as_f64(),
    })
}

fn related(db: &Connection, roots: &[library::Root], q: &Params) -> Result<Value> {
    let id: i64 = field(q, "id").parse()?;
    let mut source = rows(db, peach_catalog::detail::RELATED_SEED, &[id.into()])?;
    let seed = features(db, source.last_mut().ok_or("not found")?)?;
    let (mut scope, mut params) = predicates(roots, q);
    scope.push("a.id<>? AND EXISTS(SELECT 1 FROM asset_entity x JOIN asset_entity y ON x.entity_id=y.entity_id WHERE x.asset_id=a.id AND y.asset_id=?)".into());
    params.extend([Sql::Integer(id), id.into()]);
    let sql = format!(
        "{}FROM asset a WHERE {} ORDER BY a.id LIMIT 500",
        peach_catalog::projection("a.region"),
        scope.join(" AND ")
    );
    let candidates = rows(db, &sql, &params)?;
    let features = candidates
        .iter()
        .map(|r| features(db, r))
        .collect::<Result<Vec<_>>>()?;
    let limit = field(q, "limit")
        .parse::<usize>()
        .unwrap_or(24)
        .clamp(1, 60);
    let mut related = vec![];
    for pick in peach_catalog::related::rank(&seed, &features, limit, field(q, "seed"), 0.2) {
        let mut item = candidates[pick.index].clone();
        decorate(db, &mut item, false)?;
        item["relevance"] = json!(pick.score);
        related.push(item);
    }
    Ok(json!({"items":related}))
}

fn resolve(app: &App, path: &str, q: &Params) -> Result<Option<Value>> {
    let db = ledger::reader(&app.db)?;
    db.execute_batch("BEGIN")?;
    let roots = library::roots(&app.settings)?;
    let value = match path {
        "/api/items" => items(&db, &roots, q)?,
        "/api/suggest" => suggest(&db, &roots, q)?,
        "/api/related" => related(&db, &roots, q)?,
        "/api/local-players" => json!({"players":[]}),
        "/api/timeline" => {
            let id: i64 = field(q, "id").parse()?;
            let path = app
                .settings
                .directory("generated")
                .join("timeline")
                .join(id.to_string())
                .join("meta.json");
            match std::fs::read(path) {
                Ok(raw) => serde_json::from_slice(&raw)?,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => json!({}),
                Err(e) => return Err(e.into()),
            }
        }
        "/api/item" => {
            let id: i64 = field(q, "id").parse()?;
            let mut row = rows(
                &db,
                &peach_catalog::detail::detail("asset.region"),
                &[id.into()],
            )?
            .pop()
            .ok_or("not found")?;
            if library::locate(&roots, &row).is_none() {
                return Ok(None);
            }
            decorate(&db, &mut row, true)?;
            row
        }
        "/api/stream-plan" => {
            let id: i64 = field(q, "id").parse()?;
            let item = library::source(&db, id)?;
            if library::locate(&roots, &item).is_none() {
                return Ok(None);
            }
            let session = url::form_urlencoded::Serializer::new(String::new())
                .append_pair("session", field(q, "session"))
                .finish();
            json!({"protocol":"direct","src":format!("/stream?id={id}&{session}"),"mime_type":mime(&item)})
        }
        "/api/tops" | "/api/facets" => groups(&db, &roots, q, path.ends_with("tops"))?,
        "/api/search/recommendations" => json!({"items":items(&db,&roots,q)?}),
        "/api/settings" => {
            let raw:String=db.query_row("SELECT coalesce((SELECT settings_json FROM profile WHERE id='local-default'),'{}')",[],|r|r.get(0))?;
            let mut settings: Value = serde_json::from_str(&raw)?;
            if settings["sidebarOrder"].is_null() {
                settings["sidebarOrder"] = json!([
                    "",
                    "ai",
                    "follow",
                    "jav",
                    "performers",
                    "tags",
                    "studios",
                    "flagged",
                    "manage"
                ]);
            }
            settings
        }
        "/api/entity/shapes" => json!({"ok":true,"home":{"feed":false},
            "entities":rows(&db,"SELECT id,kind,canonical_name AS name FROM entity ORDER BY id",&[])?}),
        "/api/library-imports" => library::imports(&db, &roots)?,
        "/api/downloads" => downloads(&db, q)?,
        "/api/libraries" => library::libraries(&roots),
        "/api/sources" => library::sources(&roots),
        "/api/library-processing" if field(q, "directories") == "1" => {
            let directories = roots
                .iter()
                .filter(|r| {
                    r.location == "local"
                        && (field(q, "library_id").is_empty()
                            || r.library_id == field(q, "library_id"))
                })
                .map(|r| json!({"path":r.root,"name":r.name,"library":r.library_id}))
                .collect::<Vec<_>>();
            json!({"directories":directories})
        }
        "/api/library-processing" => crate::jobs::processing(&db)?,
        "/api/result-updates" | "/api/background-issues" => library::progress(&db, path)?,
        "/api/network-status" => json!({"state":"unknown","checked_at":null}),
        _ => return Ok(None),
    };
    Ok(Some(value))
}

pub async fn api(State(app): State<App>, uri: Uri, Query(q): Query<Params>) -> Response {
    match tokio::task::spawn_blocking(move || resolve(&app, uri.path(), &q)).await {
        Ok(Ok(Some(value))) => Json(value).into_response(),
        Ok(Ok(None)) => StatusCode::NOT_FOUND.into_response(),
        Ok(Err(_)) => StatusCode::BAD_REQUEST.into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

fn downloads(db: &Connection, q: &Params) -> Result<Value> {
    let (count, query) = peach_jobs::downloads::list_sql();
    let limit = field(q, "limit")
        .parse::<i64>()
        .unwrap_or(100)
        .clamp(1, 500);
    let page = field(q, "page").parse::<i64>().unwrap_or(1);
    let before = q.get("before_id").map(|s| s.parse::<i64>()).transpose()?;
    if before.is_some() && page != 1 {
        return Err("invalid cursor".into());
    }
    let word = field(q, "q").trim();
    let search = if word.is_empty() {
        String::new()
    } else {
        format!(
            "%{}%",
            word.replace('!', "!!")
                .replace('%', "!%")
                .replace('_', "!_")
        )
    };
    let tracked = json!([
        "submit_pending",
        "submitted",
        "remote_running",
        "remote_done",
        "landed"
    ]);
    let mut args = vec![
        Sql::Text(search),
        Sql::Integer(i64::from(field(q, "reconciliation") == "1")),
        Sql::Text(tracked.to_string()),
    ];
    let total = db.query_row(&count, params_from_iter(&args), |r| r.get::<_, i64>(0))?;
    let (page, offset) =
        peach_jobs::downloads::position(total, page, limit).ok_or("invalid page")?;
    args.extend([
        before.map_or(Sql::Null, Sql::Integer),
        (limit + 1).into(),
        offset.into(),
    ]);
    let mut tasks = rows(db, &query, &args)?;
    let more = tasks.len() > limit as usize;
    tasks.truncate(limit as usize);
    for row in &mut tasks {
        row["display_code"] = row["code"].clone();
        row["display_title"] = ["title", "display_name", "remote_name"]
            .iter()
            .find_map(|k| row[*k].as_str().filter(|s| !s.is_empty()))
            .unwrap_or_default()
            .into();
        row["provider_label"] = row["provider"].clone();
        row["state_label"] = row["state"].clone();
        row["blocked"] = json!(!row["blocked_at"].is_null());
        row["cancellable"] = json!(false);
        row["resubmittable"] = json!(false);
        row["postprocess_retryable"] = json!(false);
        row["postprocess_active"] = json!(row["postprocess_state"] == "running");
        for key in ["failure_detail_params", "postprocess_detail_params"] {
            row[key] = row[key]
                .as_str()
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_else(|| json!({}));
        }
    }
    let cursor = tasks.last().filter(|_| more).map(|row| &row["id"]);
    Ok(
        json!({"available":false,"tasks":tasks,"providers":[],"problems":[],"channel_alerts":[],
        "has_more":more,"total":total,"page":page,"next_before_id":cursor}),
    )
}

fn mime(item: &Value) -> &'static str {
    match item["name"]
        .as_str()
        .unwrap_or("")
        .rsplit('.')
        .next()
        .unwrap_or("")
        .to_ascii_lowercase()
        .as_str()
    {
        "webm" => "video/webm",
        "mkv" => "video/x-matroska",
        "mov" => "video/quicktime",
        _ => "video/mp4",
    }
}

async fn stream(State(app): State<App>, Query(q): Query<Params>, headers: HeaderMap) -> Response {
    let Ok(id) = field(&q, "id").parse::<i64>() else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    let Ok(cancel) = playback::watch(&app, field(&q, "session")) else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    let opened = tokio::task::spawn_blocking(move || -> Result<_> {
        let row = library::source(&ledger::reader(&app.db)?, id)?;
        let roots = library::roots(&app.settings)?;
        let (root, relative) = library::locate(&roots, &row).ok_or("outside library")?;
        let file = peach_read::reader::open_beneath(&root, &relative)?;
        let meta = file.metadata()?;
        if !meta.is_file() {
            return Err("not a file".into());
        }
        Ok((file, meta.len(), mime(&row)))
    })
    .await;
    let Ok(Ok((file, size, kind))) = opened else {
        return StatusCode::NOT_FOUND.into_response();
    };
    let mut file = tokio::fs::File::from_std(file);
    let mut status = StatusCode::OK;
    let mut range = 0..size;
    let mut output = HeaderMap::new();
    output.insert(ACCEPT_RANGES, HeaderValue::from_static("bytes"));
    if let Some(input) = headers.get(RANGE) {
        match peach_read::parse(
            input.to_str().unwrap_or_default(),
            size,
            peach_read::Form::Regular { limit: 1 },
        ) {
            Ok(ranges) => {
                if let Some(r) = ranges.first() {
                    range = r.clone();
                    status = StatusCode::PARTIAL_CONTENT;
                    if let Ok(h) = format!("bytes {}-{}/{size}", range.start, range.end - 1).parse()
                    {
                        output.insert(CONTENT_RANGE, h);
                    }
                }
            }
            Err(_) => {
                return (
                    StatusCode::RANGE_NOT_SATISFIABLE,
                    [(CONTENT_RANGE, format!("bytes */{size}"))],
                )
                    .into_response();
            }
        }
    }
    if file
        .seek(std::io::SeekFrom::Start(range.start))
        .await
        .is_err()
    {
        return StatusCode::INTERNAL_SERVER_ERROR.into_response();
    }
    let length = range.end - range.start;
    output.insert(CONTENT_LENGTH, length.into());
    output.insert(CONTENT_TYPE, HeaderValue::from_static(kind));
    (
        status,
        output,
        Body::from_stream(futures_util::StreamExt::take_until(
            ReaderStream::new(file.take(length)),
            cancel,
        )),
    )
        .into_response()
}
