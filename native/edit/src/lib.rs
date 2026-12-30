#![forbid(unsafe_code)]
//! Original asset ownership, optimistic revisions, manual edits and relation updates.
pub mod credentials;
pub mod merge;
pub mod relations;
pub mod tags;
use std::collections::BTreeSet;

pub const COLUMNS: [&str; 8] = [
    "catalog_title",
    "original_title",
    "release_date",
    "studio",
    "series",
    "creator",
    "code",
    "region",
];
const EDITABLE: [&str; 7] = [
    "title",
    "original_title",
    "code",
    "release_date",
    "region",
    "studio",
    "series",
];

pub struct Statements {
    pub inspect: String,
    pub update: String,
    pub revisions: String,
}

pub fn revisions(n: usize) -> String {
    let keys = std::iter::repeat_n("?", n).collect::<Vec<_>>().join(",");
    format!("SELECT id,mutation_revision FROM asset WHERE id IN ({keys})")
}

pub fn owned(fields: &[String], owner: &str, count: usize, empty: bool) -> Option<Statements> {
    let (kind, id) = owner.split_once(':')?;
    if !matches!(kind, "user" | "review" | "auto" | "scan" | "script")
        || !id.as_bytes().first()?.is_ascii_alphanumeric()
        || !id
            .bytes()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, b'-' | b'_'))
        || fields.is_empty()
        || count == 0
        || fields.len() > COLUMNS.len()
    {
        return None;
    }
    let mut reports = vec![];
    let mut assignments = vec![];
    let mut changed = vec![];
    let mut metadata = "COALESCE(field_owners,'{}')".to_owned();
    for key in fields {
        if !COLUMNS.contains(&key.as_str()) {
            return None;
        }
        let mut allowed = if matches!(kind, "user" | "review") {
            "1".to_owned()
        } else {
            let tag = format!("json_extract(COALESCE(field_owners,'{{}}'),'$.\"{key}\"')");
            format!("({tag} IS NULL OR NOT ({tag} LIKE 'user:%' OR {tag} LIKE 'review:%'))")
        };
        if empty {
            allowed = format!("({allowed} AND trim(COALESCE({key},''))='')");
        }
        // NULL means refused, zero means accepted without changing the stored value.
        reports.push(format!("CASE WHEN {allowed} THEN {key} IS NOT ? END"));
        assignments.push(format!("{key}=CASE WHEN {allowed} THEN ? ELSE {key} END"));
        metadata = format!(
            "json_patch({metadata},CASE WHEN {allowed} THEN json_object('{key}',?) ELSE '{{}}' END)"
        );
        changed.push(format!("({allowed} AND {key} IS NOT ?)"));
    }
    let marks = std::iter::repeat_n("?", count)
        .collect::<Vec<_>>()
        .join(",");
    Some(Statements {
        inspect: format!(
            "SELECT id,mutation_revision,{} FROM asset WHERE id IN ({marks})",
            reports.join(",")
        ),
        update: format!(
            "UPDATE asset SET {},field_owners={metadata},mutation_revision=mutation_revision+
            (CASE WHEN {} THEN 1 ELSE 0 END) WHERE id IN ({marks})",
            assignments.join(","),
            changed.join(" OR ")
        ),
        revisions: revisions(count),
    })
}

#[derive(Debug, Eq, PartialEq)]
pub enum Invalid {
    Unknown(String),
    Overlap(String),
}

pub fn validate(fields: &[String], restore: &[String]) -> Result<(), Invalid> {
    let saved = fields.iter().map(String::as_str).collect::<BTreeSet<_>>();
    let released = restore.iter().map(String::as_str).collect::<BTreeSet<_>>();
    let unknown = saved
        .iter()
        .chain(&released)
        .copied()
        .filter(|name| !EDITABLE.contains(name))
        .collect::<Vec<_>>();
    if !unknown.is_empty() {
        return Err(Invalid::Unknown(unknown.join(", ")));
    }
    let both = saved.intersection(&released).copied().collect::<Vec<_>>();
    if !both.is_empty() {
        return Err(Invalid::Overlap(both.join(", ")));
    }
    Ok(())
}

pub fn normalize(raw: &str) -> Result<Option<String>, &'static str> {
    if raw.chars().any(|c| c < ' ') {
        return Err("errors.itemEdit.controlCharacters");
    }
    let value = raw.split_whitespace().collect::<Vec<_>>().join(" ");
    if value.chars().count() > 1000 {
        return Err("errors.itemEdit.tooLong");
    }
    Ok((!value.is_empty()).then_some(value))
}

pub const UNOWN: &str =
    "UPDATE asset SET field_owners=json_remove(COALESCE(field_owners,'{}'),?) WHERE id=?";
pub const DETACH: &str =
    "DELETE FROM asset_entity WHERE asset_id=? AND role=? AND source='user:manual'";
pub const UNHIDE: &str =
    "DELETE FROM asset_tag_preference WHERE profile_id=? AND asset_id=? AND normalized_tag=?";
pub const TAG: &str =
    "INSERT OR IGNORE INTO asset_tag(asset_id,tag,confidence,source) VALUES(?,?,1.0,'web-user')";
pub const HIDE:&str="INSERT INTO asset_tag_preference(profile_id,asset_id,normalized_tag,hidden,updated_at)
    VALUES(?,?,?,1,?) ON CONFLICT(profile_id,asset_id,normalized_tag) DO UPDATE SET hidden=1,updated_at=excluded.updated_at";
pub const ADD_PERSON: &str =
    "DELETE FROM review_decision WHERE category='performer-removal' AND item_key=?";
pub const REMOVE_PERSON: &str =
    "INSERT INTO review_decision(category,item_key,status,note,updated_at)
    VALUES('performer-removal',?,'rejected',?,?) ON CONFLICT(category,item_key)
    DO UPDATE SET status='rejected',note=excluded.note,updated_at=excluded.updated_at";
pub const LINK_PERSON: &str =
    "INSERT OR IGNORE INTO asset_tag(asset_id,tag,confidence,source) VALUES(?,?,1.0,'user:manual')";

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn owner_and_field_names_are_closed_sets() {
        for col in COLUMNS {
            assert!(owned(&[col.into()], "auto:source", 1, true).is_some());
        }
        for bad in [
            "unknown",
            "rating",
            "duration",
            "catalog_title ",
            "",
            "title",
        ] {
            assert!(owned(&[bad.into()], "user:manual", 1, false).is_none());
        }
        for owner in [
            "",
            "user",
            "user:",
            "automation:human",
            "user:User",
            "auto:source.",
            "review:site:v2",
        ] {
            assert!(owned(&["studio".into()], owner, 1, false).is_none());
        }
        assert!(
            owned(
                &["catalog_title".into(), "studio".into()],
                "review:site",
                0,
                false
            )
            .is_none()
        );
    }
    #[test]
    fn restore_and_save_are_disjoint() {
        let names = vec!["title".into(), "region".into()];
        assert_eq!(
            validate(&names, &["title".into()]),
            Err(Invalid::Overlap("title".into()))
        );
        assert_eq!(
            validate(&names, &["media".into()]),
            Err(Invalid::Unknown("media".into()))
        );
        assert_eq!(validate(&names, &["studio".into()]), Ok(()));
    }
    #[test]
    fn normalized_text_never_silently_drops_controls() {
        for c in 0..32 {
            assert_eq!(
                normalize(&format!("a{}b", char::from(c))),
                Err("errors.itemEdit.controlCharacters")
            );
        }
        assert_eq!(
            normalize("  首  \u{2003}行  ").unwrap().as_deref(),
            Some("首 行")
        );
        assert_eq!(normalize(" ").unwrap(), None);
        assert_eq!(
            normalize(&"人".repeat(1001)),
            Err("errors.itemEdit.tooLong")
        );
    }
}
