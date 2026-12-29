use peach_review::{self as review, Action, Evidence, Queue, ScopeError, sql};
use pyo3::{exceptions::PyValueError, prelude::*};
use std::collections::BTreeMap;

type Db<'a, 'py> = &'a Bound<'py, PyAny>;
type Revisions = BTreeMap<i64, i64>;
type Restore = (i64, Option<String>, String);
type Tag = (i64, i64, String, String);

fn message(py: Python<'_>, code: &str) -> PyResult<PyErr> {
    let ty = py
        .import("peach.user_messages")?
        .getattr("UserValueError")?;
    Ok(PyErr::from_value(ty.call1((code,))?))
}

fn one(cursor: Bound<'_, PyAny>, code: &str) -> PyResult<()> {
    if cursor.getattr("rowcount")?.extract::<i64>()? != 1 {
        return Err(message(cursor.py(), code)?);
    }
    Ok(())
}

#[pyfunction]
pub fn review_candidates(py: Python<'_>, keys: Vec<String>) -> (Vec<usize>, usize) {
    py.detach(move || review::candidates(keys))
}

#[pyfunction]
pub fn review_queues(py: Python<'_>, rows: Vec<(String, String)>) -> Vec<Option<&'static str>> {
    py.detach(move || {
        rows.into_iter()
            .map(|(status, note)| {
                review::queue(&status, &note).map(|q| match q {
                    Queue::Pending => "pending",
                    Queue::Later => "later",
                    Queue::Ignored => "ignored",
                })
            })
            .collect()
    })
}

#[pyfunction]
pub fn review_evidence(status: &str, note: &str, entries: Vec<(String, bool)>) -> Option<bool> {
    match review::evidence(status, note, &entries) {
        Evidence::Reopen => Some(true),
        Evidence::Current => Some(false),
        Evidence::CheckPriority => None,
    }
}

#[pyfunction]
pub fn review_action(category: &str, key: &str, status: &str) -> PyResult<&'static str> {
    Ok(
        match review::action(category, key, status).map_err(PyValueError::new_err)? {
            Action::Restore => "restore",
            Action::Creator => "creator_tags",
            Action::Metadata => "metadata_fields",
            Action::Portrait => "performer_avatars",
            Action::Logo => "studio_logos",
            Action::Record => "record",
        },
    )
}

#[pyfunction]
pub fn review_record(
    db: Db<'_, '_>,
    category: &str,
    key: &str,
    status: &str,
    note: &str,
    now: &str,
) -> PyResult<()> {
    db.call_method1("execute", (sql::RECORD, (category, key, status, note, now)))?;
    Ok(())
}

#[pyfunction]
pub fn review_restore(
    db: Db<'_, '_>,
    category: &str,
    key: &str,
    now: &str,
    current: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let prior = db
        .call_method1("execute", (sql::PRIOR, (category, key)))?
        .call_method0("fetchone")?;
    let denied = "api.review.restoreNotAllowed";
    if prior.is_none() {
        return Err(message(db.py(), denied)?);
    }
    let status = prior.get_item(0)?.extract::<String>()?;
    let note = prior.get_item(1)?.extract::<String>()?;
    if !review::restorable(&status, &note) {
        return Err(message(db.py(), denied)?);
    }
    if !current.call0()?.is_truthy()? {
        return Err(message(db.py(), "api.review.restoreItemGone")?);
    }
    let reviewer = prior.get_item(2)?;
    let decided = prior.get_item(3)?;
    // The CSV can take time to read. Only archive the decision actually inspected.
    one(
        db.call_method1(
            "execute",
            (
                sql::ARCHIVE,
                (now, category, key, &status, &note, &reviewer, &decided),
            ),
        )?,
        denied,
    )?;
    one(
        db.call_method1(
            "execute",
            (
                sql::RESTORE,
                (category, key, status, note, reviewer, decided),
            ),
        )?,
        denied,
    )
}

#[pyfunction]
pub fn review_genre(
    db: Db<'_, '_>,
    key: &str,
    raw: &str,
    tag: Option<String>,
    now: &str,
) -> PyResult<()> {
    db.call_method1("execute", (sql::GENRE, (key, raw, tag, now)))?;
    Ok(())
}

#[pyfunction]
pub fn review_versions(db: Db<'_, '_>, ids: Vec<i64>) -> PyResult<Revisions> {
    super::edit::revisions(db, &peach_edit::revisions(ids.len()), &ids)
}

#[pyfunction]
pub fn review_receipt(
    db: Db<'_, '_>,
    key: &str,
    note: &str,
    before: Revisions,
) -> PyResult<Vec<(i64, i64, i64)>> {
    let ids: Vec<_> = before.keys().copied().collect();
    let after = review_versions(db, ids)?;
    if !before.keys().eq(after.keys()) {
        return Err(message(
            db.py(),
            "errors.metadataAutoApply.noMatchingAsset",
        )?);
    }
    one(
        db.call_method1("execute", (sql::RECEIPT, (note, key)))?,
        "api.review.fieldNotPending",
    )?;
    Ok(before
        .into_iter()
        .zip(after.into_values())
        .map(|((id, prior), revision)| (id, prior, revision))
        .collect())
}

#[pyfunction]
pub fn review_creator_tags(
    db: Db<'_, '_>,
    creator: i64,
    selected: Vec<i64>,
    limit: usize,
    tags: Vec<String>,
    resolve: &Bound<'_, PyAny>,
    receipt: (&str, &str),
) -> PyResult<usize> {
    let available = db
        .call_method1("execute", (sql::CREATOR, (creator,)))?
        .try_iter()?
        .map(|row| row?.get_item(0)?.extract())
        .collect::<PyResult<Vec<i64>>>()?;
    let ids = match review::creator_scope(available, selected, limit) {
        Ok(ids) => ids,
        Err(ScopeError::Empty) => {
            return Err(message(
                db.py(),
                "errors.metadataAutoApply.noMatchingAsset",
            )?);
        }
        Err(ScopeError::Outside) => {
            return Err(PyValueError::new_err(
                "selected assets are outside the reviewed creator",
            ));
        }
        Err(ScopeError::TooMany(count)) => {
            let ty = db
                .py()
                .import("peach.user_messages")?
                .getattr("UserValueError")?;
            return Err(PyErr::from_value(ty.call1((
                "api.review.creatorOverApproveLimit",
                BTreeMap::from([("count", count), ("limit", limit)]),
            ))?));
        }
    };
    let (payload, now) = receipt;
    for tag in tags {
        // Existing vocabulary resolves aliases and establishes the first relationship.
        let (entity, canonical): (i64, String) = resolve.call1((tag, ids[0]))?.extract()?;
        for chunk in ids.chunks(256) {
            let projection: Vec<_> = chunk.iter().map(|id| (*id, canonical.as_str())).collect();
            db.call_method1("executemany", (sql::TAG, projection))?;
            let links: Vec<_> = chunk
                .iter()
                .map(|id| (*id, entity, payload, now, now))
                .collect();
            db.call_method1("executemany", (sql::LINK, links))?;
        }
    }
    Ok(ids.len())
}

#[pyfunction]
pub fn review_landings(db: Db<'_, '_>, rules: (&str, &str)) -> PyResult<Vec<(String, String)>> {
    db.call_method1("execute", (sql::LANDINGS, rules))?
        .try_iter()?
        .map(|row| {
            let row = row?;
            Ok((row.get_item(0)?.extract()?, row.get_item(1)?.extract()?))
        })
        .collect()
}

#[pyfunction]
pub fn review_requested(keys: Vec<String>) -> Vec<String> {
    review::requested(keys)
}

#[pyfunction]
pub fn review_revert(
    db: Db<'_, '_>,
    key: &str,
    decision: &str,
    tags: Vec<Tag>,
    restores: Vec<Restore>,
    column: Option<&str>,
    written: (&str, &str),
) -> PyResult<(usize, i64)> {
    let changed = "api.autoLandings.writesChanged";
    let mut removed = 0;
    for (id, entity, tag, batch) in tags {
        one(
            db.call_method1("execute", (sql::DELETE_LINK, (id, entity, &batch, key)))?,
            changed,
        )?;
        removed += db
            .call_method1("execute", (sql::DELETE_TAG, (id, tag, batch)))?
            .getattr("rowcount")?
            .extract::<i64>()?;
    }
    if !restores.is_empty() {
        let column = column.unwrap_or_default();
        let Some(statement) = sql::revert_sql(column) else {
            return Err(message(db.py(), changed)?);
        };
        let path = format!("$.\"{column}\"");
        let (value, source) = written;
        let expected = format!("auto:{source}");
        for (id, old, owner) in &restores {
            one(
                db.call_method1(
                    "execute",
                    (
                        &statement,
                        (
                            old, owner, &path, &path, owner, *id, value, &path, &expected,
                        ),
                    ),
                )?,
                changed,
            )?;
        }
    }
    one(
        db.call_method1("execute", (sql::DELETE_DECISION, (key, decision)))?,
        changed,
    )?;
    Ok((restores.len(), removed))
}
