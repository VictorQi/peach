//! These statements run on the caller's existing ledger connection and never commit it.
pub const RECORD: &str =
    "INSERT INTO review_decision(category,item_key,status,note,updated_at) VALUES(?,?,?,?,?)
     ON CONFLICT(category,item_key) DO UPDATE SET status=excluded.status,
         note=excluded.note,updated_at=excluded.updated_at";
pub const RECEIPT: &str = "UPDATE review_decision SET note=? WHERE category='metadata_fields' AND item_key=? AND status='approved'";
pub const PRIOR: &str =
    "SELECT status,note,reviewer,updated_at FROM review_decision WHERE category=? AND item_key=?";
pub const ARCHIVE: &str =
    "INSERT INTO review_decision_history(category,item_key,status,reviewer,note,decided_at,restored_at)
     SELECT category,item_key,status,reviewer,note,updated_at,? FROM review_decision
     WHERE category=? AND item_key=? AND status=? AND note=? AND reviewer=? AND updated_at=?";
pub const RESTORE: &str = "DELETE FROM review_decision WHERE category=? AND item_key=?
     AND status=? AND note=? AND reviewer=? AND updated_at=?";
pub const GENRE: &str =
    "INSERT INTO genre_decision(source_genre,raw_genre,peach_tag,decided_at) VALUES(?,?,?,?)
     ON CONFLICT(source_genre) DO UPDATE SET raw_genre=excluded.raw_genre,
     peach_tag=excluded.peach_tag,decided_at=excluded.decided_at";
pub const CREATOR: &str =
    "SELECT DISTINCT ae.asset_id FROM asset_entity ae JOIN asset a ON a.id=ae.asset_id
     WHERE ae.entity_id=? AND ae.role='creator' AND a.medium='video' AND a.disposal IS NULL";
pub const TAG: &str = "INSERT OR IGNORE INTO asset_tag(asset_id,tag,confidence,source) VALUES(?,?,0.6,'vision_creator_review')";
pub const LINK: &str =
    "INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence,metadata_json,first_seen_at,last_seen_at)
     VALUES(?,?,'tag','vision_creator_review',0.6,?,?,?)
     ON CONFLICT(asset_id,entity_id,role,source) DO UPDATE SET confidence=excluded.confidence,
     metadata_json=excluded.metadata_json,last_seen_at=excluded.last_seen_at";
pub const DELETE_LINK: &str =
    "DELETE FROM asset_entity WHERE asset_id=? AND entity_id=? AND role='tag' AND source=?
     AND json_extract(metadata_json,'$.review_item')=?";
pub const DELETE_TAG: &str = "DELETE FROM asset_tag WHERE asset_id=? AND tag=? AND source=?";
pub const LANDINGS: &str = "SELECT item_key,note FROM review_decision
     WHERE category='metadata_fields' AND status='approved' AND note LIKE '%adr-0139-%'
     AND CASE WHEN json_valid(note) THEN json_extract(note,'$.rule') IN (?,?) ELSE 0 END
     ORDER BY item_key";
pub const DELETE_DECISION: &str =
    "DELETE FROM review_decision WHERE category='metadata_fields' AND status='approved' AND item_key=?
     AND note=?";

pub fn revert_sql(column: &str) -> Option<String> {
    if !matches!(
        column,
        "catalog_title" | "original_title" | "release_date" | "studio" | "series"
    ) {
        return None;
    }
    Some(format!(
        "UPDATE asset SET {column}=?,field_owners=CASE WHEN ?=''
         THEN json_remove(COALESCE(field_owners,'{{}}'),?)
         ELSE json_set(COALESCE(field_owners,'{{}}'),?,?) END,
         mutation_revision=mutation_revision+1 WHERE id=? AND {column} IS ?
         AND json_extract(field_owners,?)=?"
    ))
}
