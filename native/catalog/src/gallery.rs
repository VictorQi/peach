//! A person, their agency and multiple associated labels can refer to the same
//! image. Count bytes per asset before grouping by directory and location.
use super::entity::scope;

pub fn works(kind: &str, visible: &str, tags: &str) -> String {
    let scope = scope(kind, "ae.entity_id", "?");
    format!(
        "SELECT a.code,a.catalog_title,a.original_title,a.release_date
        FROM asset_entity ae CROSS JOIN asset a ON a.id=ae.asset_id
        WHERE {scope} AND {visible}{tags} AND a.code IS NOT NULL AND a.code<>'' ORDER BY a.id"
    )
}

fn order(seed: Option<i64>, default: &str) -> String {
    match seed {
        Some(value) => crate::seeded(value.rem_euclid(99991)),
        None => default.to_owned(),
    }
}
pub fn photos(kind: &str, directory: &str, tags: &str, seed: Option<i64>) -> (String, String) {
    let order = order(seed, "dir,a.name,a.id");
    let scope = scope(kind, "ae.entity_id", "?");
    let images = format!(
        "FROM asset_entity ae CROSS JOIN asset a ON a.id=ae.asset_id
        WHERE {scope}{tags} AND a.medium='image' AND a.name IS NOT NULL AND a.disposal IS NULL"
    );
    (
        format!(
            "SELECT {directory} dir,min(a.id) id,count(*) n,sum(a.size) bytes,a.location
        FROM (SELECT DISTINCT a.id {images}) u CROSS JOIN asset a ON a.id=u.id
        GROUP BY {directory},a.location ORDER BY n DESC,dir"
        ),
        format!(
            "SELECT a.id,a.name,a.size,a.location,{directory} dir {images}
        GROUP BY a.id,a.name,a.size,a.location,{directory} ORDER BY {order} LIMIT ? OFFSET ?"
        ),
    )
}

pub fn anchor(directory: &str) -> String {
    format!(
        "SELECT a.id,a.location,a.path,{directory} dir FROM asset a
        WHERE a.id=? AND a.medium='image' AND a.name IS NOT NULL"
    )
}
pub fn album(directory: &str, seed: Option<i64>) -> (String, String) {
    let order = order(seed, "a.name,a.id");
    let images = format!(
        "FROM asset a WHERE a.medium='image' AND a.name IS NOT NULL AND {directory}=?
        AND a.location=? AND a.disposal IS NULL"
    );
    (
        format!("SELECT count(*) {images}"),
        format!("SELECT a.id,a.name,a.size,a.location {images} ORDER BY {order} LIMIT ? OFFSET ?"),
    )
}
