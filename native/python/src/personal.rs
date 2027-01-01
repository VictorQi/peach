use peach_personal::{self as personal, Edit, Member, Problem};
use pyo3::{
    exceptions::{PyKeyError, PyValueError},
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::HashSet;

type Db<'a, 'py> = &'a Bound<'py, PyAny>;
type Request = (String, i64, Vec<i64>, String, String, Option<i64>);

fn reject<T>(py: Python<'_>, code: &str, detail: Option<(&str, i64)>) -> PyResult<T> {
    let exc = py
        .import("peach.user_messages")?
        .getattr("UserValueError")?;
    let fields = PyDict::new(py);
    if let Some((name, value)) = detail {
        fields.set_item(name, value)?;
    }
    Err(PyErr::from_value(exc.call1((code, fields))?))
}

fn check_videos(db: Db<'_, '_>, ids: &[i64]) -> PyResult<()> {
    if ids.is_empty() {
        return Ok(());
    }
    let marks = std::iter::repeat_n("?", ids.len())
        .collect::<Vec<_>>()
        .join(",");
    let query = format!(
        "SELECT id FROM asset WHERE id IN ({marks}) AND medium='video' AND disposal IS NULL"
    );
    let mut found = HashSet::<i64>::new();
    for item in db
        .call_method1("execute", (query, ids.to_vec()))?
        .try_iter()?
    {
        found.insert(item?.get_item(0)?.extract()?);
    }
    if let Some(missing) = ids.iter().find(|id| !found.contains(*id)) {
        return reject(
            db.py(),
            "api.playlists.unavailableVideo",
            Some(("assetId", *missing)),
        );
    }
    Ok(())
}

fn members(db: Db<'_, '_>, id: i64) -> PyResult<Vec<Member>> {
    let mut rows = vec![];
    for item in db
        .call_method1("execute", (personal::MEMBERS, (id,)))?
        .try_iter()?
    {
        let row = item?;
        rows.push((row.get_item(0)?.extract()?, row.get_item(1)?.extract()?));
    }
    Ok(rows)
}

fn append(db: Db<'_, '_>, id: i64, ids: &[i64], start: usize) -> PyResult<()> {
    if !ids.is_empty() {
        let args = ids
            .iter()
            .enumerate()
            .map(|(i, asset)| (id, *asset, start + i))
            .collect::<Vec<_>>();
        db.call_method1("executemany", (personal::ADD, args))?;
    }
    Ok(())
}

fn reorder(db: Db<'_, '_>, id: i64, rows: &[Member], order: &[i64]) -> PyResult<()> {
    if order.is_empty() {
        return Ok(());
    }
    let temporary = personal::vacant(rows)
        .into_iter()
        .zip(order)
        .map(|(pos, asset)| (pos, id, *asset))
        .collect::<Vec<_>>();
    let positions = order
        .iter()
        .enumerate()
        .map(|(pos, asset)| (pos, id, *asset))
        .collect::<Vec<_>>();
    db.call_method1("executemany", (personal::POSITION, temporary))?;
    db.call_method1("executemany", (personal::POSITION, positions))?;
    Ok(())
}

fn limit<T>(py: Python<'_>) -> PyResult<T> {
    reject(
        py,
        "api.playlists.tooManyItems",
        Some(("limit", personal::LIMIT as i64)),
    )
}

/// The caller holds the ledger write transaction. A scoped header lookup precedes all
/// access to the item table, which has no profile column.
#[pyfunction]
pub fn playlist_write(db: Db<'_, '_>, profile: &str, request: Request) -> PyResult<i64> {
    let (action, id, ids, name, kind, seed) = request;
    let py = db.py();
    let execute = db.getattr("execute")?;
    let single = || {
        ids.first()
            .copied()
            .ok_or_else(|| PyValueError::new_err("missing asset"))
    };
    if ids.len() > personal::LIMIT {
        return limit(py);
    }
    if action == "create" {
        check_videos(db, &ids)?;
        if seed.is_some_and(|key| !ids.contains(&key)) {
            return reject(py, "api.playlists.mixSeedMissing", None);
        }
        let header = execute.call1((
            personal::CREATE,
            (profile, name, kind, seed, ids.first().copied()),
        ))?;
        let created = header.getattr("lastrowid")?.extract()?;
        append(db, created, &ids, 0)?;
        return Ok(created);
    }
    let row = execute
        .call1((personal::HEADER, (id, profile)))?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Err(PyKeyError::new_err("playlist not found"));
    }
    let current = row.get_item(0)?.extract::<Option<i64>>()?;
    let change = match action.as_str() {
        "delete" => {
            execute.call1((personal::DELETE_ITEMS, (id,)))?;
            execute.call1((personal::DELETE, (id, profile)))?;
            return Ok(id);
        }
        "rename" => {
            execute.call1((personal::RENAME, (name, id, profile)))?;
            return Ok(id);
        }
        "add" => {
            check_videos(db, &ids)?;
            Edit::Add(ids)
        }
        "remove" => Edit::Remove(single()?),
        "progress" => Edit::Resume(single()?),
        "reorder" => Edit::Order(ids),
        _ => return Err(PyValueError::new_err("unknown playlist action")),
    };
    let rows = members(db, id)?;
    let plan = match personal::plan(&rows, current, change) {
        Ok(plan) => plan,
        Err(Problem::Order) => return reject(py, "api.playlists.reorderIncomplete", None),
        Err(Problem::Outside) => return reject(py, "api.playlists.progressOutsidePlaylist", None),
        Err(Problem::Limit) => return limit(py),
    };
    if let Some(asset) = plan.remove {
        execute.call1((personal::REMOVE, (id, asset)))?;
    }
    if let Some(order) = &plan.reorder {
        reorder(db, id, &rows, order)?;
    }
    append(db, id, &plan.append, rows.len())?;
    execute.call1((personal::UPDATE, (plan.current, id, profile)))?;
    Ok(id)
}

fn require_asset(db: Db<'_, '_>, id: i64) -> PyResult<()> {
    let row = db
        .call_method1("execute", ("SELECT 1 FROM asset WHERE id=?", (id,)))?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Err(PyValueError::new_err("asset not found"));
    }
    Ok(())
}

#[pyfunction]
pub fn write_feedback(
    db: Db<'_, '_>,
    id: i64,
    kind: &str,
    stamp: f64,
    value: i64,
    purging: &Bound<'_, PyAny>,
) -> PyResult<()> {
    use personal::Feedback;
    let mut current: Option<String> = None;
    let mut disposal: Option<String> = None;
    if matches!(kind, "seen" | "dislike" | "dispose") {
        let row = db
            .call_method1(
                "execute",
                ("SELECT feedback,disposal FROM asset WHERE id=?", (id,)),
            )?
            .call_method0("fetchone")?;
        current = row.get_item(0)?.extract()?;
        disposal = row.get_item(1)?.extract()?;
    }
    match personal::feedback(kind, current.as_deref(), disposal.as_deref(), value) {
        Feedback::Mark(marker) => {
            db.call_method1(
                "execute",
                (
                    "UPDATE asset SET feedback=?,feedback_at=? WHERE id=?",
                    (marker, stamp, id),
                ),
            )?;
        }
        Feedback::Vanished => {
            return Err(PyValueError::new_err(
                "vanished assets cannot be moved to the recycle bin",
            ));
        }
        Feedback::Restore => {
            if purging.call1((vec![id],))?.is_truthy()? {
                return reject(db.py(), "errors.webBatch.purgingCannotRestore", None);
            }
            db.call_method1(
                "execute",
                (
                    "UPDATE asset SET disposal=NULL,disposal_reason=NULL,feedback_at=? WHERE id=?",
                    (stamp, id),
                ),
            )?;
        }
        Feedback::Recycle => {
            let sql = "UPDATE asset SET disposal='trash',disposal_reason='manual',feedback_at=? WHERE id=?";
            db.call_method1("execute", (sql, (stamp, id)))?;
        }
        Feedback::Increment => {
            db.call_method1(
                "execute",
                (
                    "UPDATE asset SET o_count=COALESCE(o_count,0)+1 WHERE id=?",
                    (id,),
                ),
            )?;
        }
        Feedback::Undo => {
            db.call_method1(
                "execute",
                (
                    "UPDATE asset SET o_count=MAX(COALESCE(o_count,0)-1,0) WHERE id=?",
                    (id,),
                ),
            )?;
        }
        Feedback::Rate(rating) => {
            db.call_method1(
                "execute",
                ("UPDATE asset SET rating=? WHERE id=?", (rating, id)),
            )?;
        }
        Feedback::Unchanged => {}
    }
    Ok(())
}

#[pyfunction]
pub fn write_later(db: Db<'_, '_>, profile: &str, id: i64) -> PyResult<bool> {
    require_asset(db, id)?;
    let execute = db.getattr("execute")?;
    let removed = execute
        .call1((personal::LATER_REMOVE, (profile, id)))?
        .call_method0("fetchone")?;
    if removed.is_none() {
        execute.call1((personal::LATER_ADD, (profile, id)))?;
        return Ok(true);
    }
    Ok(false)
}

#[pyfunction]
pub fn write_preference(
    db: Db<'_, '_>,
    profile: &str,
    id: i64,
    liked: bool,
    reason: &str,
) -> PyResult<(bool, String)> {
    require_asset(db, id)?;
    let execute = db.getattr("execute")?;
    if !liked && reason.is_empty() {
        execute.call1((personal::UNLIKE, (profile, id)))?;
    } else {
        execute.call1((personal::LIKE, (profile, id, liked, reason)))?;
    }
    let row = execute
        .call1((personal::PREFERENCE, (profile, id)))?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Ok((false, String::new()));
    }
    Ok((row.get_item(0)?.is_truthy()?, row.get_item(1)?.extract()?))
}

#[pyfunction]
pub fn write_history(db: Db<'_, '_>, operation: &str, text: &str) -> PyResult<()> {
    let sql = match operation {
        "remember" if !text.is_empty() && text.chars().count() <= 200 => personal::REMEMBER,
        "remove" if !text.is_empty() => personal::FORGET,
        "remove" => return Err(PyValueError::new_err("query is required")),
        _ => return Err(PyValueError::new_err("invalid search history request")),
    };
    db.call_method1("execute", (sql, (text,)))?;
    Ok(())
}

#[pyfunction]
pub fn change_shortcuts<'py>(
    rows: &Bound<'py, PyList>,
    action: &str,
    key: &str,
    item: Option<Bound<'py, PyAny>>,
    order: Option<Vec<String>>,
) -> PyResult<Bound<'py, PyList>> {
    let py = rows.py();
    let changed = PyList::empty(py);
    match action {
        "favorite" | "delete_filter" => {
            let field = if action == "favorite" { "key" } else { "id" };
            for row in rows {
                if row.get_item(field)?.extract::<String>()? != key {
                    changed.append(row)?;
                }
            }
            if let Some(item) = item {
                if changed.len() >= 1000 {
                    return reject(py, "api.libraryShortcuts.favoritesLimit", None);
                }
                changed.append(item)?;
            }
        }
        "save_filter" => {
            if rows.len() >= 100 {
                return reject(py, "api.libraryShortcuts.filtersLimit", None);
            }
            let copy = rows.call_method0("copy")?.cast_into::<PyList>()?;
            copy.append(item.ok_or_else(|| PyValueError::new_err("missing filter"))?)?;
            return Ok(copy);
        }
        "reorder_filters" => {
            let keys = rows
                .iter()
                .map(|row| row.get_item("id")?.extract::<String>())
                .collect::<PyResult<Vec<_>>>()?;
            let Some(indices) = order.and_then(|ids| personal::permutation(&keys, &ids)) else {
                return reject(py, "api.libraryShortcuts.filtersChanged", None);
            };
            for index in indices {
                changed.append(rows.get_item(index)?)?;
            }
        }
        _ => return reject(py, "api.libraryShortcuts.unsupportedAction", None),
    }
    Ok(changed)
}

#[pyfunction]
pub fn write_shortcuts(
    db: Db<'_, '_>,
    profile: &str,
    settings: &str,
    stamp: &str,
) -> PyResult<bool> {
    let cursor = db.call_method1("execute", (personal::SHORTCUTS, (settings, stamp, profile)))?;
    Ok(cursor.getattr("rowcount")?.extract::<i64>()? == 1)
}
